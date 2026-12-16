"""The steps of an OAuth connection, which the consent, token, and endpoint tests share. Every
value is made up: the clients are rows a test makes, and the verifier is not a secret."""

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from django.test import Client
from oauth2_provider.models import Application

from footfall.web.app import challenge as pkce_challenge
from tests.test_web import OCTOCAT, sign_in
from tests.web_fakes import FakeOrchestrator

CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
LOCAL_CALLBACK = "http://localhost:54321/callback"
VERIFIER = "footfall-test-verifier-" + "k" * 41  # 64 characters
STATE = "state-for-the-test"
CLAUDE_DOCUMENT = "https://claude.ai/oauth/footfall-test-client-metadata"
CLAUDE_CODE_DOCUMENT = "https://claude.ai/oauth/claude-code-client-metadata"
CLAUDE_ID = "claude-test-client"
LOCAL_ID = "local-test-client"


@dataclass(frozen=True)
class Unseen:
    """A client Footfall has not stored yet, which the request names by its `client_id`."""

    client_id: str


def challenge(verifier: str) -> str:
    """The S256 challenge for `verifier`."""
    return pkce_challenge(verifier)


def claude_client() -> Application:
    """A public client that calls itself Claude and returns to claude.ai."""
    return Application.objects.create(
        client_id=CLAUDE_ID,
        name="Claude",
        client_type=Application.CLIENT_PUBLIC,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
        redirect_uris=CLAUDE_CALLBACK,
    )


def local_client() -> Application:
    """A public client that calls itself Claude Code and returns to this computer, which has
    registered `localhost` with no port."""
    return Application.objects.create(
        client_id=LOCAL_ID,
        name="Claude Code",
        client_type=Application.CLIENT_PUBLIC,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
        redirect_uris="http://localhost/callback",
    )


def asked(app: Application | Unseen, redirect_uri: str, **extra: str) -> dict[str, str]:
    """The query of an authorisation request from `app`, with `extra` replacing or adding to it.
    A value of an empty string leaves the parameter out."""
    query = {
        "response_type": "code",
        "client_id": app.client_id,
        "redirect_uri": redirect_uri,
        "state": STATE,
        "scope": "runs",
        "code_challenge": challenge(VERIFIER),
        "code_challenge_method": "S256",
        "resource": "https://footfall.example/mcp",
    }
    query.update(extra)
    return {name: value for name, value in query.items() if value != ""}


def approve(
    client: Client,
    app: Application | Unseen,
    redirect_uri: str,
    *,
    scope: str = "runs",
    repositories: Sequence[str] = (),
    allowance: str = "",
) -> str:
    """Ask for authorisation as the signed-in person, approve it on the consent page, and
    return the code the client is sent back with."""
    query = asked(app, redirect_uri)
    shown = client.get("/oauth/authorize", query)
    assert shown.status_code == 200
    form = {
        **query,
        "scope": scope,
        "repositories": list(repositories),
        "allowance": allowance,
        "allow": "yes",
    }
    answer = client.post("/oauth/authorize", form)
    assert answer.status_code == 302, answer.content
    found = parse_qs(urlparse(answer["Location"]).query)
    return found["code"][0]


def exchange(
    client: Client,
    app: Application | Unseen,
    code: str,
    redirect_uri: str,
    verifier: str = VERIFIER,
) -> Any:
    """Swap a code for tokens at the token endpoint, as a public client does."""
    return post_token(
        client,
        {
            "grant_type": "authorization_code",
            "client_id": app.client_id,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )


def refresh(client: Client, app: Application | Unseen, refresh_token: str) -> Any:
    """Swap a refresh token for new tokens."""
    return post_token(
        client,
        {"grant_type": "refresh_token", "client_id": app.client_id, "refresh_token": refresh_token},
    )


def post_token(client: Client, fields: dict[str, str]) -> Any:
    """A form-encoded post to the token endpoint, as every client sends one."""
    return client.post(
        "/oauth/token", urlencode(fields), content_type="application/x-www-form-urlencoded"
    )


def connect(
    client: Client,
    orchestrator: FakeOrchestrator,
    app: Application | Unseen,
    redirect_uri: str | None = None,
) -> dict[str, Any]:
    """Sign octocat in, approve `app` for start and read, and return the token response.
    Octocat can read two repositories, and the allowance is the fake's default."""
    sign_in(client, orchestrator)
    orchestrator.people[OCTOCAT] = replace(
        orchestrator.people[OCTOCAT], repositories=["acme/api", "acme/shop"]
    )
    uri = redirect_uri or (LOCAL_CALLBACK if app.client_id == LOCAL_ID else CLAUDE_CALLBACK)
    code = approve(client, app, uri)
    answer = exchange(client, app, code, uri)
    assert answer.status_code == 200, answer.content
    tokens: dict[str, Any] = json.loads(answer.content)
    return tokens
