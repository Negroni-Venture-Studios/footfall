"""Checks that run on every page of the app, on every persona's device, without a model.

Every path opens in the first page of the browser context it is given, which has the guard
installed: the guard closes any other page of the context as a popup. The checks collect
what the page logs to its console and which of its requests fail. They let the page come to
rest after it loads, as the tester does before it reads a screen. They load `checks.js` into
the page for what only the page can measure. Then they stop collecting both and take one
screenshot. Anything logged or requested while the browser takes the screenshot is
Footfall's doing, not the page's. Everything that comes back from the page is the app's own
text: it is checked for its shape, cleaned and cut to its caps with `clean_text` before it
reaches a `Finding`, and a malformed answer is ignored, never raised.
"""

import asyncio
import json
import logging
import math
import re
from collections.abc import Sequence
from importlib import resources
from typing import Any, Final

from playwright.async_api import BrowserContext, Page, Request, Response
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from footfall.checks import CHECKS_COPY
from footfall.personas import Device
from footfall.tester.folder import Folder
from footfall.tester.report import CAPS, PAGE_CAP, Finding, Severity, ToolError, clean_text
from footfall.tester.tools import QUIET, validate_path, wait_for_stillness

LOG = logging.getLogger(__name__)

__all__ = ["CHECKS_COPY", "PAGE_TIMEOUT", "check_pages", "merge_identical"]

PAGE_TIMEOUT: Final = 30.0  # seconds a page has to load, and to answer the checks
CHECKS_JS: Final = resources.files("footfall.checks").joinpath("checks.js").read_text("utf-8")

MIN_TARGET: Final = 44
EXAMPLES: Final = 5  # examples a finding's `actual` lists
EXAMPLE_CAP: Final = 100  # characters of each, so that five fit in CAPS["actual"]
MAX_ENTRIES: Final = 200  # entries read from the page's answer or collected from its events
# The most characters of the page's answer that are read. checks.js returns at most 200
# entries in each of its two lists, and each entry holds two strings of at most 200 characters.
# JSON.stringify writes a control character as six, so an entry is at most 2 * 200 * 6 = 2400
# characters and some 100 of keys and numbers: about 2,500 * 400 entries = 1,000,000. This
# is twice that. Anything longer is not from checks.js, and the page could have changed it.
MAX_ANSWER: Final = 2_000_000
# checks.js writes an object holding lists of objects: three levels. A deeper answer is not
# from it, and parsing one could exhaust the stack.
MAX_DEPTH: Final = 3
_SIDEWAYS_SLACK: Final = 1  # pixels a page may scroll sideways before it counts
_EXPECTED_LOAD: Final = "The page loads within 30 seconds and answers with a status under 400"
_LOAD_FAILED: Final = "The page did not load"
_BROWSER_LOG: Final = "Failed to load resource"  # Chromium's console line for a failed request


def _finding(
    page: str,
    persona: str,
    device: Device,
    shot: str | None,
    title: str,
    severity: Severity,
    expected: str,
    actual: str,
) -> Finding:
    # Personas share devices, so the step names the persona whose settings found it.
    step = f"Open {page} on {device.name} as {persona}"
    return Finding(
        title=title,
        severity=severity,
        page=clean_text(page, PAGE_CAP, single_line=True),
        steps=(clean_text(step, CAPS["step"], single_line=True),),
        expected=expected,
        actual=clean_text(actual, CAPS["actual"]),
        screenshots=(shot,) if shot else (),
        source="scripted",
        device=clean_text(device.name, CAPS["title"], single_line=True),
    )


def _listing(lead: str, examples: Sequence[str], count: int) -> str:
    """`lead`, then up to EXAMPLES distinct examples of the `count` it speaks of."""
    shown = list(dict.fromkeys(examples))[:EXAMPLES]
    more = ", for example" if count > len(shown) else ""
    return "\n".join([f"{lead}{more}:", *(f"- {example}" for example in shown)])


def _many(count: int, noun: str, *, cut: bool) -> str:
    """`count` of `noun`, with the plural, and "at least" when more were left out."""
    more = "at least " if cut else ""
    return f"{more}{count} {noun}{'' if count == 1 else 's'}"


def _line(text: object) -> str:
    return clean_text(str(text), EXAMPLE_CAP, single_line=True)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)


def _entries(answer: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = answer.get(key)
    if not isinstance(value, list):
        return []
    return [entry for entry in value[:MAX_ENTRIES] if isinstance(entry, dict)]


def _text(entry: dict[str, Any], key: str) -> str | None:
    value = entry.get(key)
    return _line(value) if isinstance(value, str) else None


class _Watch:
    """What one page logs and what its requests do, from before it loads until it has come to
    rest and been measured."""

    def __init__(self, page: Page, origin: str) -> None:
        self._origin = origin
        self._page = page
        self.console: list[str] = []
        self.requests: list[str] = []
        self.more_console = False  # errors that came after the list was full
        self.more_requests = False
        page.on("console", self._on_console)
        page.on("pageerror", self._on_error)
        page.on("requestfailed", self._on_failed)
        page.on("response", self._on_response)

    def stop(self) -> None:
        """Stop listening, so that the next path starts with nothing carried over."""
        self._page.remove_listener("console", self._on_console)
        self._page.remove_listener("pageerror", self._on_error)
        self._page.remove_listener("requestfailed", self._on_failed)
        self._page.remove_listener("response", self._on_response)

    def _short(self, url: str) -> str:
        return url.removeprefix(self._origin)

    def _is_document(self, request: Request) -> bool:
        return request.is_navigation_request() and request.frame == self._page.main_frame

    def _on_console(self, message: Any) -> None:
        text = str(message.text)
        if message.type == "error" and not text.startswith(_BROWSER_LOG):
            self.more_console |= not self._add(self.console, text)

    def _on_error(self, error: Any) -> None:
        self.more_console |= not self._add(self.console, f"{error.name}: {error.message}")

    @staticmethod
    def _add(entries: list[str], text: str) -> bool:
        """Keep `text`, unless the list is at its cap. False when it was left out."""
        if len(entries) >= MAX_ENTRIES:
            return False
        entries.append(_line(text))
        return True

    def _on_failed(self, request: Request) -> None:
        if not self._is_document(request):
            failure = request.failure or "failed"
            text = f"{request.method} {self._short(request.url)}: {failure}"
            self.more_requests |= not self._add(self.requests, text)

    def _on_response(self, response: Response) -> None:
        request = response.request
        if response.status >= 400 and not self._is_document(request):
            url = self._short(request.url)
            text = f"{response.status} {request.method} {url}"
            self.more_requests |= not self._add(self.requests, text)


async def _load(page: Page, url: str) -> str | None:
    """Open `url`. None when it loaded, else why not."""
    try:
        response = await page.goto(url, wait_until="load", timeout=PAGE_TIMEOUT * 1000)
    except PlaywrightTimeoutError:
        return f"The page had not finished loading after {PAGE_TIMEOUT:g} seconds."
    except PlaywrightError as error:
        reason = _line(str(error).splitlines()[0] if str(error) else "no reason given")
        return f"The browser could not open the page: {reason}"
    if response is not None and response.status >= 400:
        return f"The page answered with status {response.status}."
    return None


async def _settle(page: Page) -> None:
    """Let the page finish what it starts once it has loaded and come to rest. A page that
    asks the app for its data then has a moment to log what went wrong. A page that never
    comes to rest is measured all the same."""
    await asyncio.sleep(QUIET)
    await wait_for_stillness(page)
    await asyncio.sleep(QUIET)


async def _measure(page: Page, path: str) -> dict[str, Any]:
    """The answer of `checks.js`, or an empty one when the page gives none."""
    try:
        raw = await asyncio.wait_for(page.evaluate(CHECKS_JS), PAGE_TIMEOUT)
    except (PlaywrightError, TimeoutError) as error:
        # The class alone: the page owns the realm checks.js runs in, so it chooses the
        # error's message, which could hold the run's password.
        LOG.warning("%s: the page measurements failed: %s", _line(path), type(error).__name__)
        return {}
    # The page can replace JSON.stringify, so the answer is only read when it is a string of a
    # size that checks.js could have sent, and parses.
    if not isinstance(raw, str) or len(raw) > MAX_ANSWER or _deep(raw):
        LOG.warning("%s: the page's measurements were not in the form expected", _line(path))
        return {}
    try:
        answer = json.loads(raw)
    except (ValueError, RecursionError):
        LOG.warning("%s: the page's measurements were not JSON", _line(path))
        return {}
    return answer if isinstance(answer, dict) else {}


def _deep(raw: str) -> bool:
    """Whether the JSON text `raw` nests deeper than MAX_DEPTH. It is read once, in a single
    pass, tracking whether it is inside a string, so that a bracket in one does not count, and
    stopping as soon as the depth passes the limit. That bounds the depth the parser is
    given, and no input makes the pass take longer than its length."""
    depth = 0
    in_string = escaped = False
    for char in raw:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                return True
        elif char in "]}":
            depth -= 1
    return False


async def _screenshot(page: Page, folder: Folder, name: str, path: str) -> str | None:
    try:
        jpeg = await page.screenshot(type="jpeg", quality=70, timeout=PAGE_TIMEOUT * 1000)
        folder.write(f"{name}.jpg", jpeg)
    except (PlaywrightError, OSError) as error:
        LOG.warning("%s: no screenshot was saved: %s", _line(path), type(error).__name__)
        return None
    return name


def _measured(answer: dict[str, Any], *, touch: bool) -> tuple[list[str], list[str], list[str]]:
    """The sideways scroll, the unnamed controls and the small targets in `answer`, each as
    a list of examples, with anything malformed left out."""
    sideways: list[str] = []
    scroll, client = _number(answer.get("scrollWidth")), _number(answer.get("clientWidth"))
    if scroll is not None and client is not None and scroll - client > _SIDEWAYS_SLACK:
        sideways.append(
            f"The page is {scroll:.0f} pixels wide on a screen {client:.0f} pixels wide."
        )
    unnamed = []
    for entry in _entries(answer, "unnamed"):
        role, tag = _text(entry, "role"), _text(entry, "tag")
        if role is not None and tag is not None:
            unnamed.append(f"{role} ({tag})")
    small = []
    for entry in _entries(answer, "small") if touch else []:
        role, name = _text(entry, "role"), _text(entry, "name")
        width, height = _number(entry.get("width")), _number(entry.get("height"))
        if None not in (role, name, width, height):
            label = f" {name!r}" if name else ""
            small.append(f"{role}{label}, {width:.0f} by {height:.0f}")
    return sideways, unnamed, small


async def _check_page(
    page: Page,
    *,
    origin: str,
    path: str,
    number: int,
    persona: str,
    device: Device,
    touch: bool,
    screenshots: Folder,
) -> list[Finding]:
    def blocker(why: str) -> list[Finding]:
        expected = _EXPECTED_LOAD
        return [_finding(path, persona, device, None, _LOAD_FAILED, "blocker", expected, why)]

    try:
        url = validate_path(path, origin)
    except ToolError as error:
        return blocker(f"The path cannot be opened: {_line(error)}")
    watch = _Watch(page, origin.rstrip("/"))
    try:
        why = await _load(page, url)
        if why is not None:
            return blocker(why)
        await _settle(page)
        answer = await _measure(page, path)
    finally:
        watch.stop()
    # The watch has stopped before the screenshot. In WebKit Playwright adds a style element to
    # the page to take one. A content security policy that refuses inline styles refuses that
    # element. WebKit then logs a console error that the page did not cause.
    slug = re.sub(r"[^a-z0-9]+", "-", device.name.lower()).strip("-")[:20] or "device"
    shot = await _screenshot(page, screenshots, f"check-{slug}-{number:02d}", path)

    def found(title: str, severity: Severity, expected: str, actual: str) -> Finding:
        return _finding(path, persona, device, shot, title, severity, expected, actual)

    findings: list[Finding] = []
    if watch.console:
        findings.append(
            found(
                "The page logged errors to the console",
                "major",
                "The page logs no errors to the console",
                _listing(
                    _many(len(watch.console), "console error", cut=watch.more_console),
                    watch.console,
                    len(watch.console),
                ),
            )
        )
    sideways, unnamed, small = _measured(answer, touch=touch)
    if unnamed:
        findings.append(
            found(
                "Controls have no accessible name",
                "major",
                "Every visible control has an accessible name",
                _listing(
                    f"{_many(len(unnamed), 'visible control', cut=len(unnamed) >= MAX_ENTRIES)}"
                    " with no accessible name",
                    unnamed,
                    len(unnamed),
                ),
            )
        )
    if watch.requests:
        findings.append(
            found(
                "Requests from the page failed",
                "minor",
                "Every request the page makes succeeds",
                _listing(
                    _many(len(watch.requests), "failed request", cut=watch.more_requests),
                    watch.requests,
                    len(watch.requests),
                ),
            )
        )
    if sideways:
        findings.append(
            found(
                "The page scrolls sideways",
                "minor",
                "The page fits the width of the screen",
                sideways[0],
            )
        )
    if small:
        findings.append(
            found(
                f"Touch targets are smaller than {MIN_TARGET} by {MIN_TARGET} pixels",
                "minor",
                f"Every visible control is at least {MIN_TARGET} by {MIN_TARGET} CSS pixels",
                _listing(
                    _many(len(small), "small control", cut=len(small) >= MAX_ENTRIES),
                    small,
                    len(small),
                ),
            )
        )
    return findings


async def check_pages(
    context: BrowserContext,
    *,
    origin: str,
    pages: Sequence[str],
    persona: str,
    device: Device,
    touch: bool,
    screenshots: Folder,
) -> list[Finding]:
    """Check each of `pages`, paths on the app at `origin`, on the device of the persona
    whose id is `persona`, `device`, in order. Each finding's step names both.

    `context` is the device's, with the guard installed. The paths share its first page,
    because the guard closes any other, and the context closes it. `screenshots` is a folder
    that no other call writes to: a name already in it is not overwritten, and that page's
    findings then have no screenshot. `touch` says whether the device
    has a touchscreen, which the size of the targets matters for. A page that does not load is a
    blocker, and the next page is checked all the same. Each page that loads has one
    screenshot in `screenshots`.
    """
    # The guard takes the context's first page for the tester's and closes every later one as
    # a popup, so every path is opened in that one page, which the context closes.
    page = context.pages[0] if context.pages else await context.new_page()
    findings: list[Finding] = []
    for number, path in enumerate(pages, start=1):
        findings += await _check_page(
            page,
            origin=origin,
            path=path,
            number=number,
            persona=persona,
            device=device,
            touch=touch,
            screenshots=screenshots,
        )
    return findings


def merge_identical(findings: Sequence[Finding]) -> list[Finding]:
    """One of each finding with the same title, page, device and actual, in order."""
    seen: set[tuple[str, str, str, str]] = set()
    merged: list[Finding] = []
    for finding in findings:
        key = (finding.title, finding.page, finding.device, finding.actual)
        if key not in seen:
            seen.add(key)
            merged.append(finding)
    return merged
