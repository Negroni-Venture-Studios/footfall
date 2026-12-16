"""The Tokens page: each person's agent tokens, the form that makes one, and revoking."""

import dataclasses
import hashlib
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application, Grant, RefreshToken

from footfall.orchestrator.client import OrchestratorUnreachable, TokenRow
from footfall.orchestrator.visible import NO_ACCESS
from footfall.token_value import new_value
from footfall.web import oauth
from footfall.web.models import ClientApproval
from footfall.web.people.models import Person
from tests.oauth_flows import CLAUDE_CALLBACK, claude_client, connect, local_client
from tests.test_web import DOMAIN, OCTOCAT, READABLE, orchestrator, sign_in, the_domain
from tests.web_fakes import FakeOrchestrator

__all__ = ["orchestrator", "the_domain"]  # the autouse fixtures of the web tests

VALUE = re.compile(r"footfall_[A-Za-z0-9_-]{43}")
OTHER = "acme/shop"
FORM = {"name": "ci-checks", "scope": "runs", "expires": "30", "allowance": ""}
CI_CHECKS = TokenRow(7, "ci-checks", "runs", (), "5.00", "2027-01-09T09:30:00+00:00", None)
DASHBOARD = TokenRow(
    8, "dashboard", "read", (OTHER, READABLE), None, None, "2026-12-10T14:31:59+00:00"
)


@pytest.fixture
def client(web_database: Path) -> Client:
    return Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")


@pytest.fixture
def signed_in(client: Client, orchestrator: FakeOrchestrator) -> FakeOrchestrator:
    """`octocat`, signed in, who can read two repositories."""
    sign_in(client, orchestrator)
    person = orchestrator.people[OCTOCAT]
    orchestrator.people[OCTOCAT] = dataclasses.replace(person, repositories=[READABLE, OTHER])
    return orchestrator


def not_an_admin(orchestrator: FakeOrchestrator) -> None:
    person = orchestrator.people[OCTOCAT]
    orchestrator.people[OCTOCAT] = dataclasses.replace(person, admin=False)


def calls(orchestrator: FakeOrchestrator, name: str) -> list[dict[str, object]]:
    return [fields for operation, fields in orchestrator.calls if operation == name]


def tabs(body: str) -> list[str]:
    nav = body[body.index('<nav class="tabs"') : body.index("</nav>")]
    return re.findall(r"<a [^>]*>([^<]+)</a>", nav)


def row_of(body: str, name: str) -> str:
    """The table's row for the token called `name`."""
    for row in body.split("<tr>")[1:]:
        if f'<th scope="row" class="full mono">{name}</th>' in row:
            return row[: row.index("</tr>")]
    raise AssertionError(f"no row for {name}")


def test_the_tokens_tab_is_for_everyone(client: Client, signed_in: FakeOrchestrator) -> None:
    body = client.get("/tokens").content.decode()
    assert tabs(body) == ["Runs", "Tokens", "Settings", "Audit log"]
    assert '<a href="/tokens" aria-current="page">Tokens</a>' in body
    assert '<a href="/runs">Runs</a>' in body
    not_an_admin(signed_in)
    body = client.get("/runs").content.decode()
    assert tabs(body) == ["Runs", "Tokens"]
    assert '<a href="/tokens">Tokens</a>' in body
    body = client.get("/tokens").content.decode()
    assert tabs(body) == ["Runs", "Tokens"]
    assert '<a href="/tokens" aria-current="page">Tokens</a>' in body


def test_the_page_lists_each_token_as_the_mockup_does(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    not_an_admin(signed_in)
    signed_in.tokens_made = {7: CI_CHECKS, 8: DASHBOARD}
    response = client.get("/tokens")
    body = response.content.decode()
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    assert calls(signed_in, "tokens") == [{"by": OCTOCAT}]
    assert '<h1 class="page-title">Tokens</h1>' in body
    assert body.index(">dashboard</th>") < body.index(">ci-checks</th>")  # as the orchestrator
    ci = row_of(body, "ci-checks")
    for cell in (
        '<td data-label="Can">Start and read runs</td>',
        '<td class="full" data-label="Repositories">Every repository you can read</td>',
        '<td class="r" data-label="Allowance">$5.00</td>',
        '<td data-label="Expires">9 Jan 2027</td>',
        '<td class="when" data-label="Last used">Never</td>',
        '<form class="inline-form" method="post" action="/tokens/7/revoke">',
        '<button class="btn" type="submit" aria-label="Revoke ci-checks">Revoke</button>',
    ):
        assert cell in ci
    dashboard = row_of(body, "dashboard")
    for cell in (
        '<td data-label="Can">Read runs</td>',
        f'<span class="mono">{OTHER}</span>, <span class="mono">{READABLE}</span>',
        '<td class="r" data-label="Allowance">None</td>',
        '<td data-label="Expires">Never</td>',
        '<td class="when" data-label="Last used">10 Dec 14:31</td>',
        'action="/tokens/8/revoke"',
    ):
        assert cell in dashboard
    assert body.index("Agent tokens") < body.index("Approved clients") < body.index("Make a token")


def test_a_person_with_no_tokens_is_told_so(client: Client, signed_in: FakeOrchestrator) -> None:
    body = client.get("/tokens").content.decode()
    assert "<p>No tokens yet.</p>" in body
    assert '<table class="data stack">' not in body


def test_the_form_offers_the_persons_repositories(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    body = client.get("/tokens").content.decode()
    assert '<form class="form" method="post" action="/tokens">' in body
    assert 'name="csrfmiddlewaretoken"' in body
    for name in (READABLE, OTHER):
        assert f'<input type="checkbox" name="repositories" value="{name}">' in body
    assert body.count('name="repositories"') == 2
    assert "None ticked means every repository you can read." in body
    assert '<input type="radio" name="scope" value="runs" checked>' in body
    assert '<input type="radio" name="scope" value="read">' in body
    assert '<option value="30" selected>In 30 days</option>' in body
    assert 'placeholder="5.00"' in body
    assert re.search(r'<p class="hint" id="allowance-hint">[^<]*At most \$12\.00\.</p>', body)


def test_the_allowance_hint_follows_the_orchestrator(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.allowance_most, signed_in.allowance_default = "3.50", "3.50"
    body = client.get("/tokens").content.decode()
    assert "At most $3.50.</p>" in body
    assert 'placeholder="3.50"' in body


def test_making_a_token_shows_its_value_once(client: Client, signed_in: FakeOrchestrator) -> None:
    form = {**FORM, "repositories": [OTHER], "allowance": " 7.25 ", "name": " ci-checks "}
    response = client.post("/tokens", form)
    body = response.content.decode()
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    assert 'Your new token, <span class="mono">ci-checks</span>' in body
    assert "Copy it now. Footfall keeps only a digest and cannot show it again." in body
    [value] = VALUE.findall(body)
    assert len(value) == 52
    assert f'readonly value="{value}"' in body
    [made] = calls(signed_in, "make_token")
    assert made == {
        "by": OCTOCAT,
        "name": "ci-checks",
        "scope": "runs",
        "repositories": [OTHER],
        "expires": "30",
        "allowance": "7.25",
        "digest": hashlib.sha256(value.encode()).hexdigest(),
    }
    assert all(value not in str(fields) for _, fields in signed_in.calls)
    operations = [operation for operation, _ in signed_in.calls]
    assert operations.index("make_token") < len(operations) - 1 - operations[::-1].index("tokens")
    assert row_of(body, "ci-checks")
    again = client.get("/tokens").content.decode()
    assert value not in again
    assert "Your new token" not in again
    assert row_of(again, "ci-checks")


@pytest.mark.parametrize("failure", ["dropped", "down"])
def test_a_made_token_is_shown_though_the_list_then_fails(
    client: Client, signed_in: FakeOrchestrator, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    made = signed_in.make_token

    async def make_then_fail(by: int, **fields: Any) -> int:
        token = await made(by, **fields)
        setattr(signed_in, failure, True)
        return token

    monkeypatch.setattr(signed_in, "make_token", make_then_fail)
    response = client.post("/tokens", FORM)
    body = response.content.decode()
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    assert 'Your new token, <span class="mono">ci-checks</span>' in body
    [value] = VALUE.findall(body)
    assert f'readonly value="{value}"' in body
    assert [operation for operation, _ in signed_in.calls][-2:] == ["make_token", "tokens"]
    assert "Footfall could not list your tokens. Load the page again to see them." in body
    assert '<table class="data stack">' not in body
    assert "No tokens yet." not in body
    assert "Make the token" not in body


def test_a_form_with_a_field_missing_makes_no_token(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    for missing in ("name", "scope", "expires", "allowance"):
        form = {key: value for key, value in FORM.items() if key != missing}
        response = client.post("/tokens", form)
        body = response.content.decode()
        assert response.status_code == 400
        assert "Fill in every field of the form, then make the token." in body
        assert not VALUE.search(body)
    assert calls(signed_in, "make_token") == []


def test_a_refused_token_shows_why_and_keeps_what_was_typed(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.refusals["make_token"] = "You already have a token called ci-checks."
    form = {
        "name": "ci-checks",
        "scope": "read",
        "repositories": [READABLE, OTHER],
        "expires": "90",
        "allowance": "7.25",
    }
    response = client.post("/tokens", form)
    body = response.content.decode()
    assert response.status_code == 400
    assert '<p class="error" role="alert">You already have a token called ci-checks.</p>' in body
    assert 'id="token-name" name="name" type="text"' in body
    assert 'value="ci-checks"' in body
    for name in (READABLE, OTHER):
        assert f'<input type="checkbox" name="repositories" value="{name}" checked>' in body
    assert '<input type="radio" name="scope" value="read" checked>' in body
    assert '<input type="radio" name="scope" value="runs">' in body
    assert '<option value="90" selected>In 90 days</option>' in body
    assert 'name="allowance" type="text" inputmode="decimal" value="7.25"' in body
    assert "Your new token" not in body
    assert not VALUE.search(body)


def test_a_person_who_lost_access_is_asked_to_sign_in_again(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.refusals["tokens"] = NO_ACCESS
    response = client.get("/tokens")
    assert response.status_code == 403
    assert NO_ACCESS in response.content.decode()
    del signed_in.refusals["tokens"]
    signed_in.refusals["make_token"] = NO_ACCESS
    response = client.post("/tokens", FORM)
    assert response.status_code == 403
    assert not VALUE.search(response.content.decode())


def test_revoking_takes_one_click(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.tokens_made = {7: CI_CHECKS, 8: DASHBOARD}
    response = client.post("/tokens/7/revoke")
    assert (response.status_code, response["Location"]) == (303, "/tokens")
    assert response["Cache-Control"] == "no-store"
    assert calls(signed_in, "revoke_token") == [{"by": OCTOCAT, "token": 7}]
    assert list(signed_in.tokens_made) == [8]
    assert client.get("/tokens/7/revoke").status_code == 405


def test_revoking_a_token_that_is_gone_says_so(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.tokens_made = {8: DASHBOARD}
    response = client.post("/tokens/7/revoke")
    body = response.content.decode()
    assert response.status_code == 404
    assert '<p class="error" role="alert">There is no such token.</p>' in body
    assert row_of(body, "dashboard")
    before = len(signed_in.calls)
    response = client.post("/tokens/0/revoke")
    assert response.status_code == 404
    assert "There is no such token." in response.content.decode()
    assert calls(signed_in, "revoke_token")[-1] == {"by": OCTOCAT, "token": 7}
    assert all(operation != "revoke_token" for operation, _ in signed_in.calls[before:])


def test_the_forms_need_the_csrf_token(client: Client, signed_in: FakeOrchestrator) -> None:
    signed_in.tokens_made = {7: CI_CHECKS}
    assert client.get("/tokens").status_code == 200  # sets the CSRF cookie
    checking = Client(
        enforce_csrf_checks=True,
        HTTP_HOST=DOMAIN,
        HTTP_X_FORWARDED_PROTO="https",
        HTTP_ORIGIN=f"https://{DOMAIN}",
        HTTP_REFERER=f"https://{DOMAIN}/",
    )
    checking.cookies = client.cookies
    token = client.cookies[settings.CSRF_COOKIE_NAME].value
    approval = a_client_approval(claude_client())
    for address, form in (
        ("/tokens", FORM),
        ("/tokens/7/revoke", {}),
        (f"/tokens/clients/{approval.id}/revoke", {}),
    ):
        assert checking.post(address, form).status_code == 403
        allowed = checking.post(address, {**form, "csrfmiddlewaretoken": token})
        assert allowed.status_code in (200, 303)
    assert len(calls(signed_in, "make_token")) == 1
    assert len(calls(signed_in, "revoke_token")) == 1
    assert len(calls(signed_in, "revoke_client")) == 1


def test_signed_out_people_go_to_sign_in(client: Client, orchestrator: FakeOrchestrator) -> None:
    for response in (
        client.get("/tokens"),
        client.post("/tokens", FORM),
        client.post("/tokens/7/revoke"),
    ):
        assert (response.status_code, response["Location"]) == (302, "/signin")
    assert [operation for operation, _ in orchestrator.calls] == []


def test_no_value_or_digest_reaches_the_log(
    client: Client, signed_in: FakeOrchestrator, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        body = client.post("/tokens", FORM).content.decode()
        client.get("/tokens")
    [value] = VALUE.findall(body)
    assert value not in caplog.text
    assert hashlib.sha256(value.encode()).hexdigest() not in caplog.text


# ---------------------------------------------------------------- approved clients


def a_client_approval(
    app: Application,
    *,
    person: int = OCTOCAT,
    scope: str = "runs",
    repositories: tuple[str, ...] = (),
    allowance: str | None = "3.25",
    approved: datetime = datetime(2026, 12, 2, 9, 0, tzinfo=UTC),
    used: datetime | None = None,
    returns_to: str = "claude.ai",
) -> ClientApproval:
    holder, _ = Person.objects.get_or_create(github_id=person, defaults={"login": f"p{person}"})
    return ClientApproval.objects.create(
        person=holder,
        application=app,
        scope=scope,
        repositories=list(repositories),
        allowance_usd=allowance,
        approved_at=approved,
        last_used_at=used,
        returns_to=returns_to,
    )


def clients_section(body: str) -> str:
    start = body.index('<section class="section" aria-labelledby="clients-h">')
    return body[start : body.index("</section>", start)]


def client_row(body: str, name: str) -> str:
    for row in clients_section(body).split("<tr>")[1:]:
        if f'<th scope="row" class="full">{name}</th>' in row:
            return row[: row.index("</tr>")]
    raise AssertionError(f"no row for {name}")


def test_the_page_lists_approved_clients_as_the_mockup_does(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    signed_in.allowance_most = "7.50"
    claude = a_client_approval(claude_client(), used=datetime(2026, 12, 10, 11, 40, tzinfo=UTC))
    code = a_client_approval(
        local_client(),
        repositories=("acme/shop",),
        allowance="9.00",
        approved=datetime(2026, 12, 8, 9, 0, tzinfo=UTC),
        returns_to="",
    )
    body = client.get("/tokens").content.decode()
    part = clients_section(body)
    assert '<h2 id="clients-h">Approved clients</h2>' in part
    assert "Agents you approved when they asked to sign in, such as Claude." in part
    assert part.index("Claude Code") < part.index(">Claude<")
    row = client_row(body, "Claude Code")
    for shown in (
        "this computer",
        '<span class="mono">acme/shop</span>',
        "$7.50",
        "8 Dec",
        "Never",
    ):
        assert shown in row
    row = client_row(body, "Claude")
    for shown in (
        '<span class="mono">claude.ai</span>',
        "Start and read runs",
        "Every repository you can read",
        "$3.25",
        "2 Dec",
        "10 Dec 11:40",
        f'action="/tokens/clients/{claude.id}/revoke"',
        'aria-label="Revoke Claude"',
    ):
        assert shown in row
    assert f'action="/tokens/clients/{code.id}/revoke"' in client_row(body, "Claude Code")


def test_a_read_approval_shows_no_allowance(client: Client, signed_in: FakeOrchestrator) -> None:
    a_client_approval(claude_client(), scope="read", allowance=None)
    row = client_row(client.get("/tokens").content.decode(), "Claude")
    assert 'data-label="Allowance">None<' in row
    assert "Read runs" in row


def test_a_person_with_no_approved_clients_is_told_so(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    part = clients_section(client.get("/tokens").content.decode())
    assert "No clients yet." in part


def test_only_the_persons_own_approvals_are_listed(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    a_client_approval(claude_client(), person=7)
    part = clients_section(client.get("/tokens").content.decode())
    assert "No clients yet." in part
    assert "Claude" not in part.replace("such as Claude", "")


def an_other_person_holding(app: Application) -> ClientApproval:
    """Person 7's approval of `app`, with an access token, a refresh token, and a code."""
    other = a_client_approval(app, person=7)
    access = AccessToken.objects.create(
        user_id=7,
        token=new_value(),
        application=app,
        expires=timezone.now() + timedelta(hours=1),
        scope="runs",
        resource=[oauth.resource()],
    )
    RefreshToken.objects.create(user_id=7, token=new_value(), application=app, access_token=access)
    Grant.objects.create(
        user_id=7,
        code=new_value(),
        application=app,
        expires=timezone.now() + timedelta(minutes=1),
        redirect_uri=CLAUDE_CALLBACK,
        scope="runs",
    )
    return other


def holdings(person: int) -> tuple[int, int, int, int]:
    return (
        AccessToken.objects.filter(user_id=person).count(),
        RefreshToken.objects.filter(user_id=person).count(),
        Grant.objects.filter(user_id=person).count(),
        ClientApproval.objects.filter(person_id=person).count(),
    )


def test_revoking_a_client_ends_its_access_and_keeps_others(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    app = claude_client()
    tokens = connect(client, signed_in, app)
    signed_in.calls.clear()
    an_other_person_holding(app)
    mine = ClientApproval.objects.get(person_id=OCTOCAT)
    assert holdings(OCTOCAT)[0] == 1

    answer = client.post(f"/tokens/clients/{mine.id}/revoke")

    assert (answer.status_code, answer["Location"]) == (303, "/tokens")
    assert holdings(OCTOCAT) == (0, 0, 0, 0)
    assert oauth.caller_for(tokens["access_token"]) is None
    assert holdings(7) == (1, 1, 1, 1)
    assert Application.objects.filter(pk=app.pk).exists()
    assert calls(signed_in, "revoke_client") == [
        {"by": OCTOCAT, "client": "Claude", "returns_to": "claude.ai"}
    ]


def test_revoking_an_app_on_this_computer_says_so(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    approval = a_client_approval(local_client(), returns_to="")
    client.post(f"/tokens/clients/{approval.id}/revoke")
    assert calls(signed_in, "revoke_client") == [
        {"by": OCTOCAT, "client": "Claude Code", "returns_to": "this computer"}
    ]


@pytest.mark.parametrize("which", ["other", "zero", "huge"])
def test_revoking_a_client_that_is_not_the_persons_finds_none(
    client: Client, signed_in: FakeOrchestrator, which: str
) -> None:
    other = an_other_person_holding(claude_client())
    found = {"other": other.id, "zero": 0, "huge": 2**63}[which]
    answer = client.post(f"/tokens/clients/{found}/revoke")
    assert answer.status_code == 404
    assert "There is no such client." in answer.content.decode()
    assert holdings(7) == (1, 1, 1, 1)
    assert calls(signed_in, "revoke_client") == []


def test_revoking_without_the_orchestrator_deletes_nothing(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    app = claude_client()
    tokens = connect(client, signed_in, app)
    mine = ClientApproval.objects.get()

    async def unreachable(*args: Any, **kwargs: Any) -> None:
        raise OrchestratorUnreachable("nothing answers")

    signed_in.revoke_client = unreachable  # type: ignore[method-assign]
    answer = client.post(f"/tokens/clients/{mine.id}/revoke")
    assert answer.status_code == 503
    assert holdings(OCTOCAT)[0] == 1
    assert oauth.caller_for(tokens["access_token"]) is not None


def test_a_refused_person_who_revokes_is_sent_to_sign_in(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    app = claude_client()
    connect(client, signed_in, app)
    mine = ClientApproval.objects.get()
    signed_in.refusals["revoke_client"] = NO_ACCESS
    answer = client.post(f"/tokens/clients/{mine.id}/revoke")
    assert answer.status_code == 403
    assert holdings(OCTOCAT)[0] == 1


def test_a_client_with_a_300_character_hostname_is_revoked(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    long = "a" * 300
    app = claude_client()
    Application.objects.filter(pk=app.pk).update(
        name="", redirect_uris=f"https://{long}.example/cb"
    )
    app.refresh_from_db()
    tokens = connect(client, signed_in, app, redirect_uri=f"https://{long}.example/cb")
    mine = ClientApproval.objects.get()
    ClientApproval.objects.filter(pk=mine.pk).update(returns_to=f"{long}.example")
    signed_in.calls.clear()

    answer = client.post(f"/tokens/clients/{mine.id}/revoke")

    assert (answer.status_code, answer["Location"]) == (303, "/tokens")
    (sent,) = calls(signed_in, "revoke_client")
    assert 1 <= len(str(sent["client"])) <= 64
    assert 1 <= len(str(sent["returns_to"])) <= 253
    assert holdings(OCTOCAT) == (0, 0, 0, 0)
    assert oauth.caller_for(tokens["access_token"]) is None


def test_a_refusal_for_a_field_still_revokes(client: Client, signed_in: FakeOrchestrator) -> None:
    app = claude_client()
    tokens = connect(client, signed_in, app)
    mine = ClientApproval.objects.get()
    signed_in.refusals["revoke_client"] = "client must be 1 to 64 printable characters"
    answer = client.post(f"/tokens/clients/{mine.id}/revoke")
    assert (answer.status_code, answer["Location"]) == (303, "/tokens")
    assert holdings(OCTOCAT) == (0, 0, 0, 0)
    assert oauth.caller_for(tokens["access_token"]) is None


def test_an_orchestrator_that_does_not_answer_deletes_nothing_and_says_to_try_again(
    client: Client, signed_in: FakeOrchestrator
) -> None:
    tokens = connect(client, signed_in, claude_client())
    mine = ClientApproval.objects.get()

    async def unreachable(*args: Any, **kwargs: Any) -> None:
        raise OrchestratorUnreachable("nothing answers")

    signed_in.revoke_client = unreachable  # type: ignore[method-assign]
    answer = client.post(f"/tokens/clients/{mine.id}/revoke")
    assert answer.status_code == 503
    assert "Try again in a minute." in answer.content.decode()
    assert holdings(OCTOCAT)[0] == 1
    assert oauth.caller_for(tokens["access_token"]) is not None


@pytest.mark.parametrize(
    "refusal",
    ["The run database failed.", "Something unexpected went wrong.", "client is not a field"],
)
def test_any_other_refusal_of_the_entry_deletes_nothing_and_says_to_try_again(
    client: Client, signed_in: FakeOrchestrator, refusal: str
) -> None:
    tokens = connect(client, signed_in, claude_client())
    mine = ClientApproval.objects.get()
    signed_in.refusals["revoke_client"] = refusal
    answer = client.post(f"/tokens/clients/{mine.id}/revoke")
    assert answer.status_code == 503
    assert "Try again in a minute." in answer.content.decode()
    assert holdings(OCTOCAT)[0] == 1
    assert oauth.caller_for(tokens["access_token"]) is not None


@pytest.mark.parametrize(
    "refusal",
    [
        "client must be 1 to 64 printable characters naming the client",
        "returns_to must be 1 to 253 printable characters naming where the client returns",
    ],
)
def test_a_refusal_of_the_entrys_fields_still_revokes(
    client: Client, signed_in: FakeOrchestrator, refusal: str
) -> None:
    tokens = connect(client, signed_in, claude_client())
    mine = ClientApproval.objects.get()
    signed_in.refusals["revoke_client"] = refusal
    answer = client.post(f"/tokens/clients/{mine.id}/revoke")
    assert (answer.status_code, answer["Location"]) == (303, "/tokens")
    assert holdings(OCTOCAT) == (0, 0, 0, 0)
    assert oauth.caller_for(tokens["access_token"]) is None
