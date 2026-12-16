"""How clients connect: the fetcher the OAuth library calls for a metadata document, and the
allow list's checks.

The web process stays off the internet, so a document is fetched by the orchestrator, which
answers a name, redirect addresses, and a lifetime, and nothing else. Settings may list the
hosts clients may connect from. The list applies on the consent page, at each code swap and
refresh, on each call to `/mcp`, and before a first fetch (see `footfall.web.oauth`). This
module never imports `footfall.web.oauth`, which imports it. Nothing here logs a document.
"""

import asyncio
import hashlib
from collections.abc import Collection
from typing import Any, Final
from urllib.parse import urlsplit

from asgiref.sync import async_to_sync
from django.core.cache import cache
from oauth2_provider.cimd import BACKOFF_CACHE_PREFIX, CIMDError
from oauth2_provider.models import Application

from footfall.orchestrator.client import OrchestratorError, OrchestratorRefused
from footfall.orchestrator.client_documents import BUSY_DOCUMENT
from footfall.web import orchestrator

__all__ = [
    "FETCH_WAIT",
    "ListedHosts",
    "OrchestratorFetcher",
    "allowed_hosts",
    "client_allowed",
    "listed",
]

# How long the web process waits for the orchestrator to fetch a document. The orchestrator
# gives up on the fetch itself after 5 seconds.
FETCH_WAIT: Final = 8.0
_REFUSED: Final = "The orchestrator refused the client's metadata document."
_BUSY: Final = "The orchestrator was busy with other metadata documents."
_BUSY_KEY: Final = "footfall:cimd:busy:"
_BUSY_FOR: Final = 300
_UNANSWERED: Final = "The orchestrator did not answer about the client's metadata document."


def _digest(client_id: str) -> str:
    """The library's key for a client's backoff is its prefix and this."""
    return hashlib.sha256(client_id.encode("utf-8")).hexdigest()


def allowed_hosts(wait: float | None = None) -> tuple[str, ...]:
    """The hosts Settings lists as allowed clients, or none, which allows any. An orchestrator
    that does not answer raises. `wait` is how many seconds to give it."""

    async def ask() -> tuple[str, ...]:
        async with asyncio.timeout(wait):
            return await orchestrator.connect().allowed_clients()

    return async_to_sync(ask)()


def listed(client_id: str, hosts: Collection[str]) -> bool:
    """Whether a client with this ID may connect when Settings lists `hosts`: always when it
    lists none, else when the ID is an `https` address on a listed host, with no user
    information and no port but 443."""
    if not hosts:
        return True
    try:
        parts = urlsplit(client_id)
        host, port = parts.hostname, parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.username is None
        and port in (None, 443)
        and host is not None
        and host in hosts
    )


def client_allowed(application: Application, hosts: Collection[str]) -> bool:
    """Whether `application` may connect when Settings lists `hosts`: always when it lists
    none, else only a client that came from a metadata document on a listed host. A client that
    registered itself, and one made by hand, are refused."""
    if not hosts:
        return True
    return application.registration_source == Application.RegistrationSource.CIMD and listed(
        application.client_id, hosts
    )


class OrchestratorFetcher:
    """What the library's `CIMD_METADATA_FETCHER` names: it asks the orchestrator for the
    document. It raises only `CIMDError`, with fixed words that never repeat what a client
    wrote, so that the library's log of an unexpected error holds no traceback."""

    def fetch(self, client_id: str) -> tuple[dict[str, Any], int]:
        async def ask() -> Any:
            async with asyncio.timeout(FETCH_WAIT):
                return await orchestrator.connect().client_document(client_id)

        try:
            found = async_to_sync(ask)()
        except OrchestratorRefused as refusal:
            if str(refusal) == BUSY_DOCUMENT:
                # The library backs a client off after any failed fetch. A refusal for capacity
                # says nothing of the client, so the next request lifts the backoff.
                cache.set(_BUSY_KEY + _digest(client_id), True, _BUSY_FOR)
                raise CIMDError(_BUSY) from None
            raise CIMDError(_REFUSED) from None
        except (OrchestratorError, TimeoutError):
            raise CIMDError(_UNANSWERED) from None
        return (
            {
                "client_id": client_id,
                "client_name": found.name,
                "redirect_uris": list(found.redirect_uris),
                "grant_types": ["authorization_code"],
                "token_endpoint_auth_method": "none",
            },
            found.max_age,
        )


class ListedHosts:
    """The library's permission check before a first fetch: the client's host must be one
    Settings lists, if it lists any. A denial sets no backoff, so a host added to the list is
    accepted at the next request. An orchestrator that does not answer denies."""

    def has_permission(self, request: object, client_id: str) -> bool:
        if cache.get(_BUSY_KEY + _digest(client_id)):
            cache.delete(BACKOFF_CACHE_PREFIX + _digest(client_id))
            cache.delete(_BUSY_KEY + _digest(client_id))
        try:
            return listed(client_id, allowed_hosts(FETCH_WAIT))
        except (OrchestratorError, TimeoutError):
            return False
