"""A run's page as the orchestrator builds it: how each tester is described, and what the page
holds of a run, its testers, its groups of findings, and the findings no group holds. Then the
screenshots, which the orchestrator sends only when a finding lists them and they are files in
the run's own folder."""

import os
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from footfall.orchestrator import run_page, server
from footfall.orchestrator.run_page import (
    LANGUAGES,
    MOST_SCREENSHOT,
    SCREENSHOT_PATH_MOST,
    NoSuchScreenshot,
    check_listed,
    describe,
    is_screenshot_path,
    page_of,
    read_screenshot,
)
from footfall.personas import Persona, load_devices, load_personas
from footfall.runs.models import Charge, Finding, FindingGroup, Person, Run, RunPersona, Step
from footfall.tester.report import OBSERVATIONS

WALKER = 583231
SHOP = "Negroni-Venture-Studios/shop"
SHOP_HEAD = "7c2e91d0a4b8365f1e0d9c7b2a4856f3e1d0c9b8"
CREATED = datetime(2026, 12, 9, 15, 2, tzinfo=UTC)

ARABIC_LAPTOP = Persona(
    id="arabic-laptop",
    profile="Reads from right to left.",
    goal="Buy a mug.",
    device="Laptop (Chrome)",
    locale="ar-EG",
    timezone="Africa/Cairo",
    color_scheme="light",
    reduced_motion=False,
    text_scale=1.0,
    geolocation=None,
    allow_location=False,
)


def shown(
    run: Run, *, place: int | None = None, may_stop: bool = False, stopping: bool = False
) -> dict[str, Any]:
    return page_of(
        run,
        place=place,
        may_stop=may_stop,
        stopping=stopping,
        personas=load_personas(load_devices()),
    )


def a_run(**fields: Any) -> Run:
    made: dict[str, Any] = {
        "mode": "full",
        "app_name": "Corner Shop",
        "source": "",
        "brief": "default",
        "model": "fake:finishes",
        "cost_ceiling_usd": Decimal(4),
        "persona_ids": ["less-motion", "right-to-left"],
        "started_by": WALKER,
        "repository": SHOP,
        "ref": "trunk",
        "commit": SHOP_HEAD,
    }
    return Run.objects.create(**(made | fields))


def a_tester(run: Run, persona: str, status: str) -> RunPersona:
    return RunPersona.objects.create(run=run, persona=persona, device="Pixel 7", status=status)


def saved_steps(tester: RunPersona, *numbers: int) -> None:
    for number in numbers:
        Step.objects.create(
            persona=tester,
            number=number,
            tool="click",
            input={},
            path_before="/",
            path_after="/basket",
            screenshot_before=f"{tester.persona}/screenshots/{number:02}.jpg",
        )


def a_finding(
    run: Run,
    source: str,
    title: str,
    *,
    order: int,
    group: FindingGroup | None = None,
    severity: str = "major",
    page: str = "/checkout",
    screenshots: tuple[str, ...] = (),
) -> Finding:
    return Finding.objects.create(
        run=run,
        source=source,
        device="Pixel 7",
        title=title,
        severity=severity,
        page=page,
        steps=[f"Opened {page}", "Pressed Pay"],
        expected="The order is placed.",
        actual=f"{title}.",
        screenshots=list(screenshots),
        group=group,
        order=order,
    )


def test_every_persona_s_locale_has_a_language_name() -> None:
    personas = load_personas(load_devices())
    assert personas
    for persona in personas.values():
        assert persona.locale not in describe(persona)
        assert LANGUAGES[persona.locale] in describe(persona)


def test_describe_leaves_out_ordinary_text_size() -> None:
    assert describe(ARABIC_LAPTOP) == "Laptop (Chrome), Arabic, light"


def test_describe_gives_a_larger_text_size() -> None:
    small_phone = replace(
        ARABIC_LAPTOP, device="iPhone SE", locale="fr-FR", text_scale=2.0, color_scheme="dark"
    )
    assert describe(small_phone) == "iPhone SE, French, 200% text, dark"


def test_describe_leaves_out_a_text_size_that_rounds_to_the_usual_one() -> None:
    assert describe(replace(ARABIC_LAPTOP, text_scale=1.004)) == "Laptop (Chrome), Arabic, light"


def test_describe_gives_the_tag_of_a_language_it_has_no_name_for() -> None:
    welsh = replace(ARABIC_LAPTOP, locale="cy-GB", text_scale=0.85)
    assert describe(welsh) == "Laptop (Chrome), cy-GB, 85% text, light"


@pytest.mark.usefixtures("database")
def test_groups_come_most_severe_first() -> None:
    run = a_run(state="finished", merge_status="merged")
    for order, severity in enumerate(("minor", "blocker", "cosmetic", "major")):
        group = FindingGroup.objects.create(
            run=run, title=f"A {severity} problem", kind="bug", severity=severity
        )
        a_finding(run, "less-motion", f"Seen as {severity}", order=order, group=group)
    groups = shown(run)["groups"]
    assert [group["severity"] for group in groups] == ["blocker", "major", "minor", "cosmetic"]
    assert [group["title"] for group in groups] == [
        "A blocker problem",
        "A major problem",
        "A minor problem",
        "A cosmetic problem",
    ]
    assert [[finding["title"] for finding in group["findings"]] for group in groups] == [
        ["Seen as blocker"],
        ["Seen as major"],
        ["Seen as minor"],
        ["Seen as cosmetic"],
    ]


@pytest.mark.usefixtures("database")
def test_groups_of_one_severity_come_in_the_order_they_were_made() -> None:
    run = a_run(state="finished", merge_status="merged")
    for title in ("Zebra crossing hidden", "Apple Pay missing"):
        group = FindingGroup.objects.create(
            run=run, title=title, kind="usability", severity="major"
        )
        a_finding(run, "less-motion", title, order=0, group=group)
    assert [group["title"] for group in shown(run)["groups"]] == [
        "Zebra crossing hidden",
        "Apple Pay missing",
    ]


@pytest.mark.usefixtures("database")
def test_a_group_holds_its_findings_and_their_pages_in_order() -> None:
    run = a_run(state="finished", merge_status="merged")
    group = FindingGroup.objects.create(
        run=run, title="Pay button hidden under the keyboard", kind="bug", severity="major"
    )
    a_finding(run, "right-to-left", "Pay is under the keys", order=2, group=group, page="/basket")
    a_finding(
        run,
        "less-motion",
        "Cannot reach Pay",
        order=0,
        group=group,
        severity="blocker",
        screenshots=("less-motion/screenshots/03.jpg", "less-motion/screenshots/04.jpg"),
    )
    a_finding(run, "right-to-left", "Pay hidden again", order=1, group=group)
    a_finding(run, "less-motion", "Pay is off the screen", order=3, group=group, page="/pay")
    a_finding(run, "less-motion", "Pay is somewhere", order=4, group=group, page="")
    (only,) = shown(run)["groups"]
    assert {name: only[name] for name in ("title", "kind", "severity", "pages")} == {
        "title": "Pay button hidden under the keyboard",
        "kind": "bug",
        "severity": "major",
        "pages": ["/checkout", "/basket", "/pay"],
    }
    assert [finding["title"] for finding in only["findings"]] == [
        "Cannot reach Pay",
        "Pay hidden again",
        "Pay is under the keys",
        "Pay is off the screen",
        "Pay is somewhere",
    ]
    assert only["findings"][0] == {
        "tester": "iPhone 13, French, light",
        "source": "less-motion",
        "title": "Cannot reach Pay",
        "severity": "blocker",
        "page": "/checkout",
        "steps": ["Opened /checkout", "Pressed Pay"],
        "expected": "The order is placed.",
        "actual": "Cannot reach Pay.",
        "screenshots": ["less-motion/screenshots/03.jpg", "less-motion/screenshots/04.jpg"],
    }
    assert only["findings"][2]["tester"] == "Pixel 7, Arabic, 115% text, light"


@pytest.mark.usefixtures("database")
def test_a_tester_s_step_and_findings_are_counted_while_it_runs() -> None:
    run = a_run(state="running", persona_ids=["less-motion", "right-to-left", "long-labels"])
    # Made out of the run's order, as nothing promises the rows come in it.
    a_tester(run, "long-labels", "waiting")
    motion = a_tester(run, "less-motion", "running")
    saved_steps(motion, 3, 14, 1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13)
    saved_steps(a_tester(run, "right-to-left", "finished"), *range(1, 21))
    for order in range(3):
        a_finding(run, "less-motion", f"Problem {order}", order=order)
    a_finding(run, "scripted", "Text too small", order=3)
    # The same persona in another run counts there and not here.
    earlier = a_run(state="finished", persona_ids=["less-motion"])
    saved_steps(a_tester(earlier, "less-motion", "finished"), *range(1, 31))
    a_finding(earlier, "less-motion", "Problem in an earlier run", order=0)
    page = shown(run)
    assert page["testers"] == [
        {
            "persona": "less-motion",
            "description": "iPhone 13, French, light",
            "status": "running",
            "step": 14,
            "findings": 3,
        },
        {
            "persona": "right-to-left",
            "description": "Pixel 7, Arabic, 115% text, light",
            "status": "finished",
            "step": 20,
            "findings": 0,
        },
        {
            "persona": "long-labels",
            "description": "Laptop (Chrome), Russian, dark",
            "status": "waiting",
            "step": 0,
            "findings": 0,
        },
    ]


@pytest.mark.usefixtures("database")
def test_done_counts_the_testers_that_have_ended() -> None:
    ids = ["less-motion", "right-to-left", "long-labels", "skims", "first-visit"]
    run = a_run(state="running", persona_ids=ids)
    for persona, status in zip(
        ids, ("finished", "incomplete", "failed", "running", "waiting"), strict=True
    ):
        a_tester(run, persona, status)
    assert shown(run)["done"] == 3


@pytest.mark.usefixtures("database")
def test_a_removed_persona_is_described_by_its_id() -> None:
    run = a_run(state="finished", persona_ids=["since-retired"], merge_status="merged")
    a_tester(run, "since-retired", "finished")
    group = FindingGroup.objects.create(run=run, title="Pay fails", kind="bug", severity="major")
    a_finding(run, "since-retired", "Pay fails", order=0, group=group)
    page = shown(run)
    assert [(t["persona"], t["description"]) for t in page["testers"]] == [
        ("since-retired", "since-retired")
    ]
    assert page["groups"][0]["findings"][0]["tester"] == "since-retired"


@pytest.mark.usefixtures("database")
def test_findings_without_a_group_are_listed_apart() -> None:
    run = a_run(state="finished", merge_status="skipped")
    a_tester(run, "less-motion", "finished")
    a_finding(run, "less-motion", "Pay fails", order=1)
    a_finding(run, "scripted", "Text too small", order=0, severity="minor", page="/")
    page = shown(run)
    assert page["groups"] == []
    assert [(f["tester"], f["source"], f["title"]) for f in page["ungrouped"]] == [
        ("Scripted checks", "scripted", "Text too small"),
        ("iPhone 13, French, light", "less-motion", "Pay fails"),
    ]
    assert page["run"]["merge_status"] == "skipped"
    assert page["note"] == OBSERVATIONS


@pytest.mark.usefixtures("database")
def test_the_run_says_who_started_it_and_what_it_has_cost() -> None:
    Person.objects.create(github_id=WALKER, login="octocat", allowed=True, checked_at=CREATED)
    run = a_run(
        state="failed",
        reason="The app did not answer.",
        started_at=CREATED + timedelta(minutes=1),
        finished_at=CREATED + timedelta(minutes=9),
        merge_status="failed",
    )
    Run.objects.filter(id=run.id).update(created_at=CREATED)
    run.refresh_from_db()
    for usd in ("0.125", "0.5", "0.0004"):
        Charge.objects.create(
            run=run,
            spender="less-motion",
            model="a-model",
            usd=Decimal(usd),
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cache_write_tokens=0,
            at=CREATED,
        )
    assert shown(run, place=4, may_stop=True, stopping=True)["run"] == {
        "id": run.id,
        "state": "failed",
        "reason": "The app did not answer.",
        "mode": "full",
        "app_name": "Corner Shop",
        "repository": SHOP,
        "ref": "trunk",
        "commit": SHOP_HEAD,
        "started_by_login": "octocat",
        "created_at": CREATED.isoformat(),
        "started_at": (CREATED + timedelta(minutes=1)).isoformat(),
        "finished_at": (CREATED + timedelta(minutes=9)).isoformat(),
        "place": None,  # it is not queued
        "cost_usd": 0.6254,
        "merge_status": "failed",
        "may_stop": False,  # it is over
        "stopping": False,  # it is over
        "max_actions": 30,
        "token_name": "",
        "client_name": "",
        "awaiting": None,
        "may_approve": False,
        "spent_today_usd": None,
    }


@pytest.mark.usefixtures("database")
def test_a_runs_page_gives_its_actions() -> None:
    assert shown(a_run(max_actions=17))["run"]["max_actions"] == 17


@pytest.mark.usefixtures("database")
def test_a_run_nobody_known_started_has_no_login() -> None:
    local = a_run(started_by=None, repository="", ref="", commit="", source="/checkouts/shop")
    gone = a_run(started_by=9009)
    assert shown(local)["run"]["started_by_login"] == ""
    assert shown(gone)["run"]["started_by_login"] == ""
    assert shown(local)["run"]["cost_usd"] == 0.0


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("state", ["finished", "failed", "cancelled"])
def test_a_run_that_is_over_cannot_be_stopped(state: str) -> None:
    assert shown(a_run(state=state), may_stop=True)["run"]["may_stop"] is False


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("state", ["queued", "preparing", "checking", "running", "merging"])
def test_a_run_asked_to_stop_is_stopping_and_cannot_be_stopped_again(state: str) -> None:
    run = a_run(state=state)
    assert shown(run, may_stop=True)["run"]["stopping"] is False
    asked = shown(run, may_stop=True, stopping=True)["run"]
    assert (asked["stopping"], asked["may_stop"]) == (True, False)


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("state", ["finished", "failed", "cancelled"])
def test_a_run_that_is_over_is_not_stopping(state: str) -> None:
    assert shown(a_run(state=state), stopping=True)["run"]["stopping"] is False


@pytest.mark.usefixtures("database")
def test_a_place_counts_only_while_the_run_is_queued() -> None:
    assert shown(a_run(state="queued"), place=3)["run"]["place"] == 3
    # The queue let the run go and it started between the two reads.
    assert shown(a_run(state="preparing"), place=3)["run"]["place"] is None


@pytest.mark.usefixtures("database")
def test_the_page_gives_the_hosts_the_run_saved() -> None:
    # In the order saved, and a redacted name as it is, though it is no host name.
    saved = {
        "reached": ["tile.openstreetmap.org", "api.stripe.com"],
        "refused": ["[password].example.org", "evil.example"],
        "more_refused": 7,
    }
    run = a_run(state="finished", hosts=saved)
    assert shown(run)["hosts"] == saved


@pytest.mark.usefixtures("database")
def test_the_page_gives_no_hosts_for_a_run_that_saved_none() -> None:
    page = shown(a_run(state="failed", reason="the orchestrator restarted"))
    assert "hosts" in page
    assert page["hosts"] is None


# ---------------------------------------------------------------- screenshots

SHOT = "walker/screenshots/03.jpg"
SHOP_03 = b"\xff\xd8shop-03"


@pytest.fixture
def results(tmp_path: Path) -> Path:
    folder = tmp_path / "results"
    folder.mkdir(mode=0o700)
    return folder


def saved_shot(results: Path, run: Run, path: str, data: bytes) -> None:
    """Write `data` at `path` in the run's folder of results, as a run saves a screenshot."""
    file = results / run.id / path
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file.write_bytes(data)


def listing(run: Run, *paths: str) -> Finding:
    """A finding of the run that lists `paths` as its screenshots."""
    return a_finding(run, "walker", "Pay is hidden", order=0, screenshots=paths)


def served(run: Run, path: str, results: Path) -> bytes:
    """The screenshot at `path` as the orchestrator sends it: one that a finding of the run
    lists, read from the run's folder."""
    check_listed(run, path)
    return read_screenshot(results / run.id, path)


@pytest.mark.usefixtures("database")
def test_a_finding_s_screenshot_comes_back_whole(results: Path) -> None:
    run = a_run(state="finished")
    checked = "checks/less-motion/small-text.jpg"
    saved_shot(results, run, SHOT, SHOP_03)
    saved_shot(results, run, checked, b"\xff\xd8small-text")
    listing(run, "walker/screenshots/02.jpg", SHOT)
    a_finding(run, "scripted", "Text too small", order=1, screenshots=(checked,))
    assert served(run, SHOT, results) == SHOP_03
    assert served(run, checked, results) == b"\xff\xd8small-text"


@pytest.mark.usefixtures("database")
def test_a_path_no_finding_lists_is_refused(results: Path) -> None:
    run = a_run(state="finished")
    saved_shot(results, run, SHOT, SHOP_03)
    saved_shot(results, run, "walker/screenshots/04.jpg", b"\xff\xd8shop-04")
    listing(run, "walker/screenshots/04.jpg")
    # A step's screenshot, and another run's finding, list the path; neither is this run's
    # finding.
    saved_steps(a_tester(run, "walker", "finished"), 3)
    listing(a_run(state="finished"), SHOT)
    with pytest.raises(NoSuchScreenshot):
        served(run, SHOT, results)


@pytest.mark.usefixtures("database")
def test_a_listed_screenshot_that_is_not_there_is_refused(results: Path) -> None:
    run = a_run(state="finished")
    listing(run, SHOT)
    with pytest.raises(NoSuchScreenshot):  # the run has no folder
        served(run, SHOT, results)
    saved_shot(results, run, "walker/screenshots/04.jpg", b"\xff\xd8shop-04")
    with pytest.raises(NoSuchScreenshot):  # it has a folder without the file
        served(run, SHOT, results)


# Paths out of the run's folder, filled in with the results folder and another run's id.
LEAVING = [
    "../other/x.jpg",
    "{results}/x.jpg",
    "walker/../../x.jpg",
    "walker/../../{other}/walker/screenshots/03.jpg",
]
LEAVING_IDS = ["up-and-across", "absolute", "down-and-up", "into-another-run"]


def leaving(results: Path, template: str) -> tuple[Run, str]:
    """A run, and the path `template` gives, which one of its findings lists and which leads
    out of the run's folder to a file that is there: in the folder of results, or in another
    run's folder."""
    run = a_run(state="finished")
    other = a_run(state="finished")
    saved_shot(results, run, SHOT, SHOP_03)
    saved_shot(results, other, SHOT, b"\xff\xd8other-run")
    (results / "other").mkdir()
    (results / "other" / "x.jpg").write_bytes(b"\xff\xd8other")
    (results / "x.jpg").write_bytes(b"\xff\xd8results")
    path = template.format(results=results, other=other.id)
    listing(run, SHOT, path)
    return run, path


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("template", LEAVING, ids=LEAVING_IDS)
def test_paths_that_leave_the_run_s_folder_are_refused(results: Path, template: str) -> None:
    run, path = leaving(results, template)
    with pytest.raises(NoSuchScreenshot):
        served(run, path, results)


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("template", LEAVING, ids=LEAVING_IDS)
def test_the_check_of_where_a_path_leads_refuses_them_on_its_own(
    results: Path, template: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def following(folder: Path, path: str) -> bytes:
        return (folder / path).read_bytes()  # through .., links and an absolute path

    run, path = leaving(results, template)
    assert following(results / run.id, path).startswith(b"\xff\xd8")  # it would read them
    monkeypatch.setattr(run_page, "_read", following)
    with pytest.raises(NoSuchScreenshot):
        served(run, path, results)


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("template", LEAVING, ids=LEAVING_IDS)
def test_the_walk_refuses_them_on_its_own(results: Path, template: str) -> None:
    run, path = leaving(results, template)
    with pytest.raises(NoSuchScreenshot):
        run_page._read(results / run.id, path)


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("path", ["walker/./screenshots/03.jpg", "walker//screenshots/03.jpg"])
def test_a_path_with_an_empty_or_dot_part_is_refused(results: Path, path: str) -> None:
    run = a_run(state="finished")
    saved_shot(results, run, SHOT, SHOP_03)  # where the path leads
    listing(run, SHOT, path)
    with pytest.raises(NoSuchScreenshot):
        served(run, path, results)


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    ("link", "target", "path"),
    [
        ("walker/screenshots/04.jpg", None, "walker/screenshots/04.jpg"),
        ("walker/screenshots/04.jpg", "03.jpg", "walker/screenshots/04.jpg"),
        ("walker/shots", "screenshots", "walker/shots/03.jpg"),
        ("walker/screenshots/04.jpg", "04.jpg", "walker/screenshots/04.jpg"),
    ],
    ids=["to-a-file-outside", "to-a-file-inside", "a-folder-on-the-way", "to-itself"],
)
def test_a_symlinked_screenshot_is_refused(
    results: Path, tmp_path: Path, link: str, target: str | None, path: str
) -> None:
    run = a_run(state="finished")
    saved_shot(results, run, SHOT, SHOP_03)
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"\xff\xd8outside")
    (results / run.id / link).symlink_to(outside if target is None else target)
    listing(run, SHOT, path)
    with pytest.raises(NoSuchScreenshot):
        served(run, path, results)
    assert served(run, SHOT, results) == SHOP_03


@pytest.mark.usefixtures("database")
def test_a_run_folder_that_is_a_link_is_refused(results: Path, tmp_path: Path) -> None:
    run = a_run(state="finished")
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "walker" / "screenshots").mkdir(parents=True)
    (elsewhere / SHOT).write_bytes(SHOP_03)
    (results / run.id).symlink_to(elsewhere)
    listing(run, SHOT)
    with pytest.raises(NoSuchScreenshot):
        served(run, SHOT, results)


@pytest.mark.usefixtures("database")
def test_a_screenshot_over_the_limit_is_refused(results: Path) -> None:
    run = a_run(state="finished")
    at_most = b"\xff\xd8" + b"\x01" * (MOST_SCREENSHOT - 2)
    saved_shot(results, run, "walker/screenshots/04.jpg", at_most)
    saved_shot(results, run, "walker/screenshots/05.jpg", at_most + b"\x02")
    listing(run, "walker/screenshots/04.jpg", "walker/screenshots/05.jpg")
    assert served(run, "walker/screenshots/04.jpg", results) == at_most
    with pytest.raises(NoSuchScreenshot):
        served(run, "walker/screenshots/05.jpg", results)
    assert MOST_SCREENSHOT == 4 * 1024**2


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("make", [os.mkdir, os.mkfifo], ids=["folder", "pipe"])
def test_a_screenshot_that_is_not_a_regular_file_is_refused(
    results: Path, make: Callable[[Path], None]
) -> None:
    run = a_run(state="finished")
    saved_shot(results, run, SHOT, SHOP_03)
    make(results / run.id / "walker/screenshots/04.jpg")  # a pipe must not block the read
    listing(run, "walker/screenshots/04.jpg")
    with pytest.raises(NoSuchScreenshot):
        served(run, "walker/screenshots/04.jpg", results)


@pytest.mark.parametrize(
    ("path", "passes"),
    [
        (SHOT, True),
        ("a" * 251 + ".jpg", True),  # 255 characters
        (".walker/..screenshots/...jpg", True),
        ("a" * 252 + ".jpg", False),
        ("walker/../03.jpg", False),
        ("walker/./03.jpg", False),
        ("walker//03.jpg", False),
        ("/etc/x.jpg", False),
        ("walker/screenshots/03.png", False),
        ("walker/screenshots/03 4.jpg", False),
        ("", False),
        (3, False),
    ],
)
def test_a_screenshot_s_path_is_names_joined_by_slashes_ending_jpg(
    path: object, passes: bool
) -> None:
    assert is_screenshot_path(path) is passes


# The pattern that the check replaced, kept to show that the replacement accepts the same strings.
_OLD_PATTERN = re.compile(
    r"(?!\.{1,2}(?:/|$))[A-Za-z0-9._-]+(?:/(?!\.{1,2}(?:/|$))[A-Za-z0-9._-]+)*\.jpg"
)


@pytest.mark.parametrize(
    "path",
    [
        "a.jpg",
        "walker/screenshots/03.jpg",
        "..jpg",
        ".jpg",
        "a/.jpg",
        "./a.jpg",
        "a/../b.jpg",
        "a//b.jpg",
        "/a.jpg",
        "a.jpg/",
        "a b.jpg",
        "a\nb.jpg",
        "a.JPG",
        "a.jpg\n",
        "a/b/c/d.jpg",
        "...jpg",
        "a/..jpg",
        "../a.jpg",
        "a/..",
        "a" * 251 + ".jpg",
        "a" * 252 + ".jpg",
        "-" * 200 + ".jpgx",
        "." * 251 + ".jpg",
    ],
)
def test_the_check_accepts_the_strings_the_old_pattern_did(path: str) -> None:
    old = len(path) <= SCREENSHOT_PATH_MOST and _OLD_PATTERN.fullmatch(path) is not None
    assert is_screenshot_path(path) is old


def test_the_socket_checks_a_screenshot_s_path_by_the_same_rule() -> None:
    """The web process answers a path this rule refuses without asking the orchestrator, so the
    socket must refuse no other."""
    assert server._OPS["screenshot"]["path"][0] is is_screenshot_path
