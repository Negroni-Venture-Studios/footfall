"""How clients connect: the library's fetch through the orchestrator, the allow list, and the
checks that follow it."""

import asyncio
import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.cimd import CIMDError
from oauth2_provider.models import AccessToken, Application, Grant, RefreshToken
from oauth2_provider.settings import oauth2_settings

from footfall.orchestrator.client import ClientDocument, OrchestratorError, OrchestratorRefused
from footfall.orchestrator.client_documents import BUSY_DOCUMENT
from footfall.token_value import new_value
from footfall.web import clients
from footfall.web.clients import ListedHosts, OrchestratorFetcher
from footfall.web.models import ClientApproval
from footfall.web.people.models import Person
from tests.oauth_flows import (
    CLAUDE_CALLBACK,
    CLAUDE_DOCUMENT,
    Unseen,
    asked,
    claude_client,
    connect,
    refresh,
)
from tests.test_web import DOMAIN, OCTOCAT, orchestrator, sign_in, the_domain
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


@pytest.fixture(autouse=True)
def fresh_registrations() -> Iterator[None]:
    """Each test gets a window of its own."""
    clients.registrations.cache_clear()
    clients.first_sights.cache_clear()
    yield
    clients.registrations.cache_clear()
    clients.first_sights.cache_clear()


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


# ---------------------------------------------------------------- registration

ZED = "https://zed.example/cb"
FIRST, SECOND = "198.51.100.7", "198.51.100.8"


def registration(**fields: object) -> dict[str, object]:
    return {
        "client_name": "Zed",
        "redirect_uris": [ZED],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": "runs admin",
        **fields,
    }


def register(client: Client, body: object, address: str = FIRST) -> Any:
    data = body if isinstance(body, bytes | str) else json.dumps(body)
    return client.post(
        "/oauth/register", data=data, content_type="application/json", REMOTE_ADDR=address
    )


def test_a_client_registers_itself(client: Client, orchestrator: FakeOrchestrator) -> None:
    answer = register(client, registration())
    body = json.loads(answer.content)
    assert answer.status_code == 201
    assert answer["Cache-Control"] == "no-store"
    issued = body.pop("client_id_issued_at")
    assert isinstance(issued, int)
    stored = Application.objects.get()
    assert body == {
        "client_id": stored.client_id,
        "client_name": "Zed",
        "redirect_uris": [ZED],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    assert stored.client_type == Application.CLIENT_PUBLIC
    assert stored.registration_source == Application.RegistrationSource.DCR
    assert stored.user is None
    assert (stored.name, stored.redirect_uris) == ("Zed", ZED)
    assert not AccessToken.objects.exists()


def test_a_registered_client_connects(client: Client, orchestrator: FakeOrchestrator) -> None:
    registered = json.loads(register(client, registration()).content)["client_id"]
    tokens = connect(client, orchestrator, Unseen(registered), redirect_uri=ZED)
    assert tokens["access_token"]


def test_a_registration_with_no_method_is_public(client: Client) -> None:
    fields = registration()
    del fields["token_endpoint_auth_method"]
    answer = register(client, fields)
    assert answer.status_code == 201
    assert json.loads(answer.content)["token_endpoint_auth_method"] == "none"


@pytest.mark.parametrize("method", ["client_secret_basic", "client_secret_post", "private_key_jwt"])
def test_a_registration_that_wants_a_secret_is_refused(client: Client, method: str) -> None:
    answer = register(client, registration(token_endpoint_auth_method=method))
    assert answer.status_code == 400
    assert json.loads(answer.content)["error"] == "invalid_client_metadata"
    assert not Application.objects.exists()


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"redirect_uris": ["https://zed.example;script-src/cb"]}, "invalid_redirect_uri"),
        ({"grant_types": ["client_credentials"]}, "invalid_client_metadata"),
        ({"grant_types": ["implicit"]}, "invalid_client_metadata"),
        (
            {"grant_types": ["authorization_code", "urn:ietf:params:oauth:grant-type:jwt-bearer"]},
            "invalid_client_metadata",
        ),
        ({"response_types": ["token"]}, "invalid_client_metadata"),
    ],
)
def test_a_registration_outside_the_rules_is_refused(
    client: Client, fields: dict[str, object], error: str
) -> None:
    answer = register(client, registration(**fields))
    assert answer.status_code == 400
    assert json.loads(answer.content)["error"] == error
    assert "script-src" not in answer.content.decode()
    assert not Application.objects.exists()


def test_a_body_that_is_not_a_json_object_is_refused(client: Client) -> None:
    form = client.post("/oauth/register", {"redirect_uris": ZED}, REMOTE_ADDR=FIRST)
    assert form.status_code == 400
    for body in ("[]", "not json at all", "[" * 5000 + "]" * 5000):
        answer = register(client, body)
        assert answer.status_code == 400
        assert json.loads(answer.content)["error"] == "invalid_client_metadata"
    big = register(client, json.dumps(registration(client_name="n" * 16400)))
    assert big.status_code == 413
    assert not Application.objects.exists()


def test_the_eleventh_registration_in_an_hour_gets_429(client: Client) -> None:
    for _ in range(10):
        assert register(client, registration()).status_code == 201
    answer = register(client, registration())
    assert answer.status_code == 429
    assert 3590 <= int(answer["Retry-After"]) <= 3600
    assert json.loads(answer.content)["error_description"] == (
        "This address has registered 10 clients in the last hour. Try again later."
    )
    assert Application.objects.count() == 10
    assert register(client, registration(), SECOND).status_code == 201


def test_the_window_admits_an_address_again_after_an_hour() -> None:
    now = [0.0]
    window = clients.Window(10, 3600, clock=lambda: now[0])
    assert [window.admit(FIRST) for _ in range(10)] == [0] * 10
    assert window.admit(FIRST) == 3600
    now[0] = 3599
    assert window.admit(FIRST) == 1
    now[0] = 3600
    assert window.admit(FIRST) == 0


def test_an_ipv6_address_counts_by_its_64_and_an_ipv4_address_by_itself() -> None:
    window = clients.Window(10, 3600, clock=lambda: 0.0)
    rotating = [f"2001:db8:0:1::{n:x}" for n in range(1, 12)]
    assert [window.admit(address) for address in rotating[:10]] == [0] * 10
    assert window.admit(rotating[10]) == 3600
    assert window.admit("2001:db8:0:1:ffff:ffff:ffff:ffff") == 3600
    assert window.admit("2001:db8:0:2::1") == 0  # another /64
    assert [window.admit("203.0.113.9") for _ in range(10)] == [0] * 10
    assert window.admit("203.0.113.9") == 3600
    assert window.admit("203.0.113.10") == 0  # an IPv4 address is not a /24
    assert window.admit("::ffff:203.0.113.9") == 3600  # an IPv4 address written in IPv6


def test_nothing_limits_registrations_overall_beyond_the_address_and_the_cap() -> None:
    window = clients.Window(10, 3600, clock=lambda: 0.0)
    assert [window.admit(f"203.0.113.{n}") for n in range(150)] == [0.0] * 150
    assert not hasattr(clients, "OVERALL_AN_HOUR")


def test_a_full_table_refuses_new_addresses_and_never_resets_a_live_count() -> None:
    now = [0.0]
    window = clients.Window(1, 3600, addresses_most=2, clock=lambda: now[0])
    assert window.admit("203.0.113.1") == 0
    now[0] = 10
    assert window.admit("203.0.113.2") == 0
    # The table holds two live entries, so a third address waits for the first to expire.
    assert window.admit("203.0.113.3") == 3590
    assert window.admit("203.0.113.1") == 3590  # its count was not reset by the attempt
    now[0] = 3600
    assert window.admit("203.0.113.3") == 0  # the first entry has expired and made room
    assert window.admit("203.0.113.2") > 0  # the second is still inside its hour


def test_many_addresses_may_each_register_up_to_the_cap(client: Client) -> None:
    for n in range(120):
        assert register(client, registration(), f"203.0.113.{n}").status_code == 201


def test_registered_clients_nobody_has_approved_are_capped(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert clients.UNAPPROVED_MOST == 1000
    monkeypatch.setattr(clients, "UNAPPROVED_MOST", 3)
    for n in range(3):
        assert register(client, registration(), f"203.0.113.{n}").status_code == 201
    answer = register(client, registration(), "203.0.113.50")
    assert answer.status_code == 429
    assert answer["Retry-After"] == "3600"
    assert Application.objects.count() == 3
    # An approved client no longer counts against the cap.
    first = Application.objects.order_by("created").first()
    assert first is not None
    holder, _ = Person.objects.get_or_create(github_id=OCTOCAT, defaults={"login": "octocat"})
    ClientApproval.objects.create(
        person=holder, application=first, scope="runs", approved_at=timezone.now()
    )
    assert register(client, registration(), "203.0.113.51").status_code == 201


def test_an_unapproved_registration_older_than_24_hours_no_longer_counts_to_the_cap(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clients, "UNAPPROVED_MOST", 2)
    for n in range(2):
        assert register(client, registration(), f"203.0.113.{n}").status_code == 201
    assert register(client, registration(), "203.0.113.50").status_code == 429
    old = Application.objects.order_by("created").first()
    assert old is not None
    Application.objects.filter(pk=old.pk).update(created=timezone.now() - timedelta(hours=25))
    assert register(client, registration(), "203.0.113.51").status_code == 201
    assert register(client, registration(), "203.0.113.52").status_code == 429


def test_registration_is_closed_while_settings_lists_clients(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.allowed = ("claude.ai",)
    answer = register(client, registration())
    assert answer.status_code == 403
    assert json.loads(answer.content) == {
        "error": "access_denied",
        "error_description": (
            "An admin has listed the clients that may connect to this Footfall, "
            "so clients cannot register themselves."
        ),
    }
    assert not Application.objects.exists()
    orchestrator.allowed = ()
    for _ in range(10):
        assert register(client, registration()).status_code == 201


def test_registration_takes_only_post(client: Client) -> None:
    assert client.get("/oauth/register").status_code == 405


def test_no_registration_reaches_the_log(client: Client, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        register(client, registration(client_name="zed-marker-31"))
        register(client, registration(client_name="zed-marker-31", redirect_uris=["x"]))
    assert "zed-marker-31" not in caplog.text


# ---------------------------------------------------------------- the sweep

DAY = timedelta(days=1)


def made_at(app: Application, when: Any) -> Application:
    """`app`, as if it had been made at `when`."""
    Application.objects.filter(pk=app.pk).update(created=when)
    app.refresh_from_db()
    return app


def a_registered_client(
    now: Any, *, age: timedelta, source: str = "dcr", name: str = "Zed"
) -> Application:
    return made_at(
        Application.objects.create(
            client_id=f"{name}-{source}-{age.total_seconds():.0f}",
            name=name,
            client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris=ZED,
            registration_source=source,
        ),
        now - age,
    )


def approved_by_octocat(app: Application, *, approved: Any, used: Any = None) -> ClientApproval:
    holder, _ = Person.objects.get_or_create(github_id=OCTOCAT, defaults={"login": "octocat"})
    return ClientApproval.objects.create(
        person=holder,
        application=app,
        scope="runs",
        approved_at=approved,
        last_used_at=used,
    )


def a_refresh_token(app: Application, when: Any) -> RefreshToken:
    holder, _ = Person.objects.get_or_create(github_id=OCTOCAT, defaults={"login": "octocat"})
    access = AccessToken.objects.create(
        user=holder,
        token=new_value(),
        application=app,
        expires=timezone.now() + timedelta(hours=1),
        scope="runs",
        resource=["https://footfall.example/mcp"],
    )
    refresh_token = RefreshToken.objects.create(
        user=holder, token=new_value(), application=app, access_token=access
    )
    RefreshToken.objects.filter(pk=refresh_token.pk).update(created=when)
    AccessToken.objects.filter(pk=access.pk).update(created=when)
    return refresh_token


@pytest.fixture
def now(web_database: Path) -> Any:
    return timezone.now()


def test_a_client_unused_for_30_days_goes_with_what_it_holds(now: Any) -> None:
    old = a_registered_client(now, age=31 * DAY)
    approved_by_octocat(old, approved=now - 31 * DAY, used=now - 31 * DAY)
    a_refresh_token(old, now - 31 * DAY)
    assert clients.sweep(now) == 1
    assert not Application.objects.exists()
    assert not ClientApproval.objects.exists()
    assert not RefreshToken.objects.exists()
    assert not AccessToken.objects.exists()


@pytest.mark.parametrize(
    "activity",
    ["access token", "refresh token", "code", "approval given", "approval used"],
)
def test_a_client_used_within_30_days_stays(now: Any, activity: str) -> None:
    old = a_registered_client(now, age=31 * DAY)
    recent = now - 29 * DAY
    long_ago = now - 31 * DAY
    approved_by_octocat(
        old,
        approved=recent if activity == "approval given" else long_ago,
        used=recent if activity == "approval used" else long_ago,
    )
    if activity in ("access token", "refresh token"):
        token = a_refresh_token(old, long_ago)
        if activity == "access token":
            AccessToken.objects.update(created=recent)
        else:
            RefreshToken.objects.filter(pk=token.pk).update(created=recent)
    if activity == "code":
        holder = Person.objects.get(github_id=OCTOCAT)
        code = Grant.objects.create(
            user=holder,
            code=new_value(),
            application=old,
            expires=now + timedelta(minutes=1),
            redirect_uri=ZED,
            scope="runs",
        )
        Grant.objects.filter(pk=code.pk).update(created=recent)
    assert clients.sweep(now) == 0
    assert Application.objects.filter(pk=old.pk).exists()


def test_an_approved_registration_stays_for_30_days(now: Any) -> None:
    new = a_registered_client(now, age=29 * DAY)
    approved_by_octocat(new, approved=now - 29 * DAY)
    old = a_registered_client(now, age=31 * DAY, name="Zed Two")
    approved_by_octocat(old, approved=now - 31 * DAY)
    assert clients.sweep(now) == 1
    assert list(Application.objects.all()) == [new]


def test_a_registration_nobody_approved_goes_after_24_hours(now: Any) -> None:
    fresh = a_registered_client(now, age=23 * DAY // 24)
    stale = a_registered_client(now, age=25 * DAY // 24, name="Zed Two")
    kept = a_registered_client(now, age=25 * DAY // 24, name="Zed Three")
    approved_by_octocat(kept, approved=now - DAY // 2)
    assert clients.sweep(now) == 1
    assert set(Application.objects.all()) == {fresh, kept}
    assert not Application.objects.filter(pk=stale.pk).exists()


def test_a_fetched_client_unused_for_30_days_goes_and_is_fetched_again(
    client: Client, claude: FakeOrchestrator, now: Any
) -> None:
    sign_in(client, claude)
    query = asked(Unseen(CLAUDE_DOCUMENT), CLAUDE_CALLBACK)
    client.get(AUTHORIZE, query)
    made_at(Application.objects.get(), now - 31 * DAY)
    assert clients.sweep(now) == 1
    assert not Application.objects.exists()
    client.get(AUTHORIZE, query)
    assert len(fetched(claude)) == 2


def test_a_fetched_client_nobody_approved_goes_after_24_hours(now: Any) -> None:
    fresh = a_registered_client(now, age=23 * DAY // 24, source="cimd", name="Fresh")
    stale = a_registered_client(now, age=25 * DAY // 24, source="cimd", name="Stale")
    kept = a_registered_client(now, age=5 * DAY, source="cimd", name="Kept")
    approved_by_octocat(kept, approved=now - DAY, used=now - DAY)
    assert clients.sweep(now) == 1
    assert set(Application.objects.all()) == {fresh, kept}
    assert not Application.objects.filter(pk=stale.pk).exists()


def test_a_client_made_by_hand_is_never_swept(now: Any) -> None:
    by_hand = made_at(claude_client(), now - 400 * DAY)
    assert clients.sweep(now) == 0
    assert Application.objects.filter(pk=by_hand.pk).exists()


def test_the_sweep_deletes_expired_codes(now: Any) -> None:
    holder, _ = Person.objects.get_or_create(github_id=OCTOCAT, defaults={"login": "octocat"})
    app = claude_client()
    for expires, name in (
        (now - timedelta(minutes=5), "gone"),
        (now + timedelta(minutes=5), "live"),
    ):
        Grant.objects.create(
            user=holder,
            code=name,
            application=app,
            expires=expires,
            redirect_uri=CLAUDE_CALLBACK,
            scope="runs",
        )
    clients.sweep(now)
    assert list(Grant.objects.values_list("code", flat=True)) == ["live"]


# ---------------------------------------------------------------- first sight

TOKEN_FORM = {
    "grant_type": "authorization_code",
    "code": "nothing",
    "redirect_uri": CLAUDE_CALLBACK,
    "code_verifier": "a" * 43,
}


def a_document_at(orchestrator: FakeOrchestrator, n: int) -> str:
    url = f"https://claude.ai/oauth/probe-{n}"
    orchestrator.documents[url] = ClientDocument("Probe", (CLAUDE_CALLBACK,), 3600)
    return url


def test_the_token_endpoint_never_fetches_a_client(
    client: Client, claude: FakeOrchestrator
) -> None:
    for n in range(5):
        url = a_document_at(claude, n)
        answer = client.post("/oauth/token", {**TOKEN_FORM, "client_id": url})
        assert json.loads(answer.content)["error"] == "invalid_client"
        revoked = client.post("/oauth/revoke", {"client_id": url, "token": "nothing"})
        assert revoked.status_code in (200, 400, 401)
    assert not Application.objects.exists()
    assert fetched(claude) == []


def test_an_unauthenticated_request_for_a_new_client_fetches_nothing(
    client: Client, claude: FakeOrchestrator
) -> None:
    url = a_document_at(claude, 0)
    answer = client.get(AUTHORIZE, asked(Unseen(url), CLAUDE_CALLBACK))
    assert (answer.status_code, answer["Location"]) == (302, "/signin")
    assert fetched(claude) == []
    assert not Application.objects.exists()


def test_the_11th_first_sight_by_one_person_in_an_hour_is_refused(
    client: Client, claude: FakeOrchestrator
) -> None:
    sign_in(client, claude)
    for n in range(10):
        url = a_document_at(claude, n)
        shown = client.get(AUTHORIZE, asked(Unseen(url), CLAUDE_CALLBACK), REMOTE_ADDR=FIRST)
        assert shown.status_code == 200
    url = a_document_at(claude, 10)
    # Another address does not help the person.
    refused = client.get(AUTHORIZE, asked(Unseen(url), CLAUDE_CALLBACK), REMOTE_ADDR=SECOND)
    assert refused.status_code == 429
    assert 3590 <= int(refused["Retry-After"]) <= 3600
    page = refused.content.decode()
    assert "You have connected 10 new apps in the last hour. Try again later." in page
    assert "cannot check where" not in page
    assert Application.objects.count() == 10
    assert len(fetched(claude)) == 10
    again = a_document_at(claude, 3)
    seen = client.get(AUTHORIZE, asked(Unseen(again), CLAUDE_CALLBACK), REMOTE_ADDR=FIRST)
    assert seen.status_code == 200  # a client already stored is not a first sight


def test_registrations_and_first_sights_share_nothing(
    client: Client, claude: FakeOrchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clients, "UNAPPROVED_MOST", 2)
    sign_in(client, claude)
    assert register(client, registration(), "203.0.113.1").status_code == 201
    assert register(client, registration(), "203.0.113.2").status_code == 201
    assert register(client, registration(), "203.0.113.3").status_code == 429
    # A full cap of registrations does not stop a signed-in person's first sight.
    for n in range(3):
        url = a_document_at(claude, n)
        shown = client.get(
            AUTHORIZE, asked(Unseen(url), CLAUDE_CALLBACK), REMOTE_ADDR="203.0.113.4"
        )
        assert shown.status_code == 200
    # Nor do fetched clients count against the cap of registrations, or its address's window.
    Application.objects.filter(registration_source="dcr").delete()
    assert register(client, registration(), "203.0.113.4").status_code == 201
