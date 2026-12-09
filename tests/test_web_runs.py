"""The Runs page: who may see it, the runs it lists, and the run its form starts."""

import locale
import re
from collections.abc import Iterator
from dataclasses import replace
from html import unescape
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client

from footfall.orchestrator.client import RunListing, Started
from footfall.orchestrator.visible import NO_ACCESS
from tests.test_web import (
    DOMAIN,
    INSTALLED,
    OCTOCAT,
    READABLE,
    orchestrator,
    sign_in,
    the_domain,
)
from tests.web_fakes import FakeOrchestrator

__all__ = ["orchestrator", "the_domain"]  # the autouse fixtures of the web tests
OTHER = "Negroni-Venture-Studios/footfall"
FROM_GITHUB = RunListing(
    id="r_k7m2q4x6v3b6n5p5t2w7y4z3ab",
    state="running",
    mode="full",
    app_name="Snug",
    repository=READABLE,
    ref="main",
    commit="3f2a9c1e5b7d04a68c2e1f3b5d7a9c0e2f4b6d8a",
    started_by_login="hubot",
    created_at="2026-12-09T15:02:41+00:00",
    finished_at=None,
)
FROM_A_FOLDER = RunListing(
    id="r_hello2world3tiny4tasks5abc",
    state="finished",
    mode="quick",
    app_name="Tiny Tasks",
    repository="",
    ref="",
    commit="",
    started_by_login="",
    created_at="2026-12-08T09:05:00+01:00",
    finished_at="2026-12-08T09:07:00+01:00",
)
STARTED = Started("r_started2run3for4octocat5xy", 3)
NO_SUCH_REF = f"{READABLE} has no branch, tag, or commit called trunk."
QUICK_HINT = "Footfall runs only the scripted checks and uses no model."
FULL_HINT = "The AI testers follow the scripted checks and spend money on the model."


@pytest.fixture
def client(web_database: Path) -> Client:
    return Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")


@pytest.fixture
def signed_in(client: Client, orchestrator: FakeOrchestrator) -> FakeOrchestrator:
    """`octocat`, signed in, who can read two repositories."""
    sign_in(client, orchestrator)
    person = orchestrator.people[OCTOCAT]
    orchestrator.people[OCTOCAT] = replace(person, repositories=[OTHER, READABLE])
    return orchestrator


def calls(orchestrator: FakeOrchestrator, name: str) -> list[dict[str, object]]:
    return [fields for operation, fields in orchestrator.calls if operation == name]


def row_of(body: str, run_id: str) -> str:
    """The table row that links to the run."""
    rows: list[str] = [one for one in re.findall(r"<tr>.*?</tr>", body, re.DOTALL) if run_id in one]
    assert len(rows) == 1, f"one row should link to {run_id}"
    return rows[0]


def form(**typed: str) -> dict[str, str]:
    """The form as the browser sends it, with a full run of a brief that is not the default
    at a ref that is not the default branch, and what else the test typed."""
    sent = {"repository": READABLE, "ref": "trunk", "mode": "full", "brief": "checkout"}
    return {**sent, "focus": "", **typed}


def test_the_runs_page_needs_sign_in(client: Client, orchestrator: FakeOrchestrator) -> None:
    orchestrator.app = INSTALLED
    for response in (client.get("/runs"), client.post("/runs", form())):
        assert (response.status_code, response["Location"]) == (302, "/signin")
        assert response["Cache-Control"] == "no-store"
    assert not calls(orchestrator, "runs_for")
    assert not calls(orchestrator, "start_from_github")


def test_the_runs_page_lists_the_person_s_runs(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.runs = [FROM_GITHUB, FROM_A_FOLDER]
    response = client.get("/runs")
    body = response.content.decode()
    assert response.status_code == 200
    assert calls(signed_in, "runs_for") == [{"by": OCTOCAT}]
    assert "<h1>Runs</h1>" in body
    assert "<h2>Recent runs</h2>" in body
    for column in ("Run", "Repository", "State", "Started by", "Started"):
        assert f'<th scope="col">{column}</th>' in body
    github = row_of(body, FROM_GITHUB.id)
    assert f"<td><code>{FROM_GITHUB.id}</code></td>" in github
    assert (
        f'<td><a href="/runs/{FROM_GITHUB.id}">Negroni-Venture-Studios/snug at 3f2a9c1</a></td>'
        in github
    )
    assert github.count("<a ") == 1
    assert "<td>Running</td>" in github
    assert "<td>hubot</td>" in github
    assert "<td>9 Dec 2026, 15:02 UTC</td>" in github
    local = row_of(body, FROM_A_FOLDER.id)
    assert f"<td><code>{FROM_A_FOLDER.id}</code></td>" in local
    assert (
        f'<td><a href="/runs/{FROM_A_FOLDER.id}">Tiny Tasks, from a local folder</a></td>' in local
    )
    assert local.count("<a ") == 1
    assert "<td>Finished</td>" in local
    assert "<td>Command line</td>" in local
    assert "<td>8 Dec 2026, 08:05 UTC</td>" in local
    assert body.index(FROM_GITHUB.id) < body.index(FROM_A_FOLDER.id)
    assert "No runs yet." not in body
    assert "<script" not in body
    assert " style=" not in body


def test_a_cancelled_run_is_listed_as_stopped(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.runs = [replace(FROM_GITHUB, state="cancelled")]
    body = client.get("/runs").content.decode()
    assert "<td>Stopped</td>" in row_of(body, FROM_GITHUB.id)
    assert "ancelled" not in body


@pytest.fixture
def french_month_names() -> Iterator[None]:
    """Month names in French, where `%b` gives `déc.` for December, for as long as a test
    runs. Not every machine has the locale."""
    before = locale.setlocale(locale.LC_TIME)
    try:
        locale.setlocale(locale.LC_TIME, "fr_FR.UTF-8")
    except locale.Error:
        pytest.skip("this machine has no fr_FR.UTF-8 locale")
    try:
        yield
    finally:
        locale.setlocale(locale.LC_TIME, before)


@pytest.mark.usefixtures("french_month_names")
def test_the_month_is_in_english_whatever_the_locale(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.runs = [FROM_GITHUB]
    body = client.get("/runs").content.decode()
    assert "<td>9 Dec 2026, 15:02 UTC</td>" in row_of(body, FROM_GITHUB.id)


def test_the_form_asks_for_a_quick_run_of_the_default_brief(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    body = unescape(client.get("/runs").content.decode())
    assert "<h2>Start a run</h2>" in body
    assert '<form method="post" action="/runs">' in body
    assert 'name="csrfmiddlewaretoken"' in body
    assert '<option value="Negroni-Venture-Studios/footfall">' in body
    assert '<option value="Negroni-Venture-Studios/snug">' in body
    for label in ("Repository", "Branch, tag, or commit", "Brief", "Focus (optional)"):
        assert f">{label}</label>" in body
    assert "Leave it empty for the default branch." in body
    assert "The name of a brief in the repository's briefs folder." in body
    assert 'name="ref" type="text"' in body
    assert 'name="brief" type="text"' in body
    assert 'value="default"' in body
    assert "<legend>Mode</legend>" in body
    assert 'value="quick" checked' in body
    assert 'value="full" checked' not in body
    assert QUICK_HINT in body
    assert FULL_HINT in body
    assert '<button type="submit">Start the run</button>' in body


def test_starting_a_run_redirects_to_its_page(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.started = STARTED
    assert client.get("/runs").status_code == 200  # sets the CSRF cookie
    checking = Client(
        enforce_csrf_checks=True,
        HTTP_HOST=DOMAIN,
        HTTP_X_FORWARDED_PROTO="https",
        HTTP_ORIGIN=f"https://{DOMAIN}",
        HTTP_REFERER=f"https://{DOMAIN}/runs",
    )
    checking.cookies = client.cookies
    token = client.cookies[settings.CSRF_COOKIE_NAME].value
    assert checking.post("/runs", form()).status_code == 403
    assert not calls(signed_in, "start_from_github")
    response = checking.post("/runs", {**form(), "csrfmiddlewaretoken": token})
    assert (response.status_code, response["Location"]) == (302, f"/runs/{STARTED.run_id}")
    assert response["Cache-Control"] == "no-store"
    assert calls(signed_in, "start_from_github") == [
        {
            "by": OCTOCAT,
            "repository": READABLE,
            "ref": "trunk",
            "mode": "full",
            "brief": "checkout",
            "focus": None,
        }
    ]


def test_a_refused_start_shows_why_and_keeps_what_was_typed(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.refusals["start_from_github"] = NO_SUCH_REF
    signed_in.runs = [FROM_GITHUB]
    focus = "the gauge cards on /gauges"
    response = client.post("/runs", form(focus=f"  {focus}  "))
    body = unescape(response.content.decode())
    assert response.status_code == 400
    assert f'<p class="error" role="alert">{NO_SUCH_REF}</p>' in body
    assert calls(signed_in, "start_from_github")[0]["focus"] == focus
    assert '<option value="Negroni-Venture-Studios/snug" selected>' in body
    assert '<option value="Negroni-Venture-Studios/footfall">' in body
    assert 'value="trunk"' in body
    assert 'value="checkout"' in body
    assert 'value="default"' not in body
    assert 'value="full" checked' in body
    assert 'value="quick" checked' not in body
    assert f">{focus}</textarea>" in body
    assert FROM_GITHUB.id in body  # the list is still there


def test_a_person_who_reads_no_repositories_sees_no_form(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    person = signed_in.people[OCTOCAT]
    signed_in.people[OCTOCAT] = replace(person, repositories=[])
    body = client.get("/runs").content.decode()
    assert "Footfall's GitHub App cannot read any of your repositories yet." in body
    assert 'action="/runs"' not in body
    assert "Start the run" not in body
    assert "No runs yet." in body


def test_the_runs_page_is_not_cached(client: Client, signed_in: FakeOrchestrator) -> None:
    assert client.get("/runs")["Cache-Control"] == "no-store"
    started = client.post("/runs", form())
    assert (started.status_code, started["Cache-Control"]) == (302, "no-store")
    signed_in.refusals["start_from_github"] = NO_SUCH_REF
    refused = client.post("/runs", form())
    assert (refused.status_code, refused["Cache-Control"]) == (400, "no-store")


def test_someone_the_orchestrator_no_longer_lets_in_is_asked_to_sign_in_again(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.refusals["runs_for"] = NO_ACCESS
    response = client.get("/runs")
    body = response.content.decode()
    assert response.status_code == 403
    assert response["Cache-Control"] == "no-store"
    assert NO_ACCESS in body
    assert 'href="/signin/github"' in body
    assert "Start the run" not in body


def test_someone_who_lost_access_since_the_page_loaded_starts_nothing(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    assert client.get("/runs").status_code == 200
    person = signed_in.people[OCTOCAT]
    signed_in.people[OCTOCAT] = replace(person, allowed=False)
    response = client.post("/runs", form())
    assert (response.status_code, response["Location"]) == (302, "/signin")
    assert not calls(signed_in, "start_from_github")


def test_a_list_refused_for_another_reason_is_unavailable(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.refusals["runs_for"] = "by must be a whole number from 1 to 9223372036854775807"
    response = client.get("/runs")
    body = response.content.decode()
    assert response.status_code == 503
    assert response["Cache-Control"] == "no-store"
    assert "Footfall is starting or stopping." in body
    assert "whole number" not in body


def test_the_runs_page_takes_only_get_and_post(client: Client, signed_in: FakeOrchestrator) -> None:
    assert client.delete("/runs").status_code == 405


def test_the_home_page_links_to_runs(client: Client, signed_in: FakeOrchestrator) -> None:
    person = signed_in.people[OCTOCAT]
    signed_in.people[OCTOCAT] = replace(person, admin=False)
    body = client.get("/").content.decode()
    assert "You're an admin." not in body
    assert '<a href="/runs">Runs</a>' in body
