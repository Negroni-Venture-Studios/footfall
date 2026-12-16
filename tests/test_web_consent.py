"""The consent page: sign-in on the way to it, what it shows, and what Approve and Deny do."""

import re
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from django.test import Client
from oauth2_provider.models import Application

from footfall.orchestrator.client import ClientApproved, PersonAccess, SignIn
from footfall.web.models import ClientApproval
from footfall.web.signin import SIGN_IN_NEXT
from tests.oauth_flows import (
    CLAUDE_CALLBACK,
    LOCAL_CALLBACK,
    STATE,
    approve,
    asked,
    claude_client,
    local_client,
)
from tests.test_web import (
    DOMAIN,
    INSTALLED,
    OCTOCAT,
    orchestrator,
    sign_in,
    start_sign_in,
    the_domain,
)
from tests.web_fakes import FakeOrchestrator

__all__ = ["orchestrator", "the_domain"]  # the autouse fixtures of the web tests

SHOP, API = "acme/shop", "acme/api"
CLIENT_CALLS = ("allowed_clients", "client_document")
AUTHORIZE = "/oauth/authorize"
OCTOCAT_CAN_READ = PersonAccess(
    OCTOCAT, "octocat", True, True, "2026-12-07T10:00:00+00:00", [API, SHOP]
)


@pytest.fixture
def client(web_database: Path) -> Client:
    return Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")


@pytest.fixture
def known(orchestrator: FakeOrchestrator) -> FakeOrchestrator:
    """An orchestrator with an allowance of $3.25 by default and $7.50 at most, which octocat,
    once signed in, can read two repositories on."""
    orchestrator.allowance_default = "3.25"
    orchestrator.allowance_most = "7.50"
    orchestrator.app = INSTALLED
    return orchestrator


def signed_in(client: Client, orchestrator: FakeOrchestrator) -> None:
    sign_in(client, orchestrator)
    orchestrator.people[OCTOCAT] = replace(orchestrator.people[OCTOCAT], repositories=[API, SHOP])
    orchestrator.calls.clear()


def without_the_toggles_way_back(body: str) -> str:
    """The page without the theme toggle's `next`, which is the address the page was asked at."""
    return re.sub(r'<input type="hidden" name="next" value="[^"]*">', "", body)


def calls(orchestrator: FakeOrchestrator, name: str) -> list[dict[str, object]]:
    return [fields for operation, fields in orchestrator.calls if operation == name]


def location(response: object) -> tuple[str, dict[str, list[str]]]:
    address = urlparse(response["Location"])  # type: ignore[index]
    return f"{address.scheme}://{address.netloc}{address.path}", parse_qs(address.query)


def test_a_signed_out_person_signs_in_and_comes_back(
    client: Client, known: FakeOrchestrator
) -> None:
    response = client.get(AUTHORIZE, asked(claude_client(), CLAUDE_CALLBACK))
    assert (response.status_code, response["Location"]) == (302, "/signin")
    path = client.session[SIGN_IN_NEXT]
    assert path.startswith("/oauth/authorize?") and "client_id=claude-test-client" in path
    assert client.session.get_expiry_age() <= 600
    assert client.session.get_expiry_age() > 590
    known.sign_ins["abc123"] = SignIn(OCTOCAT, "octocat", True, True, "")
    known.people[OCTOCAT] = PersonAccess(
        OCTOCAT, "octocat", True, True, "2026-12-07T10:00:00+00:00", [API, SHOP]
    )
    state = start_sign_in(client)
    done = client.get("/signin/callback", {"code": "abc123", "state": state})
    assert (done.status_code, done["Location"]) == (302, path)
    assert SIGN_IN_NEXT not in client.session


BAD_RETURNS = [
    "//evil.example/x",
    "https://evil.example/",
    "/\\evil.example",
    "",
    "/" + "a" * 4096,
]


@pytest.mark.parametrize("stored", BAD_RETURNS)
def test_sign_in_never_returns_off_footfall(
    client: Client, known: FakeOrchestrator, stored: str
) -> None:
    known.sign_ins["abc123"] = SignIn(OCTOCAT, "octocat", True, True, "")
    known.people[OCTOCAT] = PersonAccess(
        OCTOCAT, "octocat", True, True, "2026-12-07T10:00:00+00:00", [API, SHOP]
    )
    state = start_sign_in(client)
    session = client.session
    session[SIGN_IN_NEXT] = stored
    session.save()
    done = client.get("/signin/callback", {"code": "abc123", "state": state})
    assert (done.status_code, done["Location"]) == (302, "/")


def page(client: Client, app: Application, uri: str, **extra: str) -> str:
    response = client.get(AUTHORIZE, asked(app, uri, **extra))
    assert response.status_code == 200, response.content
    assert response["Cache-Control"] == "no-store"
    return response.content.decode()


def test_the_page_shows_the_mockups_content(client: Client, known: FakeOrchestrator) -> None:
    app = claude_client()
    signed_in(client, known)
    body = page(client, app, CLAUDE_CALLBACK)
    assert "<title>Connect claude.ai to Footfall</title>" in body
    assert '<h1>Connect <span class="mono">claude.ai</span> to Footfall</h1>' in body
    assert "<p>It calls itself Claude. It asks to start and read runs as octocat.</p>" in body
    assert (
        '<input type="radio" name="scope" value="runs" checked><span>Start and read runs</span>'
        in body
    )
    assert '<input type="radio" name="scope" value="read"><span>Read runs</span>' in body
    for name in (API, SHOP):
        assert (
            f'<input type="checkbox" name="repositories" value="{name}">'
            f'<span class="mono">{name}</span>'
        ) in body
    assert "None ticked means every repository you can read." in body
    assert 'name="allowance" type="text" inputmode="decimal" value="3.25"' in body
    assert "Runs estimated above this wait until you approve them. At most $7.50." in body
    assert '<nav class="tabs"' not in body
    assert body.index('<button class="btn" type="submit">Deny</button>') < body.index(
        '<button class="btn btn-primary" type="submit" name="allow" value="yes">Approve</button>'
    )
    assert "csrfmiddlewaretoken" in body
    assert calls(known, "person") == [{"id": OCTOCAT}]
    assert [name for name, _ in known.calls] == ["allowed_clients", "person", "tokens"]


def test_a_loopback_client_is_an_app_on_this_computer(
    client: Client, known: FakeOrchestrator
) -> None:
    app = local_client()
    signed_in(client, known)
    body = page(client, app, LOCAL_CALLBACK)
    assert "<h1>Connect an app on this computer to Footfall</h1>" in body
    assert "<p>It calls itself Claude Code. It asks to start and read runs as octocat.</p>" in body


def test_a_read_request_offers_only_read(client: Client, known: FakeOrchestrator) -> None:
    app = claude_client()
    signed_in(client, known)
    body = page(client, app, CLAUDE_CALLBACK, scope="read")
    assert '<input type="radio" name="scope" value="read" checked><span>Read runs</span>' in body
    assert 'value="runs"' not in body
    assert "<p>It calls itself Claude. It asks to read runs as octocat.</p>" in body
    assert 'name="allowance"' not in body


@pytest.mark.parametrize("scope", ["runs admin", "admin"])
def test_unknown_scopes_are_dropped(client: Client, known: FakeOrchestrator, scope: str) -> None:
    app = claude_client()
    signed_in(client, known)
    body = page(client, app, CLAUDE_CALLBACK, scope=scope)
    assert '<input type="radio" name="scope" value="runs" checked>' in body
    assert '<input type="radio" name="scope" value="read">' in body
    assert "admin" not in without_the_toggles_way_back(body)


def test_the_page_lets_its_form_reach_the_client(client: Client, known: FakeOrchestrator) -> None:
    claude, local = claude_client(), local_client()
    signed_in(client, known)
    plain = client.get("/runs")["Content-Security-Policy"]
    assert "form-action 'self';" in plain + ";"
    for app, uri, origin in (
        (claude, CLAUDE_CALLBACK, "https://claude.ai"),
        (local, LOCAL_CALLBACK, "http://localhost:54321"),
    ):
        header = client.get(AUTHORIZE, asked(app, uri))["Content-Security-Policy"]
        directives = {d.split()[0]: d for d in header.split("; ") if d}
        assert directives["form-action"] == f"form-action 'self' {origin}"
        rest = {name: text for name, text in directives.items() if name != "form-action"}
        assert rest == {
            name: text
            for name, text in {d.split()[0]: d for d in plain.split("; ") if d}.items()
            if name != "form-action"
        }


def test_an_odd_host_adds_no_source_or_directive_to_the_policy(
    client: Client, known: FakeOrchestrator
) -> None:
    odd = "https://evil.example;script-src-*/cb"
    app = Application.objects.create(
        client_id="odd-test-client",
        name="Odd",
        client_type=Application.CLIENT_PUBLIC,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
        redirect_uris=odd,
    )
    signed_in(client, known)
    response = client.get(AUTHORIZE, asked(app, odd))
    assert response.status_code == 200
    plain = client.get("/runs")["Content-Security-Policy"]

    def names(header: str) -> list[str]:
        return [d.split()[0] for d in header.split("; ") if d]

    assert names(response["Content-Security-Policy"]) == names(plain)
    assert "form-action 'self'" in response["Content-Security-Policy"].split("; ")


def test_both_servers_leave_oauthlib_error_catching_off() -> None:
    """With it on, oauthlib logs the text of an error, and a bad request body is quoted in one."""
    from footfall.web import consent, oauth_views

    for view in (consent.ConsentView, oauth_views.TokenView, oauth_views.RevokeView):
        assert view.get_server().catch_errors is False


def approval_form(app: Application, uri: str, **form: object) -> dict[str, object]:
    fields: dict[str, object] = {
        **asked(app, uri),
        "scope": "runs",
        "repositories": [SHOP],
        "allowance": "4.00",
        "allow": "yes",
    }
    fields.update(form)
    return fields


def test_approving_records_the_approval_and_returns_a_code(
    client: Client, known: FakeOrchestrator
) -> None:
    app = claude_client()
    signed_in(client, known)
    known.approved = ClientApproved("runs", (SHOP,), "4.00")
    response = client.post(AUTHORIZE, approval_form(app, CLAUDE_CALLBACK))
    assert response.status_code == 302
    assert calls(known, "approve_client") == [
        {
            "by": OCTOCAT,
            "client": "Claude",
            "returns_to": "claude.ai",
            "scope": "runs",
            "repositories": [SHOP],
            "allowance": "4.00",
        }
    ]
    approval = ClientApproval.objects.get()
    assert (approval.person_id, approval.application_id) == (OCTOCAT, app.pk)
    assert (approval.scope, approval.repositories) == ("runs", [SHOP])
    assert str(approval.allowance_usd) == "4.00"
    base, found = location(response)
    assert base == CLAUDE_CALLBACK
    assert found["state"] == [STATE]
    assert found["iss"] == ["https://footfall.example"]
    assert len(found["code"][0]) > 10


def test_a_loopback_approval_says_it_returns_to_this_computer(
    client: Client, known: FakeOrchestrator
) -> None:
    app = local_client()
    signed_in(client, known)
    response = client.post(AUTHORIZE, approval_form(app, LOCAL_CALLBACK))
    assert response.status_code == 302
    [call] = calls(known, "approve_client")
    assert (call["client"], call["returns_to"]) == ("Claude Code", "this computer")
    assert location(response)[0] == LOCAL_CALLBACK


def test_a_second_approval_replaces_the_first(client: Client, known: FakeOrchestrator) -> None:
    app = claude_client()
    signed_in(client, known)
    client.post(AUTHORIZE, approval_form(app, CLAUDE_CALLBACK))
    client.post(AUTHORIZE, approval_form(app, CLAUDE_CALLBACK, scope="read", repositories=[API]))
    approval = ClientApproval.objects.get()
    assert (approval.scope, approval.repositories, approval.allowance_usd) == ("read", [API], None)


def test_denying_records_nothing(client: Client, known: FakeOrchestrator) -> None:
    app = claude_client()
    signed_in(client, known)
    form = approval_form(app, CLAUDE_CALLBACK)
    del form["allow"]
    response = client.post(AUTHORIZE, form)
    base, found = location(response)
    assert (response.status_code, base) == (302, CLAUDE_CALLBACK)
    assert found["error"] == ["access_denied"]
    assert found["state"] == [STATE]
    assert found["iss"] == ["https://footfall.example"]
    assert calls(known, "approve_client") == []
    assert not ClientApproval.objects.exists()


def test_denying_never_leads_to_an_address_the_client_did_not_register(
    client: Client, known: FakeOrchestrator
) -> None:
    app = claude_client()
    signed_in(client, known)
    form = approval_form(app, "https://evil.example/cb")
    del form["allow"]
    response = client.post(AUTHORIZE, form)
    assert response.status_code == 400
    assert "Location" not in response
    assert "This app cannot connect" in response.content.decode()


def test_a_refused_allowance_shows_why_and_keeps_what_was_typed(
    client: Client, known: FakeOrchestrator
) -> None:
    app = claude_client()
    signed_in(client, known)
    known.refusals["approve_client"] = "The allowance must be dollars from 0 to 7.50."
    response = client.post(AUTHORIZE, approval_form(app, CLAUDE_CALLBACK, allowance="9.00"))
    body = response.content.decode()
    assert response.status_code == 400
    assert "Location" not in response
    assert "The allowance must be dollars from 0 to 7.50." in body
    assert 'value="9.00"' in body
    assert f'<input type="checkbox" name="repositories" value="{SHOP}" checked>' in body
    assert f'<input type="checkbox" name="repositories" value="{API}">' in body
    assert not ClientApproval.objects.exists()


def test_the_page_is_shown_even_when_asked_not_to_be(
    client: Client, known: FakeOrchestrator
) -> None:
    app = claude_client()
    signed_in(client, known)
    assert client.post(AUTHORIZE, approval_form(app, CLAUDE_CALLBACK)).status_code == 302
    for extra in ({"approval_prompt": "auto"}, {"prompt": "none"}):
        response = client.get(AUTHORIZE, asked(app, CLAUDE_CALLBACK, **extra))
        assert response.status_code == 200


def test_skipping_authorisation_is_never_done(client: Client, known: FakeOrchestrator) -> None:
    app = claude_client()
    Application.objects.filter(pk=app.pk).update(skip_authorization=True)
    signed_in(client, known)
    assert client.get(AUTHORIZE, asked(app, CLAUDE_CALLBACK)).status_code == 200


def test_a_request_footfall_cannot_return_shows_fixed_copy(
    client: Client, known: FakeOrchestrator
) -> None:
    app = claude_client()
    signed_in(client, known)
    queries = [
        asked(app, CLAUDE_CALLBACK, client_id="no-such-client"),
        asked(app, CLAUDE_CALLBACK, client_id="https://evil.example/"),
        asked(app, "https://claude.ai/other"),
        asked(app, "https://evil.example/cb"),
        asked(app, "http://claude.ai/api/mcp/auth_callback"),
    ]
    for query in queries:
        known.calls.clear()
        response = client.get(AUTHORIZE, query)
        body = response.content.decode()
        assert response.status_code == 400, query
        assert "Location" not in response
        assert "<h1>This app cannot connect</h1>" in body
        assert (
            "Footfall cannot check where this app wants to return. "
            "Ask its makers to check how it connects."
        ) in body
        shown = without_the_toggles_way_back(body)
        assert "evil" not in shown and "no-such-client" not in shown
        # An address as a client_id is fetched as a metadata document, and refused.
        others = [name for name, _ in known.calls if name not in CLIENT_CALLS]
        assert others == ["person"]


@pytest.mark.parametrize(
    "extra",
    [{"code_challenge": ""}, {"code_challenge_method": "plain"}, {"code_challenge_method": ""}],
    ids=["no challenge", "plain", "no method"],
)
def test_pkce_must_be_s256(client: Client, known: FakeOrchestrator, extra: dict[str, str]) -> None:
    app = claude_client()
    signed_in(client, known)
    response = client.get(AUTHORIZE, asked(app, CLAUDE_CALLBACK, **extra))
    base, found = location(response)
    assert (response.status_code, base) == (302, CLAUDE_CALLBACK)
    assert found["error"] == ["invalid_request"]
    assert found["state"] == [STATE]
    assert found["iss"] == ["https://footfall.example"]


def test_another_resource_is_refused(client: Client, known: FakeOrchestrator) -> None:
    app = claude_client()
    signed_in(client, known)
    response = client.get(
        AUTHORIZE, asked(app, CLAUDE_CALLBACK, resource="https://elsewhere.example/mcp")
    )
    assert location(response)[1]["error"] == ["invalid_target"]
    mine = client.get(
        AUTHORIZE, asked(app, CLAUDE_CALLBACK, resource="https://footfall.example/mcp")
    )
    assert mine.status_code == 200
    none = client.get(AUTHORIZE, asked(app, CLAUDE_CALLBACK, resource=""))
    assert none.status_code == 200


def test_another_resource_is_refused_when_the_form_is_posted(
    client: Client, known: FakeOrchestrator
) -> None:
    app = claude_client()
    signed_in(client, known)
    form = approval_form(app, CLAUDE_CALLBACK, resource="https://elsewhere.example/mcp")
    response = client.post(AUTHORIZE, form)
    assert location(response)[1]["error"] == ["invalid_target"]


def test_only_the_code_response_type_is_served(client: Client, known: FakeOrchestrator) -> None:
    app = claude_client()
    signed_in(client, known)
    response = client.get(AUTHORIZE, asked(app, CLAUDE_CALLBACK, response_type="token"))
    base, found = location(response)
    assert (response.status_code, base) == (302, CLAUDE_CALLBACK)
    assert found["error"] == ["unsupported_response_type"]


def test_the_form_needs_the_csrf_token(known: FakeOrchestrator, web_database: Path) -> None:
    checking = Client(enforce_csrf_checks=True, HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    app = claude_client()
    signed_in(checking, known)
    response = checking.post(AUTHORIZE, approval_form(app, CLAUDE_CALLBACK))
    assert response.status_code == 403
    assert not ClientApproval.objects.exists()


def test_the_orchestrator_refusing_the_person_signs_them_out(
    client: Client, known: FakeOrchestrator
) -> None:
    app = claude_client()
    signed_in(client, known)
    known.people[OCTOCAT] = replace(known.people[OCTOCAT], allowed=False)
    response = client.get(AUTHORIZE, asked(app, CLAUDE_CALLBACK))
    assert (response.status_code, response["Location"]) == (302, "/signin")


def test_an_approval_the_orchestrator_refuses_for_the_person_is_not_kept(
    client: Client, known: FakeOrchestrator
) -> None:
    app = claude_client()
    signed_in(client, known)
    known.refusals["approve_client"] = "You no longer have access to Footfall. Sign in again."
    response = client.post(AUTHORIZE, approval_form(app, CLAUDE_CALLBACK))
    assert response.status_code == 400
    assert not ClientApproval.objects.exists()


def test_an_approval_keeps_where_the_client_returns(
    client: Client, known: FakeOrchestrator
) -> None:
    signed_in(client, known)
    claude, code = claude_client(), local_client()
    approve(client, claude, CLAUDE_CALLBACK)
    approve(client, code, LOCAL_CALLBACK)
    kept = {a.application.name: a.returns_to for a in ClientApproval.objects.all()}
    assert kept == {"Claude": "claude.ai", "Claude Code": ""}
