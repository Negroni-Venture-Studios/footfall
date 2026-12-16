"""How clients connect: the library's fetch through the orchestrator, the allow list, and the
checks that follow it."""

import asyncio
import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.cimd import CIMDError
from oauth2_provider.models import Application
from oauth2_provider.settings import oauth2_settings

from footfall.orchestrator.client import ClientDocument, OrchestratorError, OrchestratorRefused
from footfall.orchestrator.client_documents import BUSY_DOCUMENT
from footfall.web import clients
from footfall.web.clients import ListedHosts, OrchestratorFetcher
from tests.oauth_flows import (
    CLAUDE_CALLBACK,
    CLAUDE_DOCUMENT,
    Unseen,
    asked,
    claude_client,
    connect,
    refresh,
)
from tests.test_web import DOMAIN, orchestrator, sign_in, the_domain
from tests.test_web_endpoint import list_apps
from tests.web_fakes import FakeOrchestrator

__all__ = ["orchestrator", "the_domain"]  # the autouse fixtures of the web tests

AUTHORIZE = "/oauth/authorize"
REFUSED_PAGE = (
    "An admin has listed the apps that may connect to this Footfall. This app is not on the list."
)


@pytest.fixture(autouse=True)
def fresh_cache() -> Iterator[None]:
    """The library keeps its backoff after a failed fetch in Django's cache."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def client(web_database: Path) -> Client:
    return Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")


@pytest.fixture
def claude(orchestrator: FakeOrchestrator) -> FakeOrchestrator:
    """An orchestrator that fetches Claude's document, with an allowance of $3.25."""
    orchestrator.allowance_default = "3.25"
    orchestrator.documents[CLAUDE_DOCUMENT] = ClientDocument("Claude", (CLAUDE_CALLBACK,), 3600)
    return orchestrator


def fetched(orchestrator: FakeOrchestrator) -> list[dict[str, object]]:
    return [fields for name, fields in orchestrator.calls if name == "client_document"]


def test_the_library_fetches_through_the_orchestrator() -> None:
    assert oauth2_settings.CIMD_ENABLED is True
    assert oauth2_settings.CIMD_METADATA_FETCHER is OrchestratorFetcher
    assert list(oauth2_settings.CIMD_REGISTRATION_PERMISSION_CLASSES) == [ListedHosts]
    assert oauth2_settings.DCR_ENABLED is False


def test_a_first_request_fetches_the_document_once(
    client: Client, claude: FakeOrchestrator
) -> None:
    sign_in(client, claude)
    shown = client.get(AUTHORIZE, asked(Unseen(CLAUDE_DOCUMENT), CLAUDE_CALLBACK))
    body = shown.content.decode()
    assert shown.status_code == 200
    assert 'Connect <span class="mono">claude.ai</span> to Footfall' in body
    assert "It calls itself Claude." in body
    assert fetched(claude) == [{"url": CLAUDE_DOCUMENT}]
    stored = Application.objects.get(client_id=CLAUDE_DOCUMENT)
    assert stored.client_type == Application.CLIENT_PUBLIC
    assert stored.registration_source == Application.RegistrationSource.CIMD
    assert (stored.name, stored.redirect_uris) == ("Claude", CLAUDE_CALLBACK)


def test_a_document_is_fetched_again_once_its_lifetime_has_passed(
    client: Client, claude: FakeOrchestrator
) -> None:
    sign_in(client, claude)
    query = asked(Unseen(CLAUDE_DOCUMENT), CLAUDE_CALLBACK)
    client.get(AUTHORIZE, query)
    client.get(AUTHORIZE, query)
    assert len(fetched(claude)) == 1
    Application.objects.update(cimd_expires_at=timezone.now() - timedelta(seconds=1))
    claude.documents[CLAUDE_DOCUMENT] = ClientDocument("Claude Two", (CLAUDE_CALLBACK,), 7200)
    body = client.get(AUTHORIZE, query).content.decode()
    assert "It calls itself Claude Two." in body
    assert len(fetched(claude)) == 2


def test_a_refused_document_leaves_an_unknown_client(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    shown = client.get(AUTHORIZE, asked(Unseen(CLAUDE_DOCUMENT), CLAUDE_CALLBACK))
    assert shown.status_code == 400
    assert "Footfall cannot check where this app wants to return." in shown.content.decode()
    assert not Application.objects.exists()


def test_a_client_off_the_list_is_told_so_and_nothing_is_fetched(
    client: Client, claude: FakeOrchestrator
) -> None:
    sign_in(client, claude)
    claude.allowed = ("zed.example",)
    by_hand = claude_client()
    for app in (Unseen(CLAUDE_DOCUMENT), by_hand):
        query = asked(app, CLAUDE_CALLBACK)
        for answer in (
            client.get(AUTHORIZE, query),
            client.post(AUTHORIZE, {**query, "scope": "runs", "allow": "yes"}),
        ):
            assert answer.status_code == 403
            assert answer["Cache-Control"] == "no-store"
            assert REFUSED_PAGE in answer.content.decode()
    assert fetched(claude) == []
    assert Application.objects.count() == 1


def test_the_permission_check_refuses_when_the_orchestrator_does_not_answer(
    claude: FakeOrchestrator,
) -> None:
    claude.down = True
    assert ListedHosts().has_permission(None, CLAUDE_DOCUMENT) is False
    claude.down = False
    assert ListedHosts().has_permission(None, CLAUDE_DOCUMENT) is True
    claude.allowed = ("claude.ai",)
    assert ListedHosts().has_permission(None, CLAUDE_DOCUMENT) is True
    claude.allowed = ("zed.example",)
    assert ListedHosts().has_permission(None, CLAUDE_DOCUMENT) is False


def test_a_consent_page_without_the_orchestrator_is_unavailable(
    client: Client, claude: FakeOrchestrator
) -> None:
    claude.down = True
    shown = client.get(AUTHORIZE, asked(Unseen(CLAUDE_DOCUMENT), CLAUDE_CALLBACK))
    assert shown.status_code == 503
    assert fetched(claude) == []


def test_the_list_stops_clients_already_connected_and_clearing_it_lets_them_back(
    client: Client, claude: FakeOrchestrator
) -> None:
    by_hand = claude_client()
    hand = connect(client, claude, by_hand)
    listed = connect(client, claude, Unseen(CLAUDE_DOCUMENT))
    claude.allowed = ("claude.ai",)

    assert list_apps(client, hand["access_token"]).status_code == 401
    assert refresh(client, by_hand, hand["refresh_token"]).status_code == 400
    assert json.loads(refresh(client, by_hand, hand["refresh_token"]).content)["error"] == (
        "invalid_grant"
    )
    assert client.get(AUTHORIZE, asked(by_hand, CLAUDE_CALLBACK)).status_code == 403

    assert list_apps(client, listed["access_token"]).json()["result"]["isError"] is False
    assert refresh(client, Unseen(CLAUDE_DOCUMENT), listed["refresh_token"]).status_code == 200

    claude.allowed = ()
    assert list_apps(client, hand["access_token"]).json()["result"]["isError"] is False


def test_the_fetcher_raises_only_the_librarys_error_with_fixed_words(
    claude: FakeOrchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    messages = set()
    claude.documents.clear()
    with pytest.raises(CIMDError) as refused:
        OrchestratorFetcher().fetch(CLAUDE_DOCUMENT)
    messages.add(str(refused.value))
    assert refused.value.__cause__ is None
    claude.down = True
    with pytest.raises(CIMDError) as down:
        OrchestratorFetcher().fetch(CLAUDE_DOCUMENT)
    messages.add(str(down.value))
    claude.down = False

    async def slow(url: str) -> ClientDocument:
        await asyncio.sleep(1)
        raise OrchestratorError("never")

    monkeypatch.setattr(claude, "client_document", slow)
    monkeypatch.setattr(clients, "FETCH_WAIT", 0.05)
    with pytest.raises(CIMDError) as late:
        OrchestratorFetcher().fetch(CLAUDE_DOCUMENT)
    assert str(late.value) == str(down.value)
    assert messages == {
        "The orchestrator refused the client's metadata document.",
        "The orchestrator did not answer about the client's metadata document.",
    }


def test_a_refusal_for_capacity_leaves_the_client_able_to_connect_once_the_slot_frees(
    client: Client, claude: FakeOrchestrator
) -> None:
    sign_in(client, claude)
    query = asked(Unseen(CLAUDE_DOCUMENT), CLAUDE_CALLBACK)
    real = claude.documents.pop(CLAUDE_DOCUMENT)
    busy = BUSY_DOCUMENT

    async def full(url: str) -> ClientDocument:
        claude.calls.append(("client_document", {"url": url}))
        raise OrchestratorRefused(busy)

    freed = claude.client_document
    claude.client_document = full  # type: ignore[method-assign]
    assert client.get(AUTHORIZE, query).status_code == 400
    assert not Application.objects.exists()
    # The library would back the client off for a minute after any failed fetch. A refusal for
    # capacity says nothing of the client, so the next request fetches at once.
    claude.client_document = freed  # type: ignore[method-assign]
    claude.documents[CLAUDE_DOCUMENT] = real
    assert client.get(AUTHORIZE, query).status_code == 200
    assert Application.objects.get().client_id == CLAUDE_DOCUMENT


def test_an_ordinary_refusal_still_backs_the_client_off(
    client: Client, claude: FakeOrchestrator
) -> None:
    sign_in(client, claude)
    query = asked(Unseen(CLAUDE_DOCUMENT), CLAUDE_CALLBACK)
    real = claude.documents.pop(CLAUDE_DOCUMENT)
    assert client.get(AUTHORIZE, query).status_code == 400
    claude.documents[CLAUDE_DOCUMENT] = real
    assert client.get(AUTHORIZE, query).status_code == 400
    assert len(fetched(claude)) == 1


def test_the_fetcher_gives_the_library_only_what_was_checked(claude: FakeOrchestrator) -> None:
    found, lifetime = OrchestratorFetcher().fetch(CLAUDE_DOCUMENT)
    assert found == {
        "client_id": CLAUDE_DOCUMENT,
        "client_name": "Claude",
        "redirect_uris": [CLAUDE_CALLBACK],
        "grant_types": ["authorization_code"],
        "token_endpoint_auth_method": "none",
    }
    assert lifetime == 3600
