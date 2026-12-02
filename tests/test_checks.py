"""The scripted checks, against a real local Chromium and pages from `tests/app_server.py`.
The tests where the engines differ run in a real local WebKit as well."""

import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Browser, BrowserContext, ViewportSize

from footfall.checks import scripted
from footfall.checks.scripted import CHECKS_COPY, PAGE_TIMEOUT, check_pages, merge_identical
from footfall.personas import Device
from footfall.tester.folder import Folder
from footfall.tester.guard import Guard
from footfall.tester.report import CAPS, Finding
from tests.app_server import AppServer

PHONE = Device(name="Pixel test", playwright="Pixel 7", engine="chromium", kind="phone")
SCREEN: ViewportSize = {"width": 390, "height": 664}
# The part of Tiny Tasks' policy that refuses inline scripts and styles. In WebKit it also
# refuses the style element Playwright adds to a page to take a screenshot. WebKit logs the
# refusal as a console error.
STRICT = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'",
    "Content-Type": "text/html; charset=utf-8",
}
BOTH_ENGINES = pytest.mark.parametrize("loopback_browser", ["chromium", "webkit"], indirect=True)

Check = Callable[..., Awaitable[list[Finding]]]


@pytest.fixture
async def check(
    loopback_browser: Browser, app_server: AppServer, tmp_path: Path
) -> AsyncIterator[Check]:
    """Check the given pages of the app with a fresh context, with the guard installed."""
    contexts: list[BrowserContext] = []
    folder = Folder.at(tmp_path)

    async def run(*pages: str, touch: bool = True) -> list[Finding]:
        context = await loopback_browser.new_context(service_workers="block", viewport=SCREEN)
        contexts.append(context)
        await Guard(app_server.origin, frozenset()).install(context)
        return await check_pages(
            context,
            origin=app_server.origin,
            pages=list(pages),
            persona="largest-text",
            device=PHONE,
            touch=touch,
            screenshots=folder,
        )

    try:
        yield run
    finally:
        for context in contexts:
            await context.close()
        folder.close()


def titles(findings: list[Finding]) -> list[str]:
    return [finding.title for finding in findings]


def test_the_checks_copy_has_a_name_and_the_timeout_is_thirty_seconds() -> None:
    assert (CHECKS_COPY, PAGE_TIMEOUT) == ("checks", 30.0)


async def test_a_console_error_becomes_a_major_finding(
    check: Check, app_server: AppServer, tmp_path: Path
) -> None:
    app_server.page(
        "/tasks",
        "<title>T</title><h1>Tasks</h1><script>console.error('tasks failed to load: 7')</script>",
    )
    [finding] = await check("/tasks")
    assert finding.title == "The page logged errors to the console"
    assert finding.severity == "major"
    assert "tasks failed to load: 7" in finding.actual
    assert finding.expected == "The page logs no errors to the console"
    assert (finding.source, finding.device, finding.page) == ("scripted", "Pixel test", "/tasks")
    # Personas share devices, so the step names the persona whose settings found it.
    assert finding.steps == ("Open /tasks on Pixel test as largest-text",)
    [shot] = finding.screenshots
    assert (tmp_path / f"{shot}.jpg").read_bytes().startswith(b"\xff\xd8")


@BOTH_ENGINES
async def test_the_screenshot_adds_no_console_error_to_a_page_with_a_strict_policy(
    check: Check, app_server: AppServer, tmp_path: Path
) -> None:
    app_server.reply(
        "/strict", "<!doctype html><title>Strict</title><h1>Strict</h1>", headers=STRICT
    )
    assert await check("/strict") == []
    assert (tmp_path / "check-pixel-test-01.jpg").read_bytes().startswith(b"\xff\xd8")


@BOTH_ENGINES
async def test_a_page_with_a_strict_policy_has_only_its_own_console_error(
    check: Check, app_server: AppServer
) -> None:
    app_server.reply(
        "/owners",
        "<!doctype html><title>Owners</title><h1>Owners</h1><script src='/owners.js'></script>",
        headers=STRICT,
    )
    app_server.reply(
        "/owners.js",
        "console.error('the owners list failed to load: 41')",
        headers={"Content-Type": "text/javascript; charset=utf-8"},
    )
    [finding] = await check("/owners")
    assert finding.title == "The page logged errors to the console"
    assert finding.actual == "1 console error:\n- the owners list failed to load: 41"
    assert finding.screenshots == ("check-pixel-test-01",)


@BOTH_ENGINES
async def test_what_a_page_does_a_moment_after_it_loads_is_still_found(
    check: Check, app_server: AppServer
) -> None:
    """The page asks for its tasks once it has loaded, and the app answers a fifth of a
    second later with an error, which the page then logs."""
    app_server.reply(
        "/later",
        "<!doctype html><title>Later</title><h1>Later</h1><script src='/later.js'></script>",
        headers=STRICT,
    )
    app_server.reply(
        "/later.js",
        "addEventListener('load', () => fetch('/later-tasks')"
        ".then((reply) => console.error('the tasks failed to load: ' + reply.status)))",
        headers={"Content-Type": "text/javascript; charset=utf-8"},
    )
    app_server.reply("/later-tasks", "busy", status=503, delay=0.2)
    findings = await check("/later")
    assert [(finding.title, finding.actual) for finding in findings] == [
        (
            "The page logged errors to the console",
            "1 console error:\n- the tasks failed to load: 503",
        ),
        ("Requests from the page failed", "1 failed request:\n- 503 GET /later-tasks"),
    ]


async def test_an_uncaught_error_is_a_console_error(check: Check, app_server: AppServer) -> None:
    app_server.page(
        "/settings",
        "<h1>Settings</h1><script>document.getElementById('theme-picker').value = 1</script>",
    )
    [finding] = await check("/settings")
    assert finding.title == "The page logged errors to the console"
    assert "TypeError" in finding.actual


async def test_a_button_with_no_name_is_found(check: Check, app_server: AppServer) -> None:
    app_server.page(
        "/icons",
        "<h1>Icons</h1><button><svg width='50' height='50'><circle r='20' cx='25' cy='25'/></svg>"
        "</button><button>Save</button><button aria-label='Close' style='width:50px;height:50px'>"
        "</button>",
    )
    [finding] = await check("/icons", touch=False)
    assert finding.title == "Controls have no accessible name"
    assert finding.severity == "major"
    assert "button" in finding.actual
    assert finding.expected == "Every visible control has an accessible name"


async def test_a_small_target_counts_only_on_a_touch_device(
    check: Check, app_server: AppServer
) -> None:
    app_server.page("/small", "<h1>Small</h1><button style='width:30px;height:30px'>Go</button>")
    [finding] = await check("/small", touch=True)
    assert finding.title == "Touch targets are smaller than 44 by 44 pixels"
    assert finding.severity == "minor"
    assert "Go" in finding.actual
    assert await check("/small", touch=False) == []


async def test_a_page_wider_than_the_screen_scrolls_sideways(
    check: Check, app_server: AppServer
) -> None:
    app_server.page("/wide", "<body style='margin:0'><div style='width:2000px'>Wide</div>")
    [finding] = await check("/wide")
    assert finding.title == "The page scrolls sideways"
    assert finding.severity == "minor"
    assert "2000" in finding.actual and "390" in finding.actual


async def test_a_page_that_fits_the_screen_has_no_findings(
    check: Check, app_server: AppServer
) -> None:
    app_server.page("/fine", "<h1>Fine</h1><button style='width:60px;height:60px'>Go</button>")
    assert await check("/fine") == []


async def test_a_failed_request_is_a_minor_finding(check: Check, app_server: AppServer) -> None:
    app_server.page("/images", "<h1>Images</h1><img alt='Logo' src='/missing-logo.png'>")
    app_server.reply("/missing-logo.png", "no", status=500)
    [finding] = await check("/images")
    assert finding.title == "Requests from the page failed"
    assert finding.severity == "minor"
    assert "/missing-logo.png" in finding.actual
    assert "500" in finding.actual


async def test_a_page_that_never_loads_is_a_blocker_and_the_next_page_is_still_checked(
    check: Check, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scripted, "PAGE_TIMEOUT", 0.5)
    app_server.reply("/slow", "<h1>Slow</h1>", headers={"Content-Type": "text/html"}, delay=4)
    app_server.page("/next", "<h1>Next</h1><script>console.error('second page broke')</script>")
    findings = await check("/slow", "/next")
    assert [(f.title, f.severity, f.page) for f in findings] == [
        ("The page did not load", "blocker", "/slow"),
        ("The page logged errors to the console", "major", "/next"),
    ]
    assert findings[0].screenshots == ()
    assert (
        findings[0].expected
        == "The page loads within 30 seconds and answers with a status under 400"
    )


async def test_a_page_that_answers_an_error_is_one_blocker_and_nothing_else(
    check: Check, app_server: AppServer
) -> None:
    app_server.reply("/gone", "<h1>Gone</h1>", status=404, headers={"Content-Type": "text/html"})
    [finding] = await check("/gone")
    assert (finding.title, finding.severity) == ("The page did not load", "blocker")
    assert "404" in finding.actual
    assert finding.screenshots == ()


async def test_a_page_that_leaves_the_app_is_a_blocker(
    check: Check, app_server: AppServer, other_server: AppServer
) -> None:
    app_server.redirect("/away", other_server.origin + "/")
    [finding] = await check("/away")
    assert finding.title == "The page did not load"


async def test_page_text_in_a_finding_is_cleaned_and_capped(
    check: Check, app_server: AppServer
) -> None:
    app_server.page(
        "/noisy",
        "<h1>Noisy</h1><script>console.error('x‮evil' + 'y'.repeat(5000))</script>",
    )
    [finding] = await check("/noisy")
    assert 0 < len(finding.actual) <= CAPS["actual"]
    assert "‮" not in finding.actual
    assert len(finding.title) <= CAPS["title"]


async def test_only_five_examples_are_listed(check: Check, app_server: AppServer) -> None:
    app_server.page(
        "/many",
        "<h1>Many</h1><script>for (let i = 0; i < 9; i++) console.error('problem number ' + i)"
        "</script>",
    )
    [finding] = await check("/many")
    assert "problem number 4" in finding.actual
    assert "problem number 5" not in finding.actual
    assert "9" in finding.actual


async def test_a_malformed_answer_from_the_page_is_ignored(
    check: Check, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        scripted,
        "CHECKS_JS",
        "JSON.stringify({scrollWidth: 'wide', clientWidth: null, unnamed: 'many', "
        "small: [1, {'role': 5}]})",
    )
    app_server.page("/odd", "<h1>Odd</h1>")
    assert await check("/odd") == []


@pytest.mark.parametrize(
    "script",
    [
        "({scrollWidth: 5000, clientWidth: 390})",  # not a string
        "'not json'",
        "'[1, 2]'",
        "'x'.repeat(2500000)",
        "JSON.stringify({scrollWidth: 5000, clientWidth: 390, pad: 'x'.repeat(2500000)})",
    ],
)
async def test_an_answer_that_is_not_checks_js_s_is_ignored(
    check: Check, app_server: AppServer, monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    monkeypatch.setattr(scripted, "CHECKS_JS", script)
    app_server.page("/odd", "<h1>Odd</h1><script>console.error('still seen')</script>")
    [finding] = await check("/odd")
    assert finding.title == "The page logged errors to the console"


async def test_a_deeply_nested_answer_is_refused_and_the_rest_is_kept(
    check: Check, app_server: AppServer, caplog: pytest.LogCaptureFixture
) -> None:
    app_server.page(
        "/nested",
        "<h1>Nested</h1><script>console.error('kept');"
        "JSON.stringify = () => '['.repeat(1500000);</script>",
    )
    [finding] = await check("/nested")
    assert "kept" in finding.actual
    assert "/nested: the page's measurements were not in the form expected" in caplog.text


async def test_an_answer_built_to_slow_the_scan_is_refused_quickly(
    check: Check, app_server: AppServer, caplog: pytest.LogCaptureFixture
) -> None:
    app_server.page(
        "/slowscan",
        "<h1>Slow scan</h1><script>console.error('kept');"
        "JSON.stringify = () => '\"\\\\'.repeat(1000000);</script>",
    )
    started = time.monotonic()
    [finding] = await check("/slowscan")
    assert time.monotonic() - started < 20
    assert "kept" in finding.actual
    assert "/slowscan: the page's measurements were not" in caplog.text


def test_the_depth_scan_of_a_hostile_string_is_linear() -> None:
    started = time.monotonic()
    assert not scripted._deep('"\\' * 1_000_000)
    assert time.monotonic() - started < 2


def test_escapes_in_strings_do_not_confuse_the_depth_scan() -> None:
    assert not scripted._deep('{"a":"\\\\","b":"]]]]"}')
    assert not scripted._deep('{"a":[{"b":"\\"[[[["}]}')
    assert scripted._deep('{"a":"\\\\"}[[[[')


def test_brackets_in_strings_do_not_count_as_depth() -> None:
    assert not scripted._deep('{"a": [{"b": "[[[[[[ \\" ]]]]"}]}')
    assert scripted._deep('{"a": [{"b": [1]}]}')


async def test_a_page_that_replaces_json_stringify_cannot_flood_the_checks(
    check: Check, app_server: AppServer
) -> None:
    app_server.page(
        "/hostile",
        "<h1>Hostile</h1><script>console.error('other finding');"
        "JSON.stringify = () => 'x'.repeat(5000000);"
        "Array.prototype.slice = () => { throw new Error('no'); };</script>",
    )
    [finding] = await check("/hostile")
    assert finding.title == "The page logged errors to the console"
    assert "other finding" in finding.actual


async def test_a_failed_measurement_is_logged_and_the_rest_is_kept(
    check: Check,
    app_server: AppServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(scripted, "CHECKS_JS", "(() => { throw new Error('measure broke') })()")
    app_server.page("/broken", "<h1>Broken</h1><script>console.error('seen anyway')</script>")
    [finding] = await check("/broken")
    assert "seen anyway" in finding.actual
    assert "/broken: the page measurements failed" in caplog.text


async def test_a_measurement_the_page_breaks_logs_none_of_the_pages_text(
    check: Check, app_server: AppServer, caplog: pytest.LogCaptureFixture
) -> None:
    """The page owns the realm checks.js runs in, so it chooses the error's message, which
    could be the run's password."""
    marker = "PW-" + "chosenByThePage"  # not whole in any source line
    app_server.page(
        "/thrown",
        "<h1>Thrown</h1><script>document.querySelectorAll = () => "
        f"{{ throw new Error('{marker}') }};</script>",
    )
    with caplog.at_level(logging.DEBUG):
        assert await check("/thrown") == []
    assert "/thrown: the page measurements failed: Error" in caplog.text
    assert marker not in caplog.text


async def test_a_screenshot_that_cannot_be_saved_is_logged_by_class_alone(
    check: Check,
    app_server: AppServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    marker = "PW-" + "inTheErrorMessage"  # not whole in any source line

    def refused(self: Folder, name: str, data: bytes) -> None:
        raise PermissionError(13, marker)

    monkeypatch.setattr(Folder, "write", refused)
    app_server.page("/refused", "<h1>Refused</h1><script>console.error('boom')</script>")
    with caplog.at_level(logging.DEBUG):
        [finding] = await check("/refused")
    assert finding.screenshots == ()
    assert "/refused: no screenshot was saved: PermissionError" in caplog.text
    assert marker not in caplog.text


async def test_a_screenshot_that_cannot_be_saved_is_logged_by_page(
    check: Check, app_server: AppServer, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "check-pixel-test-01.jpg").write_bytes(b"taken")
    app_server.page("/shot", "<h1>Shot</h1><script>console.error('boom')</script>")
    [finding] = await check("/shot")
    assert finding.screenshots == ()
    assert (tmp_path / "check-pixel-test-01.jpg").read_bytes() == b"taken"
    assert "/shot: no screenshot was saved: FileExistsError" in caplog.text


async def test_the_second_page_is_numbered_second_and_starts_with_nothing_carried_over(
    check: Check, app_server: AppServer
) -> None:
    app_server.page("/first", "<h1>First</h1><script>console.error('first only')</script>")
    app_server.page("/second", "<h1>Second</h1><script>console.error('second only')</script>")
    first, second = await check("/first", "/second")
    assert "second only" not in first.actual
    assert "first only" not in second.actual
    assert (first.screenshots, second.screenshots) == (
        ("check-pixel-test-01",),
        ("check-pixel-test-02",),
    )
    app_server.page("/clean", "<h1>Clean</h1>")
    [only] = await check("/first", "/clean")
    assert only.page == "/first"


async def test_a_flood_of_errors_stops_at_the_cap_and_says_at_least(
    check: Check, app_server: AppServer
) -> None:
    app_server.page(
        "/flood",
        "<h1>Flood</h1><script>for (let i = 0; i < 260; i++) console.error('e' + i)</script>",
    )
    [finding] = await check("/flood")
    assert finding.actual.startswith("at least 200 console errors")
    assert "e259" not in finding.actual


async def test_exactly_the_cap_of_errors_is_not_at_least(
    check: Check, app_server: AppServer
) -> None:
    app_server.page(
        "/exact",
        "<h1>Exact</h1><script>for (let i = 0; i < 200; i++) console.error('e' + i)</script>",
    )
    [finding] = await check("/exact")
    assert finding.actual.startswith("200 console errors")
    assert "e199" not in finding.actual  # five examples only


async def test_a_path_stops_listening_when_it_is_done(
    check: Check, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    watches: list[scripted._Watch] = []

    class Recorded(scripted._Watch):
        def __init__(self, *args: Any) -> None:
            super().__init__(*args)
            watches.append(self)

    monkeypatch.setattr(scripted, "_Watch", Recorded)
    app_server.page("/one", "<h1>One</h1><script>console.error('one')</script>")
    app_server.page(
        "/two", "<h1>Two</h1><script>console.error('two')</script><img alt='x' src='/gone.png'>"
    )
    app_server.reply("/gone.png", "no", status=404)
    await check("/one", "/two")
    first, second = watches
    assert (first.console, second.console) == (["one"], ["two"])
    assert first.requests == []
    assert any("/gone.png" in request for request in second.requests)


async def test_a_small_link_in_a_sentence_is_not_a_small_target(
    check: Check, app_server: AppServer
) -> None:
    app_server.page(
        "/prose",
        "<h1>Prose</h1><p>Read the <a href='/terms'>terms</a> first.</p>"
        "<button style='width:20px;height:20px'>Go</button>"
        "<a href='/home' style='display:block;width:20px;height:20px'>H</a>",
    )
    [finding] = await check("/prose")
    assert "'Go'" in finding.actual and "'H'" in finding.actual
    assert "terms" not in finding.actual
    assert "2 small controls" in finding.actual


async def test_a_submit_button_with_no_value_has_the_browsers_name(
    check: Check, app_server: AppServer
) -> None:
    app_server.page(
        "/form",
        "<form><input type='submit' style='width:80px;height:50px'>"
        "<input type='reset' style='width:80px;height:50px'></form>",
    )
    assert await check("/form") == []


async def test_a_path_that_is_not_a_path_is_refused_not_opened(
    check: Check, app_server: AppServer
) -> None:
    [finding] = await check("//elsewhere.test/")
    assert finding.title == "The page did not load"
    assert app_server.hits == []


def finding(**changes: object) -> Finding:
    fields: dict[str, object] = {
        "title": "The page scrolls sideways",
        "severity": "minor",
        "page": "/tasks",
        "steps": ("Open /tasks on Pixel test as largest-text",),
        "expected": "The page fits the width of the screen",
        "actual": "2000 wide",
        "screenshots": ("check-pixel-test-01",),
        "source": "scripted",
        "device": "Pixel test",
    }
    return Finding(**{**fields, **changes})  # type: ignore[arg-type]


def test_identical_findings_from_two_personas_become_one() -> None:
    first = finding()
    again = finding(screenshots=("check-pixel-test-02",))
    other_device = finding(device="Laptop")
    other_page = finding(page="/settings")
    other_actual = finding(actual="2100 wide")
    other_title = finding(title="The page did not load")
    merged = merge_identical(
        [first, again, other_device, other_page, again, other_actual, other_title]
    )
    assert merged == [first, other_device, other_page, other_actual, other_title]
    assert merge_identical([]) == []
