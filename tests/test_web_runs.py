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

from footfall.orchestrator.approval import (
    DECLINED,
    NOT_AWAITING,
    NOT_YOURS_TO_APPROVE,
    UNAPPROVED,
)
from footfall.orchestrator.client import (
    Awaiting,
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
from footfall.orchestrator.run import CANCELLED
from footfall.orchestrator.run_page import NO_SUCH_SCREENSHOT
from footfall.orchestrator.visible import NO_ACCESS, NO_SUCH_RUN, NOT_YOURS
from footfall.tester.report import OBSERVATIONS
from footfall.web.runs import (
    START_TOKENS,
    _Figure,
    _figures,
    _meta,
    _problem,
    _reason,
    _row,
    _tile,
)
from footfall.web.sessions import SessionStore, end_sessions_of
from tests.test_web import (
    DOMAIN,
    INSTALLED,
    OCTOCAT,
    READABLE,
    STYLESHEET,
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
    assert '<td class="r" data-label="Findings">0</td>' in local
    assert '<td class="muted" data-label="By">Command line</td>' in local
    assert '<td class="when">8 Dec 2026, 08:05</td>' in local
    assert body.index(FROM_GITHUB.id) < body.index(FROM_A_FOLDER.id)
    assert "No runs yet." not in body
    assert "<script" not in body
    assert " style=" not in body


def test_the_runs_list_says_which_token_started_a_run(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.runs = [replace(FROM_GITHUB, token_name="ci-checks"), FROM_A_FOLDER]
    body = unescape(client.get("/runs").content.decode())
    assert (
        '<td class="muted" data-label="By">hubot<span class="sub">with '
        '<span class="mono">ci-checks</span></span></td>'
    ) in row_of(body, FROM_GITHUB.id)


def test_the_list_says_which_client_started_a_run(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.runs = [replace(FROM_GITHUB, client_name="Claude")]
    body = unescape(client.get("/runs").content.decode())
    assert (
        '<td class="muted" data-label="By">hubot<span class="sub">through Claude</span></td>'
    ) in row_of(body, FROM_GITHUB.id)


def test_a_runs_page_says_which_client_started_it(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = replace(SNUG_PAGE, run=replace(SNUG_PAGE.run, client_name="Claude"))
    body = client.get(run_address()).content.decode()
    assert "<span>Started by hubot through Claude at 15:02 UTC on 9 December 2026.</span>" in body
    assert "with the token" not in body


def test_a_clients_name_is_escaped_in_both_pages(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.runs = [replace(FROM_GITHUB, client_name="<i>")]
    signed_in.pages[SNUG.id] = replace(SNUG_PAGE, run=replace(SNUG_PAGE.run, client_name="<i>"))
    for body in (
        client.get("/runs").content.decode(),
        client.get(run_address()).content.decode(),
    ):
        assert "through &lt;i&gt;" in body
        assert "<i>" not in body


def test_the_notice_names_the_clients_allowance(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = awaiting_page(token_name="", client_name="Claude")
    body = unescape(client.get(run_address()).content.decode())
    assert "<p>The run's estimate of $7.00 is above the client's allowance of $3.25." in body
    assert "token's allowance" not in body


def test_a_tokens_name_is_escaped_in_both_pages(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.runs = [replace(FROM_GITHUB, token_name="<i>")]
    signed_in.pages[SNUG.id] = replace(SNUG_PAGE, run=replace(SNUG_PAGE.run, token_name="<i>"))
    for body in (
        client.get("/runs").content.decode(),
        client.get(run_address()).content.decode(),
    ):
        assert '<span class="mono">&lt;i&gt;</span>' in body
        assert "<i>" not in body


def test_a_run_no_token_started_reads_as_before(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.runs = [FROM_GITHUB]
    signed_in.pages[SNUG.id] = SNUG_PAGE
    body = client.get("/runs").content.decode()
    assert '<td class="muted" data-label="By">hubot</td>' in body
    assert "with the token" not in client.get(run_address()).content.decode()


def test_a_runs_page_says_which_token_started_it(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = replace(
        SNUG_PAGE, run=replace(SNUG_PAGE.run, token_name="ci-checks")
    )
    body = client.get(run_address()).content.decode()
    assert (
        '<p class="page-meta"><span>Started by hubot with the token '
        '<span class="mono">ci-checks</span> at 15:02 UTC on 9 December 2026.</span>'
    ) in body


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
        ("finished", 0, "0"),
        ("failed", 0, "0"),
        ("cancelled", 0, "0"),
        ("running", 9, "9 so far"),
        ("queued", 0, "0 so far"),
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
            "personas": [],
            "model": None,
            "request_key": None,
            "token": None,
            "client": None,
            "allowance": None,
            "within": None,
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


def test_the_runs_page_says_how_long_footfall_keeps_runs(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.kept = 23
    body = client.get("/runs").content.decode()
    assert "Footfall keeps each run for 23 days." in body


def test_the_runs_page_says_a_day_for_one(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.kept = 1
    body = client.get("/runs").content.decode()
    assert "Footfall keeps each run for 1 day." in body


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
    merge_status="not run",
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


def test_a_run_s_page_shows_its_figures_testers_and_findings(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = SNUG_PAGE
    response = client.get(run_address())
    body = unescape(response.content.decode())
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    assert calls(signed_in, "run_page") == [{"by": OCTOCAT, "run_id": SNUG.id, "within": None}]
    assert "<title>Negroni-Venture-Studios/snug at 3f2a9c1 (main)</title>" in body
    assert (
        '<h1 class="page-title">Negroni-Venture-Studios/snug '
        '<span class="at">at 3f2a9c1 (main)</span></h1>'
    ) in body
    assert (
        '<p class="page-meta"><span>Started by hubot at 15:02 UTC on 9 December 2026.</span>'
        f'<span class="mono">{SNUG.id}</span></p>'
    ) in body
    for value, caption in (
        ("Running", "State"),
        ("1<small>of 3</small>", "Testers done"),
        ("3", "Findings so far"),
        ("$12.50", "Spent so far"),
    ):
        assert f'<div class="value">{value}</div><div class="caption">{caption}</div>' in body
    assert '<h2 id="testers">Testers</h2>' in body
    assert (
        '<li class="tester"><div class="tester-head"><span class="mono">walker</span>'
        '<span class="label label-ok">Finished</span></div>'
        '<p class="device">iPhone SE, French, 200% text, dark</p>'
        '<progress max="25" value="9" aria-label="9 of 25 steps"></progress>'
        '<p class="progress"><span>9 of 25 steps</span><span>3 findings</span></p></li>'
    ) in body
    assert (
        '<li class="tester live"><div class="tester-head"><span class="mono">reader</span>'
        '<span class="label label-live">Running</span></div>'
        '<p class="device">Pixel 7, Arabic, light</p>'
        '<progress max="25" value="14" aria-label="14 of 25 steps"></progress>'
        '<p class="progress"><span>14 of 25 steps</span><span>No findings</span></p></li>'
    ) in body
    assert "<span>5 of 25 steps</span><span>1 finding</span>" in body
    assert '<h2 id="findings">Findings so far, most severe first</h2>' in body
    assert (
        '<h3><span class="label label-warn">Major</span> Pay button hidden under the keyboard</h3>'
    ) in body
    assert (
        '<p class="where"><span><code>/checkout</code>, <code>/cart</code></span>'
        "<span>Seen by 2 testers.</span></p>"
    ) in body
    assert '<p class="summary lines">The keyboard covers the Pay button.</p>' in body
    for path, tester in (
        (SHOT, WALKER.tester),
        ("reader/screenshots/07.jpg", READER.tester),
        ("reader/screenshots/08.jpg", READER.tester),
    ):
        address = shot_address(path)
        assert (
            f'<a href="{address}"><img src="{address}" alt="Screenshot from {tester}" '
            'loading="lazy" width="160" height="200"></a>'
        ) in body
    assert body.count("<summary>What each tester saw</summary>") == 2
    assert '<div class="seen">\n<h4>iPhone SE, French, 200% text, dark</h4>' in body
    assert "<li>Opened /checkout</li>\n<li>Tapped the card number</li>" in body
    assert '<dt>Expected</dt>\n<dd class="lines">The Pay button stays in view.</dd>' in body
    assert '<dt>Actual</dt>\n<dd class="lines">The keyboard covers the Pay button.</dd>' in body
    assert "<h4>Pixel 7, Arabic, light</h4>" in body
    assert '<h2 id="ungrouped">Findings not grouped</h2>' in body
    assert '<h3><span class="label">Minor</span> Text too small on /about</h3>' in body
    assert (
        '<p class="where"><span><code>/about</code></span><span>Seen by 1 tester.</span></p>'
    ) in body
    assert "<h4>Scripted checks</h4>" in body
    in_order = [
        "<h1 ",
        '<div class="stats">',
        '<h2 id="testers">',
        '<h2 id="findings">',
        "Major</span>",
        '<p class="summary lines">',
        "<h4>iPhone SE",
        "<dt>Steps</dt>",
        "<dt>Expected</dt>",
        "<dt>Actual</dt>",
        "<h4>Pixel 7",
        '<div class="shots">',
        '<h2 id="ungrouped">',
        "Minor</span>",
        '<h2 id="hosts">',
    ]
    assert [body.index(one) for one in in_order] == sorted(body.index(one) for one in in_order)
    assert "No findings yet." not in body
    assert "<script" not in body
    assert " style=" not in body


def test_the_page_has_the_figures_the_tiles_and_stop(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = SNUG_PAGE
    body = client.get(run_address()).content.decode()
    title_row, after = body.split('<div class="title-row">', 1)[1].split('<div class="stats">', 1)
    assert '<button class="btn btn-danger" type="submit">Stop the run</button>' in title_row
    figures, after = after.split('<ul class="testers">', 1)
    assert figures.count('<div class="stat">') == 4
    assert '<progress max="25" value="14" aria-label="14 of 25 steps"></progress>' in after


LISTED = replace(
    SCRIPTED,
    title="Controls are too small",
    expected="Every control is at least 24 by 24 pixels.\nSmaller ones are hard to press.",
    actual="2 small controls:\n- link, 40 by 20\n- link 'Back to your tasks', 169 by 16",
)


def test_a_finding_s_lines_stay_on_their_own_lines(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    """A scripted check lists what it found one to a line, and a browser would join them."""
    signed_in.pages[SNUG.id] = replace(SNUG_PAGE, groups=[], ungrouped=[LISTED])
    body = unescape(client.get(run_address()).content.decode())
    assert f'<p class="summary lines">{LISTED.actual}</p>' in body
    assert f'<dd class="lines">{LISTED.expected}</dd>' in body
    assert f'<dd class="lines">{LISTED.actual}</dd>' in body
    assert ".lines { white-space: pre-line; }" in STYLESHEET.read_text()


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
    label = (
        '<h2 id="findings">Findings so far, most severe first</h2></div>\n'
        f'<p class="observations">{escape(OBSERVATIONS)}</p>'
    )
    assert label in body
    assert body.count(escape(OBSERVATIONS)) == 1


def test_findings_none_of_which_is_grouped_carry_the_label_too(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = replace(SNUG_PAGE, run=MERGE_FAILED, groups=[])
    body = client.get(run_address()).content.decode()
    label = (
        '<h2 id="ungrouped">Findings not grouped</h2></div>\n'
        f'<p class="observations">{escape(OBSERVATIONS)}</p>'
    )
    assert label in body
    assert "most severe first" not in body


MERGE_FAILED = replace(SNUG, state="finished", merge_status="failed", may_stop=False)


@pytest.mark.parametrize(
    ("merge", "heading"),
    [
        ("not run", '<h2 id="findings">Findings, most severe first</h2>'),
        ("skipped", '<h2 id="ungrouped">Findings not grouped</h2>'),
        ("failed", '<h2 id="ungrouped">Findings not grouped</h2>'),
    ],
)
def test_findings_are_not_grouped_only_when_the_merge_left_them_so(
    client: Client, signed_in: FakeOrchestrator, merge: str, heading: str
) -> None:
    """A quick run never calls the merge, and a run stopped before it never got there."""
    over = replace(SNUG, state="finished", merge_status=merge, may_stop=False)
    signed_in.pages[SNUG.id] = replace(SNUG_PAGE, run=over, groups=[])
    body = client.get(run_address()).content.decode()
    assert heading in body
    assert body.count("<h2 id=") == 3  # the testers, the findings, and the hosts


def test_findings_before_the_merge_are_findings_so_far(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = replace(SNUG_PAGE, groups=[], ungrouped=[SCRIPTED])
    body = client.get(run_address()).content.decode()
    assert '<h2 id="findings">Findings so far, most severe first</h2>' in body
    assert 'id="ungrouped"' not in body
    assert '<h3><span class="label">Minor</span> Text too small on /about</h3>' in body


@pytest.mark.parametrize(
    "run", [replace(TINY, id=SNUG.id), MERGE_FAILED], ids=["quick", "merge-failed"]
)
def test_findings_no_group_holds_come_most_severe_first(
    client: Client, signed_in: FakeOrchestrator, run: RunSummary
) -> None:
    signed_in.pages[SNUG.id] = replace(SNUG_PAGE, run=run, groups=[], ungrouped=[SCRIPTED, READER])
    body = client.get(run_address()).content.decode()
    assert body.index(READER.title) < body.index(SCRIPTED.title)


def test_the_stop_button_shows_only_when_the_person_may_stop(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = SNUG_PAGE
    body = client.get(run_address()).content.decode()
    form = re.search(r'<form method="post" action="/runs/[^"]+/stop">.*?</form>', body, re.DOTALL)
    assert form is not None
    assert f'action="/runs/{SNUG.id}/stop"' in form[0]
    assert 'name="csrfmiddlewaretoken"' in form[0]
    assert '<button class="btn btn-danger" type="submit">Stop the run</button>' in form[0]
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
    assert '<div class="value">Stopping</div><div class="caption">State</div>' in body
    assert '<div class="value">Running</div>' not in body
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
    assert calls(signed_in, "stop") == [{"by": OCTOCAT, "run_id": SNUG.id, "within": None}]


def test_a_stop_refused_as_not_yours_shows_why(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.pages[SNUG.id] = a_page(may_stop=False)
    signed_in.refusals["stop"] = NOT_YOURS
    response = client.post(f"{run_address()}/stop")
    body = unescape(response.content.decode())
    assert response.status_code == 403
    assert response["Cache-Control"] == "no-store"
    assert f'<p class="error" role="alert">{NOT_YOURS}</p>' in body
    assert "<title>Negroni-Venture-Studios/snug at 3f2a9c1 (main)</title>" in body
    assert body.index("</h1>") < body.index(NOT_YOURS) < body.index('<div class="stats">')
    assert calls(signed_in, "run_page") == [{"by": OCTOCAT, "run_id": SNUG.id, "within": None}]


REFRESH_TAG = '<meta http-equiv="refresh" content="10">'


@pytest.mark.parametrize("state", ["queued", "preparing", "checking", "running", "merging"])
def test_a_run_s_page_refreshes_itself_until_the_run_ends(
    client: Client, signed_in: FakeOrchestrator, state: str
) -> None:
    signed_in.pages[SNUG.id] = a_page(state=state)
    body = client.get(run_address()).content.decode()
    assert body.count(REFRESH_TAG) == 1
    assert body.index(REFRESH_TAG) < body.index("</head>")
    said = (
        '<p class="refresh">This page refreshes every 10 seconds until the run ends. '
        f'<a href="/runs/{SNUG.id}?refresh=off">Stop refreshing</a></p>'
    )
    assert said in body
    # The way to turn it off comes before anything the refresh changes.
    assert body.index(said) < body.index('<div class="stats">')


def test_a_run_being_stopped_refreshes_until_it_has_stopped(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = a_page(stopping=True, may_stop=False)
    assert REFRESH_TAG in client.get(run_address()).content.decode()


@pytest.mark.parametrize("state", ["finished", "failed", "cancelled"])
def test_a_run_that_is_over_does_not_refresh(
    client: Client, signed_in: FakeOrchestrator, state: str
) -> None:
    signed_in.pages[SNUG.id] = a_page(state=state, may_stop=False)
    body = client.get(run_address()).content.decode()
    assert 'http-equiv="refresh"' not in body
    assert 'class="refresh"' not in body


def test_stop_refreshing_turns_the_refresh_off(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.pages[SNUG.id] = SNUG_PAGE
    body = client.get(f"{run_address()}?refresh=off").content.decode()
    assert 'http-equiv="refresh"' not in body
    assert "Stop refreshing" not in body
    assert f'<p class="refresh"><a href="/runs/{SNUG.id}">Refresh every 10 seconds</a></p>' in body


def test_a_page_shown_in_answer_to_a_stop_does_not_refresh(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    # A refresh of the answer to a form would load the form's address, which takes only POST.
    signed_in.pages[SNUG.id] = a_page(may_stop=False)
    signed_in.refusals["stop"] = NOT_YOURS
    body = client.post(f"{run_address()}/stop").content.decode()
    assert NOT_YOURS in unescape(body)
    assert 'http-equiv="refresh"' not in body
    assert f'<p class="refresh"><a href="/runs/{SNUG.id}">Refresh every 10 seconds</a></p>' in body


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
    asked = {"by": OCTOCAT, "run_id": UNKNOWN_RUN, "within": None}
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
    assert calls(signed_in, "screenshot") == [
        {"by": OCTOCAT, "run_id": SNUG.id, "path": SHOT, "within": None}
    ]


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
def test_a_bad_run_id_is_a_404_that_never_reaches_the_orchestrator(
    client: Client, signed_in: FakeOrchestrator, method: str, address: str
) -> None:
    """The not-found page asks only who the person is, for its header."""
    before = len(signed_in.calls)
    assert getattr(client, method)(address).status_code == 404
    asked = signed_in.calls[before:]
    assert [name for name, _ in asked] in ([], ["person"])
    assert all(address.split("/")[2] not in str(arguments) for _, arguments in asked)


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
    assert '<div class="card">' in body
    assert response["Cache-Control"] == "no-store"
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
    assert calls(signed_in, "screenshot") == [
        {"by": OCTOCAT, "run_id": SNUG.id, "path": SHOT, "within": None}
    ]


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
    ("run", "value", "caption"),
    [
        ({"state": "queued", "place": None}, "Waiting", "State"),
        ({"state": "preparing"}, "Preparing", "State"),
        ({"state": "checking"}, "Checking", "State"),
        ({"state": "running"}, "Running", "State"),
        ({"state": "merging"}, "Merging", "State"),
        ({"state": "finished"}, "Finished", "State"),
        ({"state": "failed", "reason": "The app crashed"}, "Failed", "State"),
        ({"state": "cancelled"}, "Stopped", "State"),
        ({"state": "running", "stopping": True, "may_stop": False}, "Stopping", "State"),
        (
            {"state": "queued", "place": 2, "stopping": True, "may_stop": False},
            "Stopping",
            "State",
        ),
    ],
    ids=[
        "queued-no-place",
        "preparing",
        "checking",
        "running",
        "merging",
        "finished",
        "failed",
        "cancelled",
        "stopping",
        "stopping-before-it-starts",
    ],
)
def test_each_state_has_its_figure(run: dict[str, object], value: str, caption: str) -> None:
    state = _figures(a_page(**run))[0]
    assert (state.value, state.small, state.caption) == (value, "", caption)


def test_a_queued_runs_state_gives_its_place() -> None:
    assert _figures(a_page(state="queued", place=3))[0] == _Figure(
        "Waiting", "", "Number 3 in the queue"
    )


def test_the_figures_of_a_running_run() -> None:
    four = replace(SNUG_PAGE, ungrouped=[SCRIPTED, replace(SCRIPTED, title="Low contrast")])
    assert _figures(four) == [
        _Figure("Running", "", "State"),
        _Figure("1", "of 3", "Testers done"),
        _Figure("4", "", "Findings so far"),
        _Figure("$12.50", "", "Spent so far"),
    ]


@pytest.mark.parametrize("state", ["finished", "failed", "cancelled"])
def test_the_figures_of_a_run_that_is_over(state: str) -> None:
    over = replace(SNUG_PAGE, run=replace(SNUG, state=state, cost_usd=3.456), done=2)
    assert [(one.value, one.small, one.caption) for one in _figures(over)[1:]] == [
        ("2", "of 3", "Testers done"),
        ("3", "", "Findings"),
        ("$3.46", "", "Spent"),
    ]


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        ("the orchestrator restarted", "Failed: the orchestrator restarted."),
        ("The run's disk is full.", "Failed: The run's disk is full."),
        ("The app stopped answering...", "Failed: The app stopped answering..."),
        ("Did the seed step finish?", "Failed: Did the seed step finish?"),
        ("The app crashed!", "Failed: The app crashed!"),
        ("", ""),
    ],
    ids=["no-full-stop", "full-stop", "ellipsis", "question", "exclamation", "no-reason"],
)
def test_a_failed_runs_reason_is_a_notice(reason: str, said: str) -> None:
    assert _reason(a_page(state="failed", reason=reason)) == said


@pytest.mark.parametrize("state", ["queued", "running", "finished", "cancelled"])
def test_only_a_failed_run_gives_a_reason(state: str) -> None:
    assert _reason(a_page(state=state, reason="The orchestrator restarted.")) == ""


def test_the_reason_shows_under_the_title(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.pages[SNUG.id] = a_page(state="failed", reason="The run's disk is full.")
    body = unescape(client.get(run_address()).content.decode())
    notice = '<p class="error">Failed: The run\'s disk is full.</p>'
    assert notice in body
    assert body.index("</h1>") < body.index(notice) < body.index('<div class="stats">')


@pytest.mark.parametrize(
    ("run", "said"),
    [
        ({}, "Started by hubot at 15:02 UTC on 9 December 2026."),
        (
            {"started_by_login": ""},
            "Started by someone Footfall no longer knows at 15:02 UTC on 9 December 2026.",
        ),
        (
            {"repository": "", "ref": "", "commit": "", "app_name": "Tiny Tasks"},
            "Started from the command line at 15:02 UTC on 9 December 2026.",
        ),
        (
            {"state": "finished", "finished_at": "2026-12-09T17:49:12+01:00"},
            "Started by hubot at 15:02 UTC on 9 December 2026. Finished at 16:49.",
        ),
        (
            {"state": "failed", "finished_at": "2026-12-09T16:20:00+00:00"},
            "Started by hubot at 15:02 UTC on 9 December 2026. Ended at 16:20.",
        ),
        (
            {"state": "cancelled", "finished_at": "2026-12-10T00:10:00+00:00"},
            "Started by hubot at 15:02 UTC on 9 December 2026. "
            "Ended at 00:10 UTC on 10 December 2026.",
        ),
    ],
    ids=["by", "no-longer-known", "local", "finished", "failed", "stopped-the-next-day"],
)
def test_the_meta_line_says_who_started_the_run_and_when(run: dict[str, object], said: str) -> None:
    assert _meta(a_page(**run)).text == said


def test_a_tile_says_its_steps_and_findings() -> None:
    tile = _tile(PersonaLine("reader", "Pixel 7, Arabic, light", "running", 14, 1), 25)
    assert (tile.persona, tile.description) == ("reader", "Pixel 7, Arabic, light")
    assert (tile.status, tile.kind, tile.live) == ("Running", "live", True)
    assert (tile.step, tile.actions, tile.steps, tile.findings) == (
        14,
        25,
        "14 of 25 steps",
        "1 finding",
    )


@pytest.mark.parametrize(
    ("status", "shown", "kind"),
    [
        ("waiting", "Waiting", ""),
        ("running", "Running", "live"),
        ("finished", "Finished", "ok"),
        ("incomplete", "Incomplete", ""),
        ("failed", "Failed", "danger"),
    ],
)
def test_a_tiles_label_has_its_colour(status: str, shown: str, kind: str) -> None:
    tile = _tile(PersonaLine("walker", "Laptop", status, 3, 2), 25)
    assert (tile.status, tile.kind, tile.live) == (shown, kind, status == "running")
    assert tile.findings == "2 findings"


def test_a_waiting_tile_has_not_started() -> None:
    tile = _tile(PersonaLine("walker", "Laptop", "waiting", 0, 0), 25)
    assert (tile.step, tile.steps, tile.findings) == (0, "Not started", "No findings")


def test_a_tile_never_passes_its_actions() -> None:
    tile = _tile(PersonaLine("walker", "Laptop", "finished", 31, 2), 30)
    assert (tile.step, tile.actions, tile.steps) == (30, 30, "30 of 30 steps")


def test_a_problem_carries_its_first_findings_actual() -> None:
    problem = _problem("major", "Pay hidden", ["/cart", "/checkout"], [READER, WALKER])
    assert problem.summary == READER.actual


@pytest.mark.parametrize(
    ("severity", "kind"),
    [("blocker", "danger"), ("major", "warn"), ("minor", ""), ("cosmetic", "")],
)
def test_a_severitys_label_has_its_colour(severity: str, kind: str) -> None:
    problem = _problem(severity, "Pay hidden", [], [WALKER])
    assert (problem.severity, problem.kind) == (severity.capitalize(), kind)


@pytest.mark.parametrize(
    ("run", "title", "heading"),
    [
        (
            {},
            "Negroni-Venture-Studios/snug at 3f2a9c1 (main)",
            'Negroni-Venture-Studios/snug <span class="at">at 3f2a9c1 (main)</span>',
        ),
        (
            {"ref": ""},
            "Negroni-Venture-Studios/snug at 3f2a9c1",
            'Negroni-Venture-Studios/snug <span class="at">at 3f2a9c1</span>',
        ),
        (
            {"ref": "v2.1.0"},
            "Negroni-Venture-Studios/snug at 3f2a9c1 (v2.1.0)",
            'Negroni-Venture-Studios/snug <span class="at">at 3f2a9c1 (v2.1.0)</span>',
        ),
        (
            {"repository": "", "ref": "", "commit": "", "app_name": "Tiny Tasks"},
            "Tiny Tasks, from a local folder",
            'Tiny Tasks <span class="at">from a local folder</span>',
        ),
    ],
    ids=["branch", "bare-commit", "tag", "local"],
)
def test_the_heading_names_the_source(
    client: Client, signed_in: FakeOrchestrator, run: dict[str, object], title: str, heading: str
) -> None:
    signed_in.pages[SNUG.id] = a_page(**run)
    body = unescape(client.get(run_address()).content.decode())
    assert f'<h1 class="page-title">{heading}</h1>' in body
    assert f"<title>{title}</title>" in body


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
                '<div class="value">Waiting</div><div class="caption">Number 2 in the queue</div>',
                '<div class="value">$0.00</div><div class="caption">Spent so far</div>',
                '<span class="mono">walker</span><span class="label">Waiting</span>',
                "<span>Not started</span><span>No findings</span>",
                "<p>No findings yet.</p>",
                "Stop the run",
            ],
            ['id="ungrouped"', "<h3>", "<details>"],
        ),
        (
            QUICK,
            [
                '<h1 class="page-title">Tiny Tasks '
                '<span class="at">from a local folder</span></h1>',
                "<span>Started from the command line at 08:05 UTC on 8 December 2026. "
                "Finished at 08:07.</span>",
                '<div class="value">Quick</div><div class="caption">Mode</div>',
                '<div class="value">$0.00</div><div class="caption">Spent</div>',
                '<h2 id="findings">Findings, most severe first</h2>',
                '<h3><span class="label">Minor</span> Text too small on /about</h3>',
            ],
            ['id="testers"', 'id="ungrouped"', "<p>No findings", "Stop the run", "<img"],
        ),
        (
            UNGROUPED,
            [
                '<h2 id="ungrouped">Findings not grouped</h2>',
                '<h3><span class="label label-warn">Major</span> '
                "Pay is hidden under the keyboard</h3>",
                '<p class="where"><span><code>/checkout</code></span>'
                "<span>Seen by 1 tester.</span></p>",
                '<h3><span class="label label-warn">Major</span> '
                "Cannot reach Pay with the keyboard up</h3>",
                '<p class="where"><span><code>/cart</code></span>'
                "<span>Seen by 1 tester.</span></p>",
                '<h3><span class="label">Minor</span> Text too small on /about</h3>',
                f'src="{shot_address("reader/screenshots/08.jpg", SNUG.id)}"',
            ],
            ["most severe first", "<p>No findings", "Stop the run"],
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
    said = "<span>Started by someone Footfall no longer knows at 15:02 UTC on 9 December 2026."
    assert said in body
    assert "command line" not in body


def test_a_finding_without_a_page_or_steps_says_neither(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    bare = replace(SCRIPTED, page="", steps=[])
    signed_in.pages[SNUG.id] = replace(SNUG_PAGE, groups=[], ungrouped=[bare])
    body = client.get(run_address()).content.decode()
    assert '<p class="where"><span>Seen by 1 tester.</span></p>' in body
    assert "<code>" not in body
    assert "<dt>Steps</dt>" not in body
    assert "<dt>Expected</dt>" in body


def test_a_run_quick_to_test_shows_its_mode_and_no_testers(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[QUICK.run.id] = QUICK
    body = client.get(run_address(QUICK.run.id)).content.decode()
    assert '<div class="value">Quick</div><div class="caption">Mode</div>' in body
    assert "Testers done" not in body
    assert 'id="testers"' not in body


def test_a_full_run_with_no_testers_yet_shows_its_mode() -> None:
    assert _figures(replace(QUEUED, testers=[]))[1] == _Figure("Full", "", "Mode")


def test_a_run_over_without_findings_says_it_has_none(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = replace(ended(None), groups=[], ungrouped=[])
    body = client.get(run_address()).content.decode()
    assert '<h2 id="findings">Findings, most severe first</h2>' in body
    assert "<p>No findings.</p>" in body
    assert "No findings yet." not in body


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
    """The Hosts section of Snug's page, unescaped: from its heading to the section's end."""
    body = unescape(client.get(run_address()).content.decode())
    found = re.search(r'<h2 id="hosts">Hosts</h2></div>\n(.*?)</section>', body, re.DOTALL)
    assert found is not None, "the page should have a Hosts section"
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
    assert hosts_of(client) == f'<p class="lede">{LATER}</p>\n'


@pytest.mark.parametrize("state", ["finished", "failed", "cancelled"])
def test_an_ended_run_with_no_record_of_its_hosts_says_so(
    client: Client, signed_in: FakeOrchestrator, state: str
) -> None:
    signed_in.pages[SNUG.id] = ended(None, state)
    assert hosts_of(client) == f'<p class="lede">{NO_RECORD}</p>\n'


def test_an_ended_run_whose_record_is_empty_says_only_what_the_proxy_recorded(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = ended(HostsView(reached=[], refused=[], more_refused=0), "failed")
    assert hosts_of(client) == f'<p class="lede">{NONE_RECORDED}</p>\n'


def test_the_hosts_reached_come_first_then_those_refused_with_the_note(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = ended(HOSTS)
    section = hosts_of(client)
    assert section == (
        '<div class="table-wrap narrow"><table class="data">\n'
        f"{HOST_HEADINGS}\n"
        "<tbody>\n"
        "<tr><td><code>tile.openstreetmap.org</code></td><td>Reached</td></tr>\n"
        "<tr><td><code>api.stripe.com</code></td><td>Reached</td></tr>\n"
        "<tr><td><code>evil.example</code></td><td>Refused</td></tr>\n"
        "<tr><td><code>[password].example.org</code></td><td>Refused</td></tr>\n"
        "</tbody>\n"
        "</table></div>\n"
        f'<p class="source">{MISLEAD}</p>\n'
    )
    assert "<a" not in section
    body = unescape(client.get(run_address()).content.decode())
    in_order = [
        '<h2 id="findings">Findings, most severe first</h2>',
        '<h2 id="ungrouped">Findings not grouped</h2>',
    ]
    assert all(body.index(one) < body.index('<h2 id="hosts">Hosts</h2>') for one in in_order)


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
        "</table></div>\n<p>The proxy also refused 1 request for another host.</p>\n"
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


# ---------------------------------------------------------------- A run awaiting approval

LAPSES = "2026-12-11T15:02:00+00:00"
APPROVE_BY_YOU = "The run's estimate of $7.00 is above the token's allowance of $3.25."


def awaiting_page(**run: Any) -> RunPage:
    """Snug's page as a run awaiting approval, started by octocat with the token ci-checks, the
    page its starter sees unless the test says otherwise."""
    fields: dict[str, Any] = {
        "state": "awaiting_approval",
        "started_by_login": "octocat",
        "token_name": "ci-checks",
        "started_at": None,
        "cost_usd": 0.0,
        "may_stop": False,
        "may_approve": True,
        "spent_today_usd": "1.85",
        "awaiting": Awaiting("7.00", "3.25", LAPSES),
    }
    fields.update(run)
    return replace(
        SNUG_PAGE,
        run=replace(SNUG, **fields),
        testers=[PersonaLine(f"tester-{n}", "Laptop", "waiting", 0, 0) for n in range(7)],
        done=0,
        groups=[],
        ungrouped=[],
        hosts=None,
    )


def test_an_awaiting_run_shows_its_starter_the_notice(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = awaiting_page()
    body = unescape(client.get(run_address()).content.decode())
    assert '<h2 id="approval-h">Waiting for your approval</h2>' in body
    assert '<section class="section panel narrow notice" aria-labelledby="approval-h">' in body
    assert f"<p>{APPROVE_BY_YOU} It waits until you approve it.</p>" in body
    assert "<p>You have spent $1.85 today.</p>" in body
    assert "<p>Footfall cancels it at 15:02 UTC on 11 December if nobody approves it.</p>" in body
    form = re.search(r'<form class="decide".*?</form>', body, re.DOTALL)
    assert form is not None
    assert f'method="post" action="/runs/{SNUG.id}/approve"' in form[0]
    assert 'name="csrfmiddlewaretoken"' in form[0]
    assert form[0].index("Approve the run") < form[0].index("Drop the run")
    assert '<button class="btn btn-primary" type="submit">Approve the run</button>' in form[0]
    assert (
        f'<button class="btn btn-danger" type="submit" formaction="/runs/{SNUG.id}/drop">'
        "Drop the run</button>"
    ) in form[0]
    assert "Stop the run" not in body


def test_an_awaiting_run_tells_others_who_must_approve_it(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = awaiting_page(may_approve=False, spent_today_usd=None)
    body = unescape(client.get(run_address()).content.decode())
    assert '<h2 id="approval-h">Waiting for approval</h2>' in body
    assert f"<p>{APPROVE_BY_YOU} It waits until octocat approves it.</p>" in body
    assert "You have spent" not in body
    assert "Footfall cancels it at 15:02 UTC on 11 December if nobody approves it." in body
    assert "Approve the run" not in body
    assert "<form" not in body.split("</header>")[1]
    signed_in.pages[SNUG.id] = awaiting_page(may_approve=False, spent_today_usd=None, may_stop=True)
    body = client.get(run_address()).content.decode()
    assert "Stop the run" in body
    assert f'action="/runs/{SNUG.id}/stop"' in body
    assert "Approve the run" not in body


def test_an_awaiting_run_has_its_estimate_and_does_not_refresh(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = awaiting_page()
    body = client.get(run_address()).content.decode()
    stats = body[body.index('<div class="stats">') :]
    assert stats.startswith(
        '<div class="stats">\n<div class="stat"><div class="value">'
        '<span class="label label-warn">Awaiting approval</span></div>'
        '<div class="caption">State</div></div>'
    )
    assert '<div class="value">None</div><div class="caption">Findings</div>' in stats
    assert '<div class="value">$7.00</div><div class="caption">Estimate</div>' in stats
    assert (
        '<div class="value">0<small>of 7</small></div><div class="caption">Testers done</div>'
        in stats
    )
    assert 'http-equiv="refresh"' not in body
    assert "Refresh every" not in body
    assert "This page refreshes" not in body


def test_an_awaiting_runs_findings_appear_once_it_starts(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = awaiting_page()
    body = client.get(run_address()).content.decode()
    assert '<p class="lede">Findings appear here once the run starts.</p>' in body
    assert 'class="observations"' not in body
    assert '<p class="lede">The hosts appear here when the run ends.</p>' in body


def test_approving_posts_to_the_orchestrator_and_comes_back(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = awaiting_page()
    checking, token = csrf_client(client, run_address())
    assert checking.post(f"{run_address()}/approve").status_code == 403
    assert not calls(signed_in, "approve")
    response = checking.post(f"{run_address()}/approve", {"csrfmiddlewaretoken": token})
    assert (response.status_code, response["Location"]) == (302, run_address())
    assert response["Cache-Control"] == "no-store"
    assert calls(signed_in, "approve") == [
        {"by": OCTOCAT, "run_id": SNUG.id, "within": None, "through": None}
    ]


def test_dropping_posts_to_the_orchestrator_and_comes_back(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.pages[SNUG.id] = awaiting_page()
    checking, token = csrf_client(client, run_address())
    assert checking.post(f"{run_address()}/drop").status_code == 403
    assert not calls(signed_in, "drop")
    response = checking.post(f"{run_address()}/drop", {"csrfmiddlewaretoken": token})
    assert (response.status_code, response["Location"]) == (302, run_address())
    assert response["Cache-Control"] == "no-store"
    assert calls(signed_in, "drop") == [
        {"by": OCTOCAT, "run_id": SNUG.id, "within": None, "through": None}
    ]


@pytest.mark.parametrize("answer", ["approve", "drop"])
def test_an_answer_refused_as_not_yours_shows_why(
    client: Client, signed_in: FakeOrchestrator, answer: str
) -> None:
    signed_in.pages[SNUG.id] = awaiting_page(may_approve=False)
    signed_in.refusals[answer] = NOT_YOURS_TO_APPROVE
    response = client.post(f"{run_address()}/{answer}")
    body = unescape(response.content.decode())
    assert response.status_code == 403
    assert response["Cache-Control"] == "no-store"
    assert f'<p class="error" role="alert">{NOT_YOURS_TO_APPROVE}</p>' in body


@pytest.mark.parametrize("answer", ["approve", "drop"])
def test_a_second_click_on_approve_comes_back_to_the_run(
    client: Client, signed_in: FakeOrchestrator, answer: str
) -> None:
    signed_in.refusals[answer] = NOT_AWAITING
    response = client.post(f"{run_address()}/{answer}")
    assert (response.status_code, response["Location"]) == (302, run_address())
    assert response["Cache-Control"] == "no-store"


@pytest.mark.parametrize("answer", ["approve", "drop"])
def test_approve_and_drop_take_only_post(
    client: Client, signed_in: FakeOrchestrator, answer: str
) -> None:
    assert client.get(f"{run_address()}/{answer}").status_code == 405


def test_the_runs_list_labels_an_awaiting_run(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.runs = [replace(FROM_GITHUB, state="awaiting_approval", findings=0, testers=7)]
    body = client.get("/runs").content.decode()
    row = row_of(body, FROM_GITHUB.id)
    assert '<span class="label label-warn">Awaiting approval</span>' in row
    assert '<td class="r" data-label="Findings">None</td>' in row


def test_a_declined_or_lapsed_run_says_why(client: Client, signed_in: FakeOrchestrator) -> None:
    for reason, said in (
        (DECLINED, "Stopped: the run was declined."),
        (UNAPPROVED, "Stopped: nobody approved the run within a day."),
    ):
        signed_in.pages[SNUG.id] = a_page(state="cancelled", reason=reason, may_stop=False)
        body = client.get(run_address()).content.decode()
        assert f'<p class="lede">{said}</p>' in body
    signed_in.pages[SNUG.id] = a_page(state="cancelled", reason=CANCELLED, may_stop=False)
    body = client.get(run_address()).content.decode()
    assert "Stopped:" not in body
    assert "the run was cancelled" not in body
