"""How clients connect: the fetcher the OAuth library calls for a metadata document, and the
allow list's checks.

The web process stays off the internet, so a document is fetched by the orchestrator, which
answers a name, redirect addresses, and a lifetime, and nothing else. Settings may list the
hosts clients may connect from. The list applies on the consent page, at each code swap and
refresh, on each call to `/mcp`, and before a first fetch (see `footfall.web.oauth`). This
module never imports `footfall.web.oauth`, which imports it. Nothing here logs a document.
"""

import asyncio
import functools
import hashlib
import ipaddress
import json
import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from typing import Any, Final
from urllib.parse import urlsplit

from asgiref.sync import async_to_sync
from django.core.cache import cache
from django.db.models import Exists, OuterRef, Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from oauth2_provider.cimd import BACKOFF_CACHE_PREFIX, CIMDError
from oauth2_provider.models import AccessToken, Application, Grant, RefreshToken, clear_expired

from footfall.client_metadata import MetadataRefused, check
from footfall.orchestrator.client import OrchestratorError, OrchestratorRefused
from footfall.orchestrator.client_documents import BUSY_DOCUMENT
from footfall.web import orchestrator
from footfall.web.models import ClientApproval

__all__ = [
    "FETCH_WAIT",
    "FIRST_SIGHTS_AN_HOUR",
    "REGISTRATIONS_AN_HOUR",
    "REGISTRATION_MOST",
    "UNAPPROVED_MOST",
    "UNAPPROVED_WITHIN",
    "UNUSED_FOR",
    "ListedHosts",
    "OrchestratorFetcher",
    "Window",
    "admit_first_sight",
    "allowed_hosts",
    "client_allowed",
    "first_sights",
    "is_first_sight",
    "listed",
    "register",
    "registrations",
    "sweep",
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


REGISTRATIONS_AN_HOUR: Final = 10
FIRST_SIGHTS_AN_HOUR: Final = 10
# Registered clients nobody has approved and that were made in the last 24 hours. Past it,
# registration is refused until some are older, so that it clears itself without a sweep. The
# sweep deletes a registration nobody has approved after 24 hours.
UNAPPROVED_MOST: Final = 1000
UNAPPROVED_WITHIN: Final = timedelta(hours=24)
_UNAPPROVED_WAIT: Final = 3600
# A registered or fetched client with no activity for this long is deleted.
UNUSED_FOR: Final = timedelta(days=30)
_TOO_MANY_UNUSED: Final = (
    "Footfall holds as many unused registrations as it will keep. Try again later."
)
REGISTRATION_MOST: Final = 16 * 1024
_HOUR: Final = 3600.0
_CLOSED: Final = (
    "An admin has listed the clients that may connect to this Footfall, so clients cannot "
    "register themselves."
)
_TOO_MANY: Final = "This address has registered 10 clients in the last hour. Try again later."
_NOT_JSON: Final = "Send the registration as a JSON object, with the media type application/json."
_TOO_LONG: Final = "The registration is longer than 16 KiB."


def _counted(address: str) -> str:
    """What an address is counted as: an IPv6 address by its /64, which one holder of a network
    can rotate through at will, and an IPv4 address, or one written in IPv6, by itself. Text
    that is not an address is counted as it stands."""
    try:
        found = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(found, ipaddress.IPv6Address):
        if found.ipv4_mapped is not None:
            return str(found.ipv4_mapped)
        return str(ipaddress.ip_network(f"{found}/64", strict=False))
    return str(found)


class Window:
    """How many times each address has done something in the last `seconds`.

    An address is counted as `_counted` gives. The table holds at most `addresses_most`
    addresses. When it is full of addresses still inside their hour, a new address is refused
    until the oldest of them expires, so that cycling through addresses cannot make the table
    forget a count that is still live. The counts live in this process's memory, so a restart
    forgets them.
    """

    def __init__(
        self,
        most: int,
        seconds: float,
        *,
        addresses_most: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._most = most
        self._seconds = seconds
        self._addresses_most = addresses_most
        self._clock = clock
        self._lock = threading.Lock()
        # Ordered by when each address was last counted, so the oldest is first.
        self._times: OrderedDict[str, deque[float]] = OrderedDict()

    def admit(self, address: str) -> float:
        """Count `address` and answer 0, or answer the seconds until it may and count nothing."""
        key = _counted(address)
        with self._lock:
            now = self._clock()
            while self._times:
                oldest = next(iter(self._times.values()))
                if oldest[-1] + self._seconds > now:
                    break
                self._times.popitem(last=False)
            times = self._times.get(key)
            if times is not None:
                while times and times[0] + self._seconds <= now:
                    times.popleft()
            waits = [0.0]
            if times is not None and len(times) >= self._most:
                waits.append(times[0] + self._seconds - now)
            if times is None and len(self._times) >= self._addresses_most:
                oldest = next(iter(self._times.values()))
                waits.append(oldest[-1] + self._seconds - now)
            wait = max(waits)
            if wait:
                return wait
            if times is None:
                times = self._times[key] = deque()
            times.append(now)
            self._times.move_to_end(key)
            return 0.0


@functools.cache
def registrations() -> Window:
    """The window of registrations, made once for the process."""
    return Window(REGISTRATIONS_AN_HOUR, _HOUR)


def _unapproved() -> int:
    """How many registered clients nobody has approved were made in the last 24 hours. Fetched
    clients do not count, so that registrations from strangers cannot shut the main path."""
    count: int = Application.objects.filter(
        registration_source=Application.RegistrationSource.DCR,
        clientapproval__isnull=True,
        created__gte=timezone.now() - UNAPPROVED_WITHIN,
    ).count()
    return count


def is_first_sight(client_id: str) -> bool:
    """Whether `client_id` is the address of a metadata document that Footfall has not stored,
    so that the library would fetch it."""
    return client_id[:8].lower() == "https://" and not (
        Application.objects.filter(client_id=client_id).exists()
    )


@functools.cache
def first_sights() -> Window:
    """The window of first sights, made once for the process. It counts people, not addresses,
    and shares nothing with registrations."""
    return Window(FIRST_SIGHTS_AN_HOUR, _HOUR)


def admit_first_sight(person: int) -> float:
    """Count the first sight of a client by a signed-in person, 10 an hour for each person.
    Answers 0, or the seconds to wait, and counts nothing then."""
    return first_sights().admit(f"person:{person}")


def _refusal(status: int, error: str, description: str) -> JsonResponse:
    response = JsonResponse({"error": error, "error_description": description}, status=status)
    response["Cache-Control"] = "no-store"
    return response


@csrf_exempt
@require_http_methods(["POST"])
def register(request: HttpRequest) -> HttpResponse:
    """RFC 7591 registration of a public client, for a client that has no metadata document.

    Registration is closed while Settings lists clients. Each address may register 10 clients an
    hour, counting every request that passes the list. The metadata is held to the same rules
    as a document's. No secret and no registration access token is issued, and Footfall serves
    none of RFC 7592's management. Nothing here logs a registration.
    """
    if allowed_hosts(FETCH_WAIT):
        return _refusal(403, "access_denied", _CLOSED)
    wait = registrations().admit(request.META.get("REMOTE_ADDR", ""))
    if wait:
        response = _refusal(429, "invalid_request", _TOO_MANY)
        response["Retry-After"] = str(math.ceil(wait))
        return response
    if _unapproved() >= UNAPPROVED_MOST:
        response = _refusal(429, "invalid_request", _TOO_MANY_UNUSED)
        response["Retry-After"] = str(_UNAPPROVED_WAIT)
        return response
    length = request.META.get("CONTENT_LENGTH", "")
    if length.isdigit() and int(length) > REGISTRATION_MOST:
        return _refusal(413, "invalid_client_metadata", _TOO_LONG)
    raw = request.read(REGISTRATION_MOST + 1)
    if len(raw) > REGISTRATION_MOST:
        return _refusal(413, "invalid_client_metadata", _TOO_LONG)
    media = request.content_type or ""
    try:
        if media != "application/json":
            raise ValueError
        body = json.loads(raw.decode("utf-8"))
    except ValueError:
        return _refusal(400, "invalid_client_metadata", _NOT_JSON)
    try:
        kept = check(body)
    except MetadataRefused as refusal:
        return _refusal(400, refusal.error, str(refusal))
    grants = ["authorization_code"]
    if "refresh_token" in body.get("grant_types", []):
        grants.append("refresh_token")
    application = Application(
        name=kept.name,
        redirect_uris=" ".join(kept.redirect_uris),
        client_type=Application.CLIENT_PUBLIC,
        authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
        registration_source=Application.RegistrationSource.DCR,
        user=None,
    )
    application.full_clean(exclude=["client_secret"])
    application.save()
    response = JsonResponse(
        {
            "client_id": application.client_id,
            "client_id_issued_at": int(time.time()),
            "client_name": kept.name,
            "redirect_uris": list(kept.redirect_uris),
            "grant_types": grants,
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
        status=201,
    )
    response["Cache-Control"] = "no-store"
    return response


def sweep(now: datetime | None = None) -> int:
    """Delete the clients nobody uses, then the library's expired tokens and codes, and answer
    how many clients it deleted. Called when the web process starts and once an hour.

    A registered or fetched client made more than 30 days ago goes when no code, access token,
    or refresh token has been made, and no approval given or used, in the last 30 days. A
    registered client that nobody has approved goes after 24 hours. A client's tokens, codes, and
    approvals go with it. A client made by hand is never swept. No audit entry is written, as
    the hourly sweep of expired agent tokens writes none.
    """
    now = timezone.now() if now is None else now
    since = now - UNUSED_FOR
    swept = (
        Application.objects.filter(
            registration_source__in=(
                Application.RegistrationSource.DCR,
                Application.RegistrationSource.CIMD,
            ),
            created__lt=since,
        )
        .exclude(Exists(AccessToken.objects.filter(application=OuterRef("pk"), created__gte=since)))
        .exclude(
            Exists(RefreshToken.objects.filter(application=OuterRef("pk"), created__gte=since))
        )
        .exclude(Exists(Grant.objects.filter(application=OuterRef("pk"), created__gte=since)))
        .exclude(
            Exists(
                ClientApproval.objects.filter(application=OuterRef("pk")).filter(
                    Q(approved_at__gte=since) | Q(last_used_at__gte=since)
                )
            )
        )
    )
    unapproved = Application.objects.filter(
        registration_source__in=(
            Application.RegistrationSource.DCR,
            Application.RegistrationSource.CIMD,
        ),
        created__lt=now - UNAPPROVED_WITHIN,
        clientapproval__isnull=True,
    )
    gone = {*swept.values_list("pk", flat=True), *unapproved.values_list("pk", flat=True)}
    Application.objects.filter(pk__in=gone).delete()
    clear_expired()
    return len(gone)
