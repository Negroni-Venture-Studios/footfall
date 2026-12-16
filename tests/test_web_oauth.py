"""The token endpoint, revocation, and the two metadata documents."""

import hashlib
import json
import logging
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.urls import URLPattern, get_resolver
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application, Grant, RefreshToken

from footfall.orchestrator.client import SignIn
from footfall.web.models import ClientApproval
from tests.oauth_flows import (
    CLAUDE_CALLBACK,
    LOCAL_CALLBACK,
    VERIFIER,
    approve,
    claude_client,
    connect,
    exchange,
    local_client,
    post_token,
    refresh,
)
from tests.test_web import DOMAIN, OCTOCAT, orchestrator, start_sign_in, the_domain
from tests.web_fakes import FakeOrchestrator

__all__ = ["orchestrator", "the_domain"]  # the autouse fixtures of the web tests

ELSEWHERE = "https://elsewhere.example/mcp"


@pytest.fixture
def client(web_database: Path) -> Client:
    return Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")


@pytest.fixture(autouse=True)
def allowances(orchestrator: FakeOrchestrator) -> None:
    orchestrator.allowance_default = "3.25"
    orchestrator.allowance_most = "7.50"


def body_of(response: Any) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(response.content)
    return found


def checksum(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def test_a_code_becomes_tokens(client: Client, orchestrator: FakeOrchestrator) -> None:
    app = claude_client()
    tokens = connect(client, orchestrator, app)
    assert tokens["token_type"] == "Bearer"
    assert tokens["expires_in"] == 3600
    assert tokens["scope"] == "runs"
    assert tokens["access_token"] and tokens["refresh_token"]
    assert tokens["access_token"] != tokens["refresh_token"]


def test_the_token_answer_is_never_cached(client: Client, orchestrator: FakeOrchestrator) -> None:
    app = claude_client()
    tokens = connect(client, orchestrator, app)
    answer = refresh(client, app, tokens["refresh_token"])
    assert answer["Cache-Control"] == "no-store"


def test_a_code_works_once(client: Client, orchestrator: FakeOrchestrator) -> None:
    app = claude_client()
    connect(client, orchestrator, app)
    code = approve(client, app, CLAUDE_CALLBACK)
    assert exchange(client, app, code, CLAUDE_CALLBACK).status_code == 200
    again = exchange(client, app, code, CLAUDE_CALLBACK)
    assert (again.status_code, body_of(again)["error"]) == (400, "invalid_grant")


def test_a_code_lasts_60_seconds(client: Client, orchestrator: FakeOrchestrator) -> None:
    app = claude_client()
    connect(client, orchestrator, app)
    code = approve(client, app, CLAUDE_CALLBACK)
    grant = Grant.objects.get(code=code)
    left = (grant.expires - timezone.now()).total_seconds()
    assert 55 < left <= 60
    Grant.objects.filter(pk=grant.pk).update(expires=timezone.now() - timedelta(seconds=1))
    late = exchange(client, app, code, CLAUDE_CALLBACK)
    assert (late.status_code, body_of(late)["error"]) == (400, "invalid_grant")


def test_the_verifier_and_the_address_must_match_the_code(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    app = local_client()
    connect(client, orchestrator, app)
    wrong = exchange(client, app, approve(client, app, LOCAL_CALLBACK), LOCAL_CALLBACK, "x" * 64)
    assert (wrong.status_code, body_of(wrong)["error"]) == (400, "invalid_grant")
    moved = exchange(
        client,
        app,
        approve(client, app, LOCAL_CALLBACK),
        "http://localhost:61999/callback",
    )
    # oauthlib answers a mismatched redirect address as invalid_request, not invalid_grant.
    assert (moved.status_code, body_of(moved)["error"]) == (400, "invalid_request")
    assert (
        exchange(client, app, approve(client, app, LOCAL_CALLBACK), LOCAL_CALLBACK).status_code
        == 200
    )


def test_a_refresh_rotates_the_refresh_token(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    app = claude_client()
    first = connect(client, orchestrator, app)
    answer = refresh(client, app, first["refresh_token"])
    second = body_of(answer)
    assert answer.status_code == 200
    assert second["refresh_token"] != first["refresh_token"]
    assert second["access_token"] != first["access_token"]
    assert second["scope"] == "runs"


def test_a_refresh_token_used_twice_revokes_its_family(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    app = claude_client()
    first = connect(client, orchestrator, app)
    second = body_of(refresh(client, app, first["refresh_token"]))
    replay = refresh(client, app, first["refresh_token"])
    assert (replay.status_code, body_of(replay)["error"]) == (400, "invalid_grant")
    descended = refresh(client, app, second["refresh_token"])
    assert (descended.status_code, body_of(descended)["error"]) == (400, "invalid_grant")
    assert not AccessToken.objects.filter(token_checksum=checksum(second["access_token"])).exists()
    assert RefreshToken.objects.filter(revoked__isnull=True).count() == 0


@pytest.mark.parametrize(("days", "works"), [(29, True), (30, False)])
def test_a_refresh_token_lapses_after_30_days_unused(
    client: Client, orchestrator: FakeOrchestrator, days: int, works: bool
) -> None:
    app = claude_client()
    tokens = connect(client, orchestrator, app)
    made = timezone.now() - timedelta(days=days, minutes=1 if not works else 0)
    RefreshToken.objects.filter(revoked__isnull=True).update(created=made)
    answer = refresh(client, app, tokens["refresh_token"])
    if works:
        assert answer.status_code == 200
    else:
        assert (answer.status_code, body_of(answer)["error"]) == (400, "invalid_grant")


def test_the_database_keeps_no_token_value(client: Client, orchestrator: FakeOrchestrator) -> None:
    app = claude_client()
    first = connect(client, orchestrator, app)
    second = body_of(refresh(client, app, first["refresh_token"]))
    values = {
        first["access_token"],
        first["refresh_token"],
        second["access_token"],
        second["refresh_token"],
    }
    with connection.cursor() as cursor:
        tables = [t for t in connection.introspection.table_names() if t.startswith("oauth2_")]
        assert "oauth2_provider_accesstoken" in tables
        for table in tables:
            cursor.execute(f'SELECT * FROM "{table}"')  # noqa: S608  # a table name from the database
            for row in cursor.fetchall():
                for cell in row:
                    assert not (isinstance(cell, str) and any(value in cell for value in values))
    assert AccessToken.objects.filter(token_checksum=checksum(second["access_token"])).exists()


@pytest.mark.parametrize(
    "grant", ["password", "client_credentials", "urn:ietf:params:oauth:grant-type:jwt-bearer"]
)
def test_only_the_code_and_refresh_grants_are_served(
    client: Client, orchestrator: FakeOrchestrator, grant: str
) -> None:
    app = claude_client()
    connect(client, orchestrator, app)
    answer = post_token(
        client,
        {"grant_type": grant, "client_id": app.client_id, "username": "x", "password": "y"},
    )
    assert (answer.status_code, body_of(answer)["error"]) == (400, "unsupported_grant_type")


def test_a_token_for_another_resource_is_refused(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    app = claude_client()
    connect(client, orchestrator, app)
    code = approve(client, app, CLAUDE_CALLBACK)
    fields = {
        "grant_type": "authorization_code",
        "client_id": app.client_id,
        "code": code,
        "redirect_uri": CLAUDE_CALLBACK,
        "code_verifier": VERIFIER,
    }
    other = post_token(client, {**fields, "resource": ELSEWHERE})
    assert (other.status_code, body_of(other)["error"]) == (400, "invalid_target")
    assert other["Cache-Control"] == "no-store"
    mine = post_token(client, {**fields, "resource": "https://footfall.example/mcp"})
    assert mine.status_code == 200
    assert AccessToken.objects.get(
        token_checksum=checksum(body_of(mine)["access_token"])
    ).resource == ["https://footfall.example/mcp"]


def test_revoking_a_refresh_token_ends_it(client: Client, orchestrator: FakeOrchestrator) -> None:
    app = claude_client()
    tokens = connect(client, orchestrator, app)
    gone = client.post(
        "/oauth/revoke",
        {
            "token": tokens["refresh_token"],
            "token_type_hint": "refresh_token",
            "client_id": app.client_id,
        },
    )
    assert gone.status_code == 200
    answer = refresh(client, app, tokens["refresh_token"])
    assert (answer.status_code, body_of(answer)["error"]) == (400, "invalid_grant")


AUTHORISATION_SERVER = {
    "issuer": "https://footfall.example",
    "authorization_endpoint": "https://footfall.example/oauth/authorize",
    "token_endpoint": "https://footfall.example/oauth/token",
    "revocation_endpoint": "https://footfall.example/oauth/revoke",
    "response_types_supported": ["code"],
    "grant_types_supported": ["authorization_code", "refresh_token"],
    "token_endpoint_auth_methods_supported": ["none"],
    "revocation_endpoint_auth_methods_supported": ["none"],
    "code_challenge_methods_supported": ["S256"],
    "scopes_supported": ["runs", "read"],
    "authorization_response_iss_parameter_supported": True,
    "client_id_metadata_document_supported": True,
    "registration_endpoint": "https://footfall.example/oauth/register",
}
PROTECTED_RESOURCE = {
    "resource": "https://footfall.example/mcp",
    "authorization_servers": ["https://footfall.example"],
    "scopes_supported": ["runs", "read"],
    "bearer_methods_supported": ["header"],
    "resource_name": "Footfall",
}


def test_the_authorisation_server_metadata(client: Client) -> None:
    answer = client.get("/.well-known/oauth-authorization-server")
    assert answer.status_code == 200
    assert answer["Content-Type"].startswith("application/json")
    assert answer["Cache-Control"] == "no-store"
    assert body_of(answer) == AUTHORISATION_SERVER


def test_the_protected_resource_metadata(client: Client) -> None:
    answer = client.get("/.well-known/oauth-protected-resource/mcp")
    assert answer.status_code == 200
    assert answer["Cache-Control"] == "no-store"
    assert body_of(answer) == PROTECTED_RESOURCE


@pytest.mark.parametrize(
    "path",
    ["/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource/mcp"],
)
def test_the_documents_take_only_get(client: Client, path: str) -> None:
    assert client.post(path).status_code == 405
    assert client.delete(path).status_code == 405


def _views(patterns: list[Any]) -> list[Any]:
    found: list[Any] = []
    for pattern in patterns:
        if isinstance(pattern, URLPattern):
            found.append(pattern.callback)
        else:
            found.extend(_views(pattern.url_patterns))
    return found


def test_every_route_is_footfalls_own(client: Client) -> None:
    for view in _views(get_resolver().url_patterns):
        owner = getattr(view, "view_class", view)
        assert owner.__module__.startswith("footfall"), owner
        assert not owner.__module__.startswith("oauth2_provider")
    for path in (
        "/oauth/introspect",
        "/oauth/applications/",
        "/oauth/authorized-tokens/",
        "/oauth/userinfo",
        "/oauth/logout",
        "/.well-known/openid-configuration",
        "/oauth/.well-known/jwks.json",
    ):
        assert client.get(path).status_code == 404, path
        assert client.post(path).status_code in (403, 404), path


def test_registration_is_footfalls_own_route(client: Client) -> None:
    assert client.get("/oauth/register").status_code == 405


def test_no_secret_reaches_the_log(
    client: Client, orchestrator: FakeOrchestrator, caplog: pytest.LogCaptureFixture
) -> None:
    app = claude_client()
    with caplog.at_level(logging.DEBUG):
        connect(client, orchestrator, app)
        code = approve(client, app, CLAUDE_CALLBACK)
        tokens = body_of(exchange(client, app, code, CLAUDE_CALLBACK))
        again = body_of(refresh(client, app, tokens["refresh_token"]))
        refresh(client, app, tokens["refresh_token"])  # a replay, which revokes the family
        exchange(client, app, code, CLAUDE_CALLBACK)  # a code used twice
    for secret in (
        code,
        VERIFIER,
        tokens["access_token"],
        tokens["refresh_token"],
        again["access_token"],
        again["refresh_token"],
        checksum(tokens["access_token"]),
        checksum(tokens["refresh_token"]),
    ):
        assert secret not in caplog.text


def test_expired_tokens_go_with_expired_sessions(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    app = claude_client()
    connect(client, orchestrator, app)
    live = approve(client, app, CLAUDE_CALLBACK)
    dead = approve(client, app, CLAUDE_CALLBACK)
    Grant.objects.filter(code=dead).update(expires=timezone.now() - timedelta(seconds=5))
    assert (
        Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https").get("/signin/github").status_code
        == 302
    )
    assert Grant.objects.filter(code=live).exists()
    assert not Grant.objects.filter(code=dead).exists()


def test_the_local_client_is_not_confused_with_the_hosted_one(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    hosted, local = claude_client(), local_client()
    connect(client, orchestrator, hosted)
    code = approve(client, hosted, CLAUDE_CALLBACK)
    stolen = exchange(client, local, code, CLAUDE_CALLBACK)
    assert (stolen.status_code, body_of(stolen)["error"]) in {
        (400, "invalid_grant"),
        (401, "invalid_client"),
    }
    assert Application.objects.count() == 2


def refuse_octocat(orchestrator: FakeOrchestrator) -> None:
    orchestrator.people[OCTOCAT] = replace(orchestrator.people[OCTOCAT], allowed=False)


def nothing_is_left() -> bool:
    return not (
        AccessToken.objects.exists() or RefreshToken.objects.exists() or Grant.objects.exists()
    )


def test_a_refused_person_cannot_refresh(client: Client, orchestrator: FakeOrchestrator) -> None:
    app = claude_client()
    tokens = connect(client, orchestrator, app)
    refuse_octocat(orchestrator)
    answer = refresh(client, app, tokens["refresh_token"])
    assert (answer.status_code, body_of(answer)["error"]) == (400, "invalid_grant")
    assert nothing_is_left()
    assert ClientApproval.objects.count() == 1


def test_a_refused_person_cannot_swap_a_code(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    app = claude_client()
    connect(client, orchestrator, app)
    code = approve(client, app, CLAUDE_CALLBACK)
    refuse_octocat(orchestrator)
    answer = exchange(client, app, code, CLAUDE_CALLBACK)
    assert (answer.status_code, body_of(answer)["error"]) == (400, "invalid_grant")
    assert nothing_is_left()


def test_a_token_and_a_code_made_before_a_refusal_are_void_when_the_person_returns(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    app = claude_client()
    tokens = connect(client, orchestrator, app)
    code = approve(client, app, CLAUDE_CALLBACK)
    later = (timezone.now() + timedelta(minutes=1)).isoformat()
    orchestrator.people[OCTOCAT] = replace(orchestrator.people[OCTOCAT], void_before=later)
    assert exchange(client, app, code, CLAUDE_CALLBACK).status_code == 400
    assert refresh(client, app, tokens["refresh_token"]).status_code == 400


def test_a_refused_person_loses_their_oauth_tokens_on_their_next_page(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    connect(client, orchestrator, claude_client())
    refuse_octocat(orchestrator)
    assert client.get("/runs").status_code == 302
    assert nothing_is_left()


def test_a_refused_sign_in_deletes_their_oauth_tokens(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    connect(client, orchestrator, claude_client())
    orchestrator.sign_ins["no"] = SignIn(OCTOCAT, "octocat", False, False, "You left the team.")
    state = start_sign_in(client)
    answer = client.get("/signin/callback", {"code": "no", "state": state})
    assert answer.status_code == 403
    assert nothing_is_left()
