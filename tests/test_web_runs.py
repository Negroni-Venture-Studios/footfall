"""The Runs page: who may see it, the runs it lists, and the run its form starts. A run's page,
its Stop button, and its screenshots."""

import locale
import re
from collections.abc import Iterator
from dataclasses import replace
from html import escape, unescape
from pathlib import Path
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import connections
from django.test import Client
from django.urls import reverse

from footfall.orchestrator.client import (
    FindingView,
    GroupView,
    HostsView,
    PersonAccess,
    PersonaLine,
    RunListing,
    RunPage,
    RunSummary,
    Started,
)
from footfall.orchestrator.run_page import NO_SUCH_SCREENSHOT
from footfall.orchestrator.visible import NO_ACCESS, NO_SUCH_RUN, NOT_YOURS
from footfall.tester.report import OBSERVATIONS
from footfall.web.runs import START_TOKENS, _row
from footfall.web.sessions import SessionStore, end_sessions_of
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
    findings=4,
    testers=12,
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
    findings=0,
    testers=1,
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


def token_in(body: str) -> str:
    """The single-use token that the form in a Runs page carries."""
    found = re.findall(r'<input type="hidden" name="start_token" value="([^"]+)">', body)
    assert len(found) == 1, "the form should carry one token"
    return str(found[0])


def loaded(client: Client, **typed: str) -> dict[str, str]:
    """The form as the browser sends it from a Runs page it has just loaded, with that
    page's token."""
    return form(start_token=token_in(client.get("/runs").content.decode()), **typed)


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
    assert '<h1 class="page-title">Runs</h1>' in body
    assert '<h2 id="recent">Recent runs</h2>' in body
    for column in ("Run", "State", "Started by", "Started (UTC)"):
        assert f'<th scope="col">{column}</th>' in body
    assert '<th scope="col" class="r">Findings</th>' in body
    github = row_of(body, FROM_GITHUB.id)
    assert (
        f'<a class="run-link" href="/runs/{FROM_GITHUB.id}">Negroni-Venture-Studios/snug '
        '<span class="at">at <span class="mono">3f2a9c1</span> (main)</span></a>'
    ) in github
    assert github.count("<a ") == 1
    assert '<span class="sub">Full, 12 testers</span>' in github
    assert '<span class="label label-live">Running</span>' in github
    assert '<td class="r" data-label="Findings">4 so far</td>' in github
    assert '<td class="muted" data-label="By">hubot</td>' in github
    assert '<td class="when">9 Dec 2026, 15:02</td>' in github
    local = row_of(body, FROM_A_FOLDER.id)
    assert (
        f'<a class="run-link" href="/runs/{FROM_A_FOLDER.id}">Tiny Tasks '
        '<span class="at">from a local folder</span></a>'
    ) in local
    assert local.count("<a ") == 1
    assert '<span class="sub">Quick</span>' in local
    assert '<span class="label label-ok">Finished</span>' in local
    assert '<td class="r" data-label="Findings">None</td>' in local
    assert '<td class="muted" data-label="By">Command line</td>' in local
    assert '<td class="when">8 Dec 2026, 08:05</td>' in local
    assert body.index(FROM_GITHUB.id) < body.index(FROM_A_FOLDER.id)
    assert "No runs yet." not in body
    assert "<script" not in body
    assert " style=" not in body


def test_a_row_names_the_repository_its_commit_and_its_ref() -> None:
    row = _row(FROM_GITHUB)
    assert (row.id, row.repository, row.commit, row.ref) == (
        FROM_GITHUB.id,
        READABLE,
        "3f2a9c1",
        "main",
    )
    assert _row(replace(FROM_GITHUB, ref="")).ref == ""
    local = _row(FROM_A_FOLDER)
    assert (local.repository, local.commit, local.ref) == ("Tiny Tasks", "", "")


@pytest.mark.parametrize(
    ("mode", "testers", "shown"),
    [
        ("full", 12, "Full, 12 testers"),
        ("full", 1, "Full, 1 tester"),
        ("full", 0, "Full"),
        ("quick", 1, "Quick"),
    ],
)
def test_a_full_run_says_how_many_testers_it_has(mode: str, testers: int, shown: str) -> None:
    assert _row(replace(FROM_GITHUB, mode=mode, testers=testers)).mode == shown


@pytest.mark.parametrize(
    ("state", "count", "shown"),
    [
        ("finished", 3, "3"),
        ("finished", 0, "None"),
        ("failed", 0, "None"),
        ("running", 9, "9 so far"),
        ("queued", 0, "None yet"),
    ],
)
def test_the_findings_column(state: str, count: int, shown: str) -> None:
    assert _row(replace(FROM_GITHUB, state=state, findings=count)).findings == shown


@pytest.mark.parametrize(
    ("state", "label", "kind"),
    [
        ("finished", "Finished", "ok"),
        ("failed", "Failed", "danger"),
        ("preparing", "Preparing", "live"),
        ("checking", "Checking", "live"),
        ("running", "Running", "live"),
        ("merging", "Merging", "live"),
        ("cancelled", "Stopped", ""),
        ("queued", "Queued", ""),
    ],
)
def test_a_states_label_has_its_colour(state: str, label: str, kind: str) -> None:
    row = _row(replace(FROM_GITHUB, state=state))
    assert (row.state, row.state_kind) == (label, kind)


def test_the_page_puts_the_list_beside_the_form(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.runs = [FROM_GITHUB]
    body = client.get("/runs").content.decode()
    layout = body.split('<div class="runs-layout">', 1)[1]
    listing, start = layout.split('<aside class="panel start" aria-labelledby="start">', 1)
    assert '<table class="data stack">' in listing
    assert '<h2 id="start">Start a run</h2>' in start
    assert '<form class="form" method="post" action="/runs">' in start


def test_the_stacked_cells_name_themselves(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.runs = [FROM_GITHUB]
    row = row_of(client.get("/runs").content.decode(), FROM_GITHUB.id)
    assert 'data-label="Findings"' in row
    assert 'data-label="By"' in row


def test_a_cancelled_run_is_listed_as_stopped(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.runs = [replace(FROM_GITHUB, state="cancelled")]
    body = client.get("/runs").content.decode()
    assert '<span class="label">Stopped</span>' in row_of(body, FROM_GITHUB.id)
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
    assert '<td class="when">9 Dec 2026, 15:02</td>' in row_of(body, FROM_GITHUB.id)


def test_the_form_asks_for_a_quick_run_of_the_default_brief(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    body = unescape(client.get("/runs").content.decode())
    assert '<h2 id="start">Start a run</h2>' in body
    assert '<form class="form" method="post" action="/runs">' in body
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
    assert '<button class="btn btn-primary btn-wide" type="submit">Start the run</button>' in body


def test_starting_a_run_redirects_to_its_page(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.started = STARTED
    loading = client.get("/runs")  # sets the CSRF cookie
    assert loading.status_code == 200
    start_token = token_in(loading.content.decode())
    checking = Client(
        enforce_csrf_checks=True,
        HTTP_HOST=DOMAIN,
        HTTP_X_FORWARDED_PROTO="https",
        HTTP_ORIGIN=f"https://{DOMAIN}",
        HTTP_REFERER=f"https://{DOMAIN}/runs",
    )
    checking.cookies = client.cookies
    token = client.cookies[settings.CSRF_COOKIE_NAME].value
    assert checking.post("/runs", form(start_token=start_token)).status_code == 403
    assert not calls(signed_in, "start_from_github")
    response = checking.post(
        "/runs", {**form(start_token=start_token), "csrfmiddlewaretoken": token}
    )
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
    response = client.post("/runs", loaded(client, focus=f"  {focus}  "))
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


def test_a_token_starts_one_run_and_a_second_press_starts_nothing(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.started = STARTED
    sent = loaded(client)
    first = client.post("/runs", sent)
    assert (first.status_code, first["Location"]) == (302, f"/runs/{STARTED.run_id}")
    again = client.post("/runs", sent)
    assert (again.status_code, again["Location"]) == (303, "/runs")
    assert again["Cache-Control"] == "no-store"
    assert len(calls(signed_in, "start_from_github")) == 1


def test_a_form_without_a_token_the_session_holds_starts_nothing(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    other = Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    sign_in(other, signed_in, code="def456")
    elsewhere = loaded(other)["start_token"]  # good, but in another session
    assert client.get("/runs").status_code == 200  # this session holds a token of its own
    for sent in (
        form(),
        form(start_token=""),
        form(start_token="no-session-holds-this-token"),
        form(start_token=elsewhere),
    ):
        response = client.post("/runs", sent)
        assert (response.status_code, response["Location"]) == (303, "/runs")
    assert not calls(signed_in, "start_from_github")


def test_a_refused_start_gives_a_new_token_that_works(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.started = STARTED
    signed_in.refusals["start_from_github"] = NO_SUCH_REF
    sent = loaded(client)
    refused = client.post("/runs", sent)
    assert refused.status_code == 400
    fresh = token_in(refused.content.decode())
    assert fresh != sent["start_token"]
    del signed_in.refusals["start_from_github"]
    assert client.post("/runs", sent)["Location"] == "/runs"  # spent by the refused start
    started = client.post("/runs", {**sent, "start_token": fresh})
    assert (started.status_code, started["Location"]) == (302, f"/runs/{STARTED.run_id}")
    assert len(calls(signed_in, "start_from_github")) == 2


def test_the_session_keeps_the_ten_newest_tokens(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.started = STARTED
    tokens = [token_in(client.get("/runs").content.decode()) for _ in range(11)]
    assert len(set(tokens)) == 11
    assert client.session[START_TOKENS] == tokens[1:]
    dropped = client.post("/runs", form(start_token=tokens[0]))
    assert (dropped.status_code, dropped["Location"]) == (303, "/runs")
    assert not calls(signed_in, "start_from_github")
    oldest_kept = client.post("/runs", form(start_token=tokens[1]))
    assert oldest_kept["Location"] == f"/runs/{STARTED.run_id}"


def test_the_token_is_spent_before_the_orchestrator_is_asked_anything(
    client: Client, signed_in: FakeOrchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second request that arrives while the first is still waiting on the orchestrator, to
    check the person or to start the run, reads the session as saved, so the token must be
    gone from the database by then."""
    sent = loaded(client)
    key = client.session.session_key
    held: dict[str, bool] = {}
    asking, starting = signed_in.person, signed_in.start_from_github

    def stored() -> bool:
        return sent["start_token"] in SessionStore(key).get(START_TOKENS, [])

    async def checking_person(person_id: int) -> PersonAccess:
        held["person"] = await sync_to_async(stored)()
        return await asking(person_id)

    async def checking_start(**fields: Any) -> Started:
        held["start_from_github"] = await sync_to_async(stored)()
        return await starting(**fields)

    monkeypatch.setattr(signed_in, "person", checking_person)
    monkeypatch.setattr(signed_in, "start_from_github", checking_start)
    assert stored()
    assert client.post("/runs", sent).status_code == 302
    assert held == {"person": False, "start_from_github": False}


def test_the_page_a_double_click_lands_on_keeps_its_token(
    client: Client, signed_in: FakeOrchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second press of a double-click goes back to the list at once, and the browser shows
    that page while the first press is still starting its run. When the first press ends it
    must not save its own copy of the session over the token that page holds."""
    signed_in.started = STARTED
    sent = loaded(client)
    starting = signed_in.start_from_github
    landed: list[str] = []

    def second_press() -> None:
        other = Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
        other.cookies = client.cookies
        try:
            assert other.post("/runs", sent)["Location"] == "/runs"
            landed.append(token_in(other.get("/runs").content.decode()))
        finally:
            connections.close_all()  # this thread's

    async def slow(**fields: Any) -> Started:
        if not landed:
            await sync_to_async(second_press, thread_sensitive=False)()
        return await starting(**fields)

    monkeypatch.setattr(signed_in, "start_from_github", slow)
    assert client.post("/runs", sent)["Location"] == f"/runs/{STARTED.run_id}"
    assert len(landed) == 1
    again = client.post("/runs", form(start_token=landed[0]))
    assert (again.status_code, again["Location"]) == (302, f"/runs/{STARTED.run_id}")
    assert len(calls(signed_in, "start_from_github")) == 2


def test_a_form_sent_after_signing_out_goes_to_sign_in(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    sent = loaded(client)
    assert client.post("/signout")["Location"] == "/"
    response = client.post("/runs", sent)
    assert (response.status_code, response["Location"]) == (302, "/signin")
    assert not calls(signed_in, "start_from_github")


def test_a_session_ended_as_its_token_is_spent_starts_nothing(
    client: Client, signed_in: FakeOrchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person's sessions end, as when they lose access, after the request has read its
    session and before it saves the spent token."""
    sent = loaded(client)
    asked = len(signed_in.calls)
    load = SessionStore.load

    def then_ended(self: SessionStore) -> dict[str, Any]:
        read = load(self)
        end_sessions_of(OCTOCAT)
        return read

    monkeypatch.setattr(SessionStore, "load", then_ended)
    response = client.post("/runs", sent)
    assert (response.status_code, response["Location"]) == (302, "/signin")
    assert response["Cache-Control"] == "no-store"
    assert signed_in.calls[asked:] == []  # nothing started, and nobody asked about
    assert client.cookies[settings.SESSION_COOKIE_NAME].value == ""  # the session is let go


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
    started = client.post("/runs", loaded(client))
    assert (started.status_code, started["Cache-Control"]) == (302, "no-store")
    signed_in.refusals["start_from_github"] = NO_SUCH_REF
    refused = client.post("/runs", loaded(client))
    assert (refused.status_code, refused["Cache-Control"]) == (400, "no-store")
    spent = client.post("/runs", form())
    assert (spent.status_code, spent["Cache-Control"]) == (303, "no-store")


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
    sent = loaded(client)
    person = signed_in.people[OCTOCAT]
    signed_in.people[OCTOCAT] = replace(person, allowed=False)
    response = client.post("/runs", sent)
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


# ---------------------------------------------------------------- A run's page

WALKER = FindingView(
    tester="iPhone SE, French, 200% text, dark",
    source="walker",
    title="Pay is hidden under the keyboard",
    severity="major",
    page="/checkout",
    steps=["Opened /checkout", "Tapped the card number"],
    expected="The Pay button stays in view.",
    actual="The keyboard covers the Pay button.",
    screenshots=["walker/screenshots/03.jpg"],
)
READER = FindingView(
    tester="Pixel 7, Arabic, light",
    source="reader",
    title="Cannot reach Pay with the keyboard up",
    severity="major",
    page="/cart",
    steps=["Opened /cart", "Typed a voucher"],
    expected="Pay can be pressed.",
    actual="Pay sits under the keyboard.",
    screenshots=["reader/screenshots/07.jpg", "reader/screenshots/08.jpg"],
)
SCRIPTED = FindingView(
    tester="Scripted checks",
    source="scripted",
    title="Text too small on /about",
    severity="minor",
    page="/about",
    steps=["Opened /about"],
    expected="Body text of at least 12 pixels.",
    actual="Body text of 9 pixels.",
    screenshots=[],
)
SNUG = RunSummary(
    id=FROM_GITHUB.id,
    state="running",
    reason="",
    mode="full",
    app_name="Snug",
    repository=READABLE,
    ref="main",
    commit=FROM_GITHUB.commit,
    started_by_login="hubot",
    created_at="2026-12-09T15:02:41+00:00",
    started_at="2026-12-09T15:03:00+00:00",
    finished_at=None,
    place=None,
    cost_usd=12.5,
    merge_status="",
    may_stop=True,
    stopping=False,
    max_actions=25,
)
SNUG_PAGE = RunPage(
    run=SNUG,
    testers=[
        PersonaLine("walker", "iPhone SE, French, 200% text, dark", "finished", 9, 3),
        PersonaLine("reader", "Pixel 7, Arabic, light", "running", 14, 0),
        PersonaLine("lone", "Laptop, Swedish, dark", "running", 5, 1),
    ],
    done=1,
    groups=[
        GroupView(
            title="Pay button hidden under the keyboard",
            kind="bug",
            severity="major",
            pages=["/checkout", "/cart"],
            findings=[WALKER, READER],
        )
    ],
    ungrouped=[SCRIPTED],
    note=OBSERVATIONS,
)
TINY = RunSummary(
    id=FROM_A_FOLDER.id,
    state="finished",
    reason="",
    mode="quick",
    app_name="Tiny Tasks",
    repository="",
    ref="",
    commit="",
    started_by_login="",
    created_at="2026-12-08T09:05:00+01:00",
    started_at="2026-12-08T09:05:30+01:00",
    finished_at="2026-12-08T09:07:00+01:00",
    place=None,
    cost_usd=0.0,
    merge_status="skipped",
    may_stop=False,
    stopping=False,
    max_actions=12,
)
SHOT = "walker/screenshots/03.jpg"
SHOP_03 = b"\xff\xd8\xff\xe0shop-03"
UNKNOWN_RUN = "r_nobody2knows3this4run5xyza"


def a_page(**run: Any) -> RunPage:
    """Snug's page, with the run's fields that the test sets."""
    return replace(SNUG_PAGE, run=replace(SNUG, **run))


def run_address(run_id: str = SNUG.id) -> str:
    return f"/runs/{run_id}"


def shot_address(path: str = SHOT, run_id: str = SNUG.id) -> str:
    return f"/runs/{run_id}/screenshots/{path}"


def csrf_client(client: Client, page: str) -> tuple[Client, str]:
    """A client that enforces CSRF with the session of `client`, and the token of the page it
    loaded."""
    assert client.get(page).status_code == 200  # sets the CSRF cookie
    checking = Client(
        enforce_csrf_checks=True,
        HTTP_HOST=DOMAIN,
        HTTP_X_FORWARDED_PROTO="https",
        HTTP_ORIGIN=f"https://{DOMAIN}",
        HTTP_REFERER=f"https://{DOMAIN}{page}",
    )
    checking.cookies = client.cookies
    return checking, client.cookies[settings.CSRF_COOKIE_NAME].value


def test_a_run_s_page_shows_its_top_line_testers_and_findings(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = SNUG_PAGE
    response = client.get(run_address())
    body = unescape(response.content.decode())
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    assert calls(signed_in, "run_page") == [{"by": OCTOCAT, "run_id": SNUG.id}]
    assert "<title>Negroni-Venture-Studios/snug at 3f2a9c1 (main)</title>" in body
    assert "<h1>Negroni-Venture-Studios/snug at 3f2a9c1 (main)</h1>" in body
    assert (
        "<p>Started by hubot at 15:02 UTC on 9 December 2026. "
        "Running, 1 of 3 testers done. $12.50 so far.</p>"
    ) in body
    assert "<h2>Testers</h2>" in body
    assert "<li>iPhone SE, French, 200% text, dark: finished, 3 findings</li>" in body
    assert "<li>Pixel 7, Arabic, light: running, step 14</li>" in body
    assert "<li>Laptop, Swedish, dark: running, step 5, 1 finding</li>" in body
    assert "<h2>Findings, most severe first</h2>" in body
    assert "<h3>Major: Pay button hidden under the keyboard</h3>" in body
    assert "<p><code>/checkout</code>, <code>/cart</code>. Seen by 2 testers.</p>" in body
    for path, tester in (
        (SHOT, WALKER.tester),
        ("reader/screenshots/07.jpg", READER.tester),
        ("reader/screenshots/08.jpg", READER.tester),
    ):
        address = shot_address(path)
        assert (
            f'<a href="{address}"><img class="thumb" src="{address}" '
            f'alt="Screenshot from {tester}" loading="lazy" width="96"></a>'
        ) in body
    assert body.count("<summary>What each tester saw</summary>") == 2
    assert "<h4>iPhone SE, French, 200% text, dark</h4>" in body
    assert "<li>Opened /checkout</li>\n<li>Tapped the card number</li>" in body
    assert "<dt>Expected</dt>\n<dd>The Pay button stays in view.</dd>" in body
    assert "<dt>Actual</dt>\n<dd>The keyboard covers the Pay button.</dd>" in body
    assert "<h4>Pixel 7, Arabic, light</h4>" in body
    assert "<h2>Findings not grouped</h2>" in body
    assert "<h3>Minor: Text too small on /about</h3>" in body
    assert "<p><code>/about</code>. Seen by 1 tester.</p>" in body
    assert "<h4>Scripted checks</h4>" in body
    in_order = [
        "<h1>",
        "<h2>Testers</h2>",
        "<h2>Findings, most severe first</h2>",
        "<h3>Major:",
        "<h4>iPhone SE",
        "<dt>Steps</dt>",
        "<dt>Expected</dt>",
        "<dt>Actual</dt>",
        "<h4>Pixel 7",
        "<h2>Findings not grouped</h2>",
        "<h3>Minor:",
    ]
    assert [body.index(one) for one in in_order] == sorted(body.index(one) for one in in_order)
    assert "No findings yet." not in body
    assert '<p><a href="/runs">All runs</a></p>' in body
    assert "<script" not in body
    assert " style=" not in body


def test_tester_text_is_escaped(client: Client, signed_in: FakeOrchestrator) -> None:
    script = "<script>alert(1)</script>"
    image = "<img src=x onerror=alert(1)>"
    quoted = '"><b>bold</b>'
    finding = replace(
        WALKER, tester=f"Phone {quoted}", title=script, steps=[script], expected=image, actual=image
    )
    group = replace(SNUG_PAGE.groups[0], title=script, pages=[image], findings=[finding])
    signed_in.pages[SNUG.id] = replace(
        SNUG_PAGE,
        testers=[PersonaLine("walker", f"Phone {quoted}", "running", 2, 1)],
        groups=[group],
        ungrouped=[replace(finding, title=image)],
    )
    body = client.get(run_address()).content.decode()
    assert escape(script) in body
    assert escape(image) in body
    assert f'alt="Screenshot from Phone {escape(quoted)}"' in body
    assert "<script" not in body
    assert "<img src=x" not in body
    assert "<b>" not in body


def test_the_findings_carry_the_observations_label(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = SNUG_PAGE
    body = client.get(run_address()).content.decode()
    label = f'<h2>Findings, most severe first</h2>\n<p class="source">{escape(OBSERVATIONS)}</p>'
    assert label in body
    assert body.count(escape(OBSERVATIONS)) == 1


def test_findings_none_of_which_is_grouped_carry_the_label_too(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = replace(SNUG_PAGE, groups=[])
    body = client.get(run_address()).content.decode()
    label = f'<h2>Findings not grouped</h2>\n<p class="source">{escape(OBSERVATIONS)}</p>'
    assert label in body
    assert "Findings, most severe first" not in body


def test_the_stop_button_shows_only_when_the_person_may_stop(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = SNUG_PAGE
    body = client.get(run_address()).content.decode()
    form = re.search(r'<form method="post" action="/runs/[^"]+/stop">.*?</form>', body, re.DOTALL)
    assert form is not None
    assert f'action="/runs/{SNUG.id}/stop"' in form[0]
    assert 'name="csrfmiddlewaretoken"' in form[0]
    assert '<button type="submit">Stop the run</button>' in form[0]
    signed_in.pages[SNUG.id] = a_page(may_stop=False)
    body = client.get(run_address()).content.decode()
    assert "/stop" not in body
    assert "Stop the run" not in body


def test_a_run_being_stopped_says_so_and_has_no_stop_button(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    # The orchestrator says the person may not stop a run already asked to stop.
    signed_in.pages[SNUG.id] = a_page(stopping=True, may_stop=False)
    body = client.get(run_address()).content.decode()
    assert "on 9 December 2026. Stopping. $12.50 so far.</p>" in body
    assert "Running, 1 of 3" not in body
    assert "/stop" not in body
    assert "Stop the run" not in body


def test_stopping_posts_to_the_orchestrator_and_comes_back(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = SNUG_PAGE
    checking, token = csrf_client(client, run_address())
    assert checking.post(f"{run_address()}/stop").status_code == 403
    assert not calls(signed_in, "stop")
    response = checking.post(f"{run_address()}/stop", {"csrfmiddlewaretoken": token})
    assert (response.status_code, response["Location"]) == (302, run_address())
    assert response["Cache-Control"] == "no-store"
    assert calls(signed_in, "stop") == [{"by": OCTOCAT, "run_id": SNUG.id}]


def test_a_stop_refused_as_not_yours_shows_why(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.pages[SNUG.id] = a_page(may_stop=False)
    signed_in.refusals["stop"] = NOT_YOURS
    response = client.post(f"{run_address()}/stop")
    body = unescape(response.content.decode())
    assert response.status_code == 403
    assert response["Cache-Control"] == "no-store"
    assert f'<p class="error" role="alert">{NOT_YOURS}</p>' in body
    assert "<h1>Negroni-Venture-Studios/snug at 3f2a9c1 (main)</h1>" in body
    assert calls(signed_in, "run_page") == [{"by": OCTOCAT, "run_id": SNUG.id}]


def test_the_stop_takes_only_post(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.pages[SNUG.id] = SNUG_PAGE
    assert client.get(f"{run_address()}/stop").status_code == 405
    assert client.post(run_address()).status_code == 405
    assert client.post(shot_address()).status_code == 405
    assert not calls(signed_in, "stop")


def test_no_such_run_is_a_404(client: Client, signed_in: FakeOrchestrator) -> None:
    gone = NO_SUCH_RUN.format(run_id=UNKNOWN_RUN)
    signed_in.refusals["stop"] = gone
    signed_in.refusals["screenshot"] = gone
    for response in (
        client.get(run_address(UNKNOWN_RUN)),
        client.post(f"{run_address(UNKNOWN_RUN)}/stop"),
        client.get(shot_address(run_id=UNKNOWN_RUN)),
    ):
        assert response.status_code == 404
        assert response["Cache-Control"] == "no-store"
        body = response.content.decode()
        assert "<h1>Not found</h1>" in body
        assert f"<p>{gone}</p>" in body
        assert '<nav class="tabs" aria-label="Footfall">' in body
        assert '<a href="/runs">Go to Runs</a>' in body
    asked = {"by": OCTOCAT, "run_id": UNKNOWN_RUN}
    assert calls(signed_in, "run_page") == [asked]
    assert calls(signed_in, "stop") == [asked]
    assert calls(signed_in, "screenshot") == [{**asked, "path": SHOT}]


def test_a_screenshot_no_finding_lists_is_a_404(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    response = client.get(shot_address())
    assert response.status_code == 404
    assert response["Cache-Control"] == "no-store"
    assert f"<p>{NO_SUCH_SCREENSHOT.format(run_id=SNUG.id)}</p>" in response.content.decode()
    assert calls(signed_in, "screenshot") == [{"by": OCTOCAT, "run_id": SNUG.id, "path": SHOT}]


@pytest.mark.parametrize(
    ("method", "address"),
    [
        ("get", "/runs/..%2f.."),
        ("get", "/runs/R_UPPER"),
        ("get", "/runs/r_" + "a" * 25),
        ("get", "/runs/r_" + "a" * 27),
        ("get", "/runs/r_" + "a" * 25 + "1"),
        ("post", "/runs/R_UPPER/stop"),
        ("get", f"/runs/R_UPPER/screenshots/{SHOT}"),
    ],
)
def test_a_bad_run_id_is_a_404_without_asking_the_orchestrator(
    client: Client, signed_in: FakeOrchestrator, method: str, address: str
) -> None:
    before = len(signed_in.calls)
    assert getattr(client, method)(address).status_code == 404
    assert len(signed_in.calls) == before


@pytest.mark.parametrize("address", ["/runs/R_UPPER", "/runs/R_UPPER/stop", "/nowhere"])
def test_an_address_with_no_page_has_footfall_s_own_404(client: Client, address: str) -> None:
    assert settings.DEBUG is False  # Django shows its own page in debug mode instead
    response = client.get(address)
    assert response.status_code == 404
    body = response.content.decode()
    assert "<title>Not found</title>" in body
    assert '<link rel="stylesheet" href="/static/footfall.css">' in body
    assert "<h1>Not found</h1>" in body
    assert "<p>There is no page at this address.</p>" in body
    assert '<p><a href="/runs">All runs</a></p>' in body
    assert "requested resource" not in body


@pytest.mark.parametrize(
    "path",
    [
        "walker/screenshots/03.png",
        "walker/../../x.jpg",
        "walker/./03.jpg",
        "walker//03.jpg",
        "walker/screenshots/03%204.jpg",
        "walker%5Cscreenshots%5C03.jpg",
        "a" * 252 + ".jpg",  # 256 characters
    ],
)
def test_a_screenshot_path_the_orchestrator_would_refuse_is_a_404_without_asking(
    client: Client, signed_in: FakeOrchestrator, path: str
) -> None:
    before = len(signed_in.calls)
    response = client.get(shot_address(path))
    assert response.status_code == 404
    assert f"<p>{NO_SUCH_SCREENSHOT.format(run_id=SNUG.id)}</p>" in response.content.decode()
    assert len(signed_in.calls) == before


def test_a_screenshot_is_served_as_a_jpeg_and_not_cached(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.screenshots[(SNUG.id, SHOT)] = SHOP_03
    response = client.get(shot_address())
    assert response.status_code == 200
    assert response.content == SHOP_03
    assert response["Content-Type"] == "image/jpeg"
    assert response["Cache-Control"] == "private, no-store"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert calls(signed_in, "screenshot") == [{"by": OCTOCAT, "run_id": SNUG.id, "path": SHOT}]


def test_a_path_at_the_edge_of_the_rule_is_asked_for(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    edge = "a" * 251 + ".jpg"  # 255 characters
    signed_in.screenshots[(SNUG.id, edge)] = SHOP_03
    assert client.get(shot_address(edge)).content == SHOP_03


@pytest.mark.parametrize(
    "address",
    [run_address(), f"{run_address()}/stop", shot_address()],
    ids=["page", "stop", "shot"],
)
def test_a_run_s_addresses_need_sign_in(
    client: Client, orchestrator: FakeOrchestrator, address: str
) -> None:
    orchestrator.app = INSTALLED
    orchestrator.pages[SNUG.id] = SNUG_PAGE
    orchestrator.screenshots[(SNUG.id, SHOT)] = SHOP_03
    method = client.post if address.endswith("/stop") else client.get
    response = method(address)
    assert (response.status_code, response["Location"]) == (302, "/signin")
    assert not [one for one in orchestrator.calls if one[0] in ("run_page", "stop", "screenshot")]


REFUSING = [
    ("get", run_address(), "run_page"),
    ("post", f"{run_address()}/stop", "stop"),
    ("get", shot_address(), "screenshot"),
]


@pytest.mark.parametrize(("method", "address", "operation"), REFUSING)
def test_someone_no_longer_let_in_is_asked_to_sign_in_again_on_a_run(
    client: Client, signed_in: FakeOrchestrator, method: str, address: str, operation: str
) -> None:
    signed_in.refusals[operation] = NO_ACCESS
    response = getattr(client, method)(address)
    body = response.content.decode()
    assert response.status_code == 403
    assert response["Cache-Control"] == "no-store"
    assert NO_ACCESS in body
    assert 'href="/signin/github"' in body


@pytest.mark.parametrize(("method", "address", "operation"), REFUSING)
def test_a_run_refused_for_another_reason_is_unavailable(
    client: Client, signed_in: FakeOrchestrator, method: str, address: str, operation: str
) -> None:
    signed_in.refusals[operation] = "by must be a whole number from 1 to 9223372036854775807"
    response = getattr(client, method)(address)
    body = response.content.decode()
    assert response.status_code == 503
    assert response["Cache-Control"] == "no-store"
    assert "Footfall is starting or stopping." in body
    assert "whole number" not in body


@pytest.mark.parametrize(
    ("run", "sentence"),
    [
        ({"state": "queued", "place": 4, "cost_usd": 0.0}, "Waiting in the queue, number 4."),
        ({"state": "queued", "place": None, "cost_usd": 0.0}, "Waiting in the queue."),
        ({"state": "preparing", "cost_usd": 0.0}, "Preparing. $0.00 so far."),
        ({"state": "checking", "cost_usd": 0.25}, "Running the scripted checks. $0.25 so far."),
        ({"state": "running"}, "Running, 1 of 3 testers done. $12.50 so far."),
        ({"state": "merging", "cost_usd": 7.0}, "Merging the findings. $7.00 so far."),
        ({"state": "finished", "cost_usd": 3.456}, "Finished. $3.46 spent."),
        (
            {"state": "failed", "reason": "the orchestrator restarted"},
            "Failed: the orchestrator restarted. $12.50 spent.",
        ),
        (
            {"state": "failed", "reason": "The server has too little disk space free."},
            "Failed: The server has too little disk space free. $12.50 spent.",
        ),
        (
            {"state": "failed", "reason": "The app stopped answering..."},
            "Failed: The app stopped answering... $12.50 spent.",
        ),
        (
            {"state": "failed", "reason": "Did the seed step finish?"},
            "Failed: Did the seed step finish? $12.50 spent.",
        ),
        (
            {"state": "failed", "reason": "The app crashed!"},
            "Failed: The app crashed! $12.50 spent.",
        ),
        ({"state": "failed", "reason": ""}, "Failed. $12.50 spent."),
        ({"state": "cancelled", "cost_usd": 1.0}, "Stopped. $1.00 spent."),
        ({"state": "running", "stopping": True, "may_stop": False}, "Stopping. $12.50 so far."),
        (
            {"state": "queued", "place": 2, "stopping": True, "may_stop": False, "cost_usd": 0.0},
            "Stopping.",
        ),
    ],
    ids=[
        "queued",
        "queued-no-place",
        "preparing",
        "checking",
        "running",
        "merging",
        "finished",
        "failed",
        "failed-with-a-full-stop",
        "failed-with-an-ellipsis",
        "failed-with-a-question",
        "failed-with-an-exclamation",
        "failed-without-a-reason",
        "cancelled",
        "stopping",
        "stopping-before-it-starts",
    ],
)
def test_each_state_has_its_sentence(
    client: Client, signed_in: FakeOrchestrator, run: dict[str, object], sentence: str
) -> None:
    signed_in.pages[SNUG.id] = a_page(**run)
    body = unescape(client.get(run_address()).content.decode())
    assert f"on 9 December 2026. {sentence}" in body
    if run["state"] == "queued":
        assert f"on 9 December 2026. {sentence} $0.00 so far.</p>" in body
    assert "ancelled" not in body


@pytest.mark.parametrize(
    ("run", "heading"),
    [
        ({}, "Negroni-Venture-Studios/snug at 3f2a9c1 (main)"),
        ({"ref": ""}, "Negroni-Venture-Studios/snug at 3f2a9c1"),
        ({"ref": "v2.1.0"}, "Negroni-Venture-Studios/snug at 3f2a9c1 (v2.1.0)"),
        (
            {"repository": "", "ref": "", "commit": "", "app_name": "Tiny Tasks"},
            "Tiny Tasks, from a local folder",
        ),
    ],
    ids=["branch", "bare-commit", "tag", "local"],
)
def test_the_heading_names_the_source(
    client: Client, signed_in: FakeOrchestrator, run: dict[str, object], heading: str
) -> None:
    signed_in.pages[SNUG.id] = a_page(**run)
    body = unescape(client.get(run_address()).content.decode())
    assert f"<h1>{heading}</h1>" in body
    assert f"<title>{heading}</title>" in body


QUEUED = replace(
    SNUG_PAGE,
    run=replace(SNUG, state="queued", place=2, started_at=None, cost_usd=0.0),
    testers=[PersonaLine("walker", "iPhone SE, French, 200% text, dark", "waiting", 0, 0)],
    done=0,
    groups=[],
    ungrouped=[],
)
QUICK = RunPage(run=TINY, testers=[], done=0, groups=[], ungrouped=[SCRIPTED], note=OBSERVATIONS)
UNGROUPED = replace(
    SNUG_PAGE,
    run=replace(SNUG, state="finished", merge_status="skipped", may_stop=False),
    groups=[],
    ungrouped=[WALKER, READER, SCRIPTED],
)


@pytest.mark.parametrize(
    ("shown", "seen", "unseen"),
    [
        (
            QUEUED,
            [
                "Waiting in the queue, number 2. $0.00 so far.",
                "<li>iPhone SE, French, 200% text, dark: waiting</li>",
                "<p>No findings yet.</p>",
                "Stop the run",
            ],
            ["<h2>Findings not grouped</h2>", "<h3>", "<details>"],
        ),
        (
            QUICK,
            [
                "<h1>Tiny Tasks, from a local folder</h1>",
                "<p>Started from the command line at 08:05 UTC on 8 December 2026. "
                "Finished. $0.00 spent.</p>",
                "<h2>Findings not grouped</h2>",
                "<h3>Minor: Text too small on /about</h3>",
            ],
            ["<h2>Testers</h2>", "No findings yet.", "Stop the run", "<img"],
        ),
        (
            UNGROUPED,
            [
                "<h2>Findings not grouped</h2>",
                "<h3>Major: Pay is hidden under the keyboard</h3>",
                "<p><code>/checkout</code>. Seen by 1 tester.</p>",
                "<h3>Major: Cannot reach Pay with the keyboard up</h3>",
                "<p><code>/cart</code>. Seen by 1 tester.</p>",
                "<h3>Minor: Text too small on /about</h3>",
                f'src="{shot_address("reader/screenshots/08.jpg", SNUG.id)}"',
            ],
            ["Findings, most severe first", "No findings yet.", "Stop the run"],
        ),
    ],
    ids=["queued", "quick", "ungrouped"],
)
def test_a_queued_run_a_quick_run_and_an_ungrouped_run_render(
    client: Client, signed_in: FakeOrchestrator, shown: RunPage, seen: list[str], unseen: list[str]
) -> None:
    signed_in.pages[shown.run.id] = shown
    response = client.get(run_address(shown.run.id))
    body = unescape(response.content.decode())
    assert response.status_code == 200
    for text in seen:
        assert text in body
    for text in unseen:
        assert text not in body
    problems = len(shown.groups) + len(shown.ungrouped)
    assert body.count("<summary>What each tester saw</summary>") == problems


def test_a_run_from_github_whose_starter_footfall_no_longer_knows_says_so(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.runs = [replace(FROM_GITHUB, started_by_login="")]
    signed_in.pages[SNUG.id] = a_page(started_by_login="")
    row = row_of(client.get("/runs").content.decode(), FROM_GITHUB.id)
    assert '<td class="muted" data-label="By">Someone Footfall no longer knows</td>' in row
    assert "Command line" not in row
    body = client.get(run_address()).content.decode()
    said = "<p>Started by someone Footfall no longer knows at 15:02 UTC on 9 December 2026. "
    assert said in body
    assert "command line" not in body


def test_a_finding_without_a_page_or_steps_says_neither(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    bare = replace(SCRIPTED, page="", steps=[])
    signed_in.pages[SNUG.id] = replace(SNUG_PAGE, groups=[], ungrouped=[bare])
    body = client.get(run_address()).content.decode()
    assert "<p>Seen by 1 tester.</p>" in body
    assert "<code>" not in body
    assert "<dt>Steps</dt>" not in body
    assert "<dt>Expected</dt>" in body


# ---------------------------------------------------------------- A run's hosts

HOSTS = HostsView(
    reached=["tile.openstreetmap.org", "api.stripe.com"],
    refused=["evil.example", "[password].example.org"],
    more_refused=0,
)
LATER = "The hosts appear here when the run ends."
NO_RECORD = "Footfall has no record of the hosts this run reached."
NONE_RECORDED = "The egress proxy recorded no host for this run's containers."
MISLEAD = (
    "The code under test chose every name on this list. A refused name may be written to mislead."
)
HOST_HEADINGS = (
    '<thead><tr><th scope="col">Host</th><th scope="col">What the proxy did</th></tr></thead>'
)


def ended(hosts: HostsView | None, state: str = "finished") -> RunPage:
    """Snug's page once the run has ended, with the hosts the test gives."""
    return replace(SNUG_PAGE, run=replace(SNUG, state=state, may_stop=False), hosts=hosts)


def hosts_of(client: Client) -> str:
    """The Hosts section of Snug's page, unescaped: from its heading to the link to all runs."""
    body = unescape(client.get(run_address()).content.decode())
    found = re.search(r"<h2>Hosts</h2>\n(.*)<p><a href=\"/runs\">All runs</a></p>", body, re.DOTALL)
    assert found is not None, "the page should have a Hosts section before the link"
    return found[1]


@pytest.mark.parametrize(
    "run",
    [
        {"state": "queued", "place": 1},
        {"state": "preparing"},
        {"state": "checking"},
        {"state": "running"},
        {"state": "merging"},
        {"state": "running", "stopping": True, "may_stop": False},
    ],
    ids=["queued", "preparing", "checking", "running", "merging", "stopping"],
)
def test_a_run_not_ended_says_its_hosts_come_when_it_ends(
    client: Client, signed_in: FakeOrchestrator, run: dict[str, object]
) -> None:
    # Whatever the page holds of hosts, as a run only has them once it has ended.
    signed_in.pages[SNUG.id] = replace(a_page(**run), hosts=HOSTS)
    assert hosts_of(client) == f"<p>{LATER}</p>\n"


@pytest.mark.parametrize("state", ["finished", "failed", "cancelled"])
def test_an_ended_run_with_no_record_of_its_hosts_says_so(
    client: Client, signed_in: FakeOrchestrator, state: str
) -> None:
    signed_in.pages[SNUG.id] = ended(None, state)
    assert hosts_of(client) == f"<p>{NO_RECORD}</p>\n"


def test_an_ended_run_whose_record_is_empty_says_only_what_the_proxy_recorded(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = ended(HostsView(reached=[], refused=[], more_refused=0), "failed")
    assert hosts_of(client) == f"<p>{NONE_RECORDED}</p>\n"


def test_the_hosts_reached_come_first_then_those_refused_with_the_note(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = ended(HOSTS)
    section = hosts_of(client)
    assert section == (
        "<table>\n"
        f"{HOST_HEADINGS}\n"
        "<tbody>\n"
        "<tr><td><code>tile.openstreetmap.org</code></td><td>Reached</td></tr>\n"
        "<tr><td><code>api.stripe.com</code></td><td>Reached</td></tr>\n"
        "<tr><td><code>evil.example</code></td><td>Refused</td></tr>\n"
        "<tr><td><code>[password].example.org</code></td><td>Refused</td></tr>\n"
        "</tbody>\n"
        "</table>\n"
        f'<p class="source">{MISLEAD}</p>\n'
    )
    assert "<a" not in section
    body = unescape(client.get(run_address()).content.decode())
    in_order = ["<h2>Findings, most severe first</h2>", "<h2>Findings not grouped</h2>"]
    assert all(body.index(one) < body.index("<h2>Hosts</h2>") for one in in_order)


def test_hosts_reached_with_none_refused_have_no_note(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = ended(replace(HOSTS, refused=[]), "cancelled")
    section = hosts_of(client)
    assert "<tr><td><code>api.stripe.com</code></td><td>Reached</td></tr>" in section
    assert "Refused" not in section
    assert MISLEAD not in section


def test_one_more_refused_request_is_counted(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.pages[SNUG.id] = ended(replace(HOSTS, more_refused=1))
    section = hosts_of(client)
    assert (
        "</table>\n<p>The proxy also refused 1 request for another host.</p>\n"
        f'<p class="source">{MISLEAD}</p>\n'
    ) == section[section.index("</table>") :]


def test_more_refused_requests_are_counted(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.pages[SNUG.id] = ended(replace(HOSTS, more_refused=4096))
    section = hosts_of(client)
    assert "<p>The proxy also refused 4096 requests for other hosts.</p>" in section
    assert "1 request" not in section


def test_a_count_of_refused_requests_with_no_name_listed_has_no_table(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = ended(HostsView(reached=[], refused=[], more_refused=3))
    section = hosts_of(client)
    assert section == "<p>The proxy also refused 3 requests for other hosts.</p>\n"
    assert "<table" not in section


def test_a_refused_name_is_escaped(client: Client, signed_in: FakeOrchestrator) -> None:
    script = "<script>alert(1)</script>.example"
    signed_in.pages[SNUG.id] = ended(replace(HOSTS, refused=[script]))
    body = client.get(run_address()).content.decode()
    assert f"<tr><td><code>{escape(script)}</code></td><td>Refused</td></tr>" in body
    assert "<script" not in body


def test_a_run_s_page_takes_only_get(client: Client, signed_in: FakeOrchestrator) -> None:
    assert client.delete(run_address()).status_code == 405
    assert client.delete(shot_address()).status_code == 405


def test_the_run_routes_are_named_so_that_an_address_is_built_from_the_run_s_id() -> None:
    run_id = SNUG.id
    assert reverse("runs") == "/runs"
    assert reverse("run", kwargs={"run_id": run_id}) == f"/runs/{run_id}"
    assert reverse("stop", kwargs={"run_id": run_id}) == f"/runs/{run_id}/stop"
    assert (
        reverse("screenshot", kwargs={"run_id": run_id, "path": "walker/03.jpg"})
        == f"/runs/{run_id}/screenshots/walker/03.jpg"
    )
