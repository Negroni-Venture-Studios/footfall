"""The rules Footfall fixes for its OAuth server, and the validator that applies them.

django-oauth-toolkit holds the protocol. What the spec leaves to Footfall is here: which
redirect addresses a client may use, where it returns to, how it is named, what the issuer and
the resource are, and which scopes exist. Nothing here logs a token, a code, or a verifier.
"""

import asyncio
import unicodedata
from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application, Grant, RefreshToken
from oauth2_provider.models import clear_expired as clear_library_expired
from oauth2_provider.oauth2_validators import OAuth2Validator

from footfall.client_metadata import LOOPBACK
from footfall.orchestrator.client import OrchestratorRefused, PersonAccess
from footfall.token_value import digest
from footfall.web import orchestrator
from footfall.web.clients import client_allowed
from footfall.web.models import ClientApproval
from footfall.web.sessions import end_sessions_of
from footfall.web.tools import Caller

__all__ = [
    "REFRESH_LAPSES",
    "SCOPES",
    "USE_EVERY",
    "ConsentValidator",
    "Validator",
    "allowed_person",
    "caller_for",
    "clear_expired",
    "client_name",
    "forget_tokens_of",
    "issuer",
    "redirect_allowed",
    "resource",
    "returns_to",
    "with_issuer",
]

SCOPES: Final = ("runs", "read")
# A refresh token unused for this long is refused, whatever the library's own lapse says.
REFRESH_LAPSES: Final = timedelta(days=30)
_DEFAULT_PORT: Final = {"http": 80, "https": 443}
_NAME_MOST: Final = 64
# How often a call marks its approval used.
USE_EVERY: Final = timedelta(minutes=1)


def issuer() -> str:
    """The authorisation server's identifier: this instance's address."""
    return f"https://{settings.DOMAIN}"


def resource() -> str:
    """The one resource Footfall issues tokens for: the MCP endpoint."""
    return f"{issuer()}/mcp"


def _parts(uri: str) -> tuple[str, str, int | None, str, str] | None:
    """The scheme, host, port, path, and query of a redirect address a client may use, or None
    for one it may not: another scheme than http or https, no host, user information, a
    fragment, or a port that is not one."""
    try:
        parsed = urlsplit(uri)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if parsed.scheme not in _DEFAULT_PORT or not host or parsed.fragment or "#" in uri:
        return None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return None
    return parsed.scheme, host, port, parsed.path, parsed.query


def redirect_allowed(uri: str, registered: Iterable[str]) -> bool:
    """Whether `uri` is one of the `registered` addresses. Scheme, host, port, path, and query
    must match exactly. `http` is allowed only for 127.0.0.1, ::1, and localhost, and for those
    the port is ignored on both sides. `localhost` and 127.0.0.1 never stand in for each
    other."""
    given = _parts(uri)
    if given is None:
        return False
    scheme, host, port, path, query = given
    loopback = scheme == "http" and host in LOOPBACK
    if scheme == "http" and not loopback:
        return False
    for entry in registered:
        known = _parts(entry)
        if known is None:
            continue
        if known[0] != scheme or known[1] != host or known[3:] != (path, query):
            continue
        if loopback or (known[2] or _DEFAULT_PORT[scheme]) == (port or _DEFAULT_PORT[scheme]):
            return True
    return False


def returns_to(uri: str) -> str | None:
    """The host a client returns to, or None when that is this computer."""
    try:
        host = urlsplit(uri).hostname or ""
    except ValueError:
        return ""
    return None if host in LOOPBACK else host


def with_issuer(uri: str) -> str:
    """`uri`, an address the client is sent back to, with `iss` set to this server's issuer, so
    that a client talking to several servers can tell which one answered (RFC 9207)."""
    parts = urlsplit(uri)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "iss"]
    query.append(("iss", issuer()))
    return urlunsplit(parts._replace(query=urlencode(query)))


def clear_expired() -> None:
    """Delete the expired tokens and codes, as the web process does with expired sessions: when
    it starts and at each sign-in."""
    clear_library_expired()


def forget_tokens_of(person_id: int, before: datetime | None = None) -> None:
    """Delete the person's access tokens, refresh tokens, and codes, or only those made before
    `before`. Their approvals stay, for the Tokens page to list."""
    for model in (AccessToken, RefreshToken, Grant):
        held = model.objects.filter(user_id=person_id)
        (held if before is None else held.filter(created__lt=before)).delete()


def allowed_person(person_id: int, wait: float | None = None) -> PersonAccess | None:
    """What the orchestrator says of a person an OAuth token or code speaks for, and that it
    has seen them use it: None for one it refuses or does not know, whose tokens and codes are
    then deleted and whose sessions end. An orchestrator that does not answer raises, and
    nothing is deleted. `wait` is how many seconds to give it."""

    async def ask() -> PersonAccess:
        async with asyncio.timeout(wait):
            return await orchestrator.connect().oauth_person(person_id)

    try:
        access = async_to_sync(ask)()
    except OrchestratorRefused:
        access = None
    if access is None or not access.allowed:
        forget_tokens_of(person_id)
        end_sessions_of(person_id)
        return None
    return access


def _voided(access: PersonAccess, made: datetime) -> bool:
    """Whether something made at `made` is from before the person's last refusal."""
    return access.void_before is not None and made < datetime.fromisoformat(access.void_before)


def caller_for(token: str, wait: float | None = None) -> Caller | None:
    """The caller an OAuth access token speaks for, or None for one that is unknown, has
    expired, was issued for another resource, has no approval behind it, or is of a person
    the orchestrator refuses or last refused after it was made. The token is looked up by its
    checksum, which costs one indexed query in the web database and no call to the
    orchestrator. A token made before the person's last refusal is deleted with the
    person's others of that age. An orchestrator that does not answer raises."""
    found = (
        AccessToken.objects.select_related("application")
        # The library keeps the SHA-256 of each token's UTF-8 bytes, as Footfall does for agent
        # tokens. A slow hash would add nothing to a random value of this length.
        .filter(token_checksum=digest(token))
        .first()
    )
    # An empty resource list fails the last test too. The library reads one as unrestricted,
    # but Footfall never issues one.
    if found is None or found.is_expired() or resource() not in found.resource:
        return None
    approval = ClientApproval.objects.filter(
        person_id=found.user_id, application_id=found.application_id
    ).first()
    if approval is None:
        return None
    access = allowed_person(found.user_id, wait)
    if access is None or not client_allowed(found.application, access.allowed_clients):
        return None
    if _voided(access, found.created):
        forget_tokens_of(found.user_id, before=datetime.fromisoformat(str(access.void_before)))
        return None
    readable = {name.lower(): name for name in access.repositories}
    listed = [name.lower() for name in approval.repositories]
    reaches = (
        [readable[name] for name in listed if name in readable]
        if listed
        else list(readable.values())
    )
    now = timezone.now()
    ClientApproval.objects.filter(pk=approval.pk).filter(
        Q(last_used_at__isnull=True) | Q(last_used_at__lt=now - USE_EVERY)
    ).update(last_used_at=now)
    runs = "runs" in found.scope.split() and approval.scope == "runs"
    allowance: Decimal | None = approval.allowance_usd if runs else None
    uris = found.application.redirect_uris.split()
    return Caller(
        person=found.user_id,
        login=access.login,
        token="",
        scope="runs" if runs else "read",
        limited=bool(listed),
        repositories=tuple(sorted(reaches)),
        allowance_usd=None if allowance is None else f"{allowance:.2f}",
        # A client that may only read never answers for a run, whoever started it.
        may_approve=runs,
        client=client_name(found.application, uris[0] if uris else ""),
    )


def client_name(application: Application, uri: str) -> str:
    """The client's name on one line: a control character is a space, a format character such as
    one that reverses the text is dropped, runs of space are one, and the name is cut to 64
    characters. A client with no name is called by the host of its callback, cut to the same."""
    kept = []
    for character in application.name:
        category = unicodedata.category(character)
        if category == "Cf":
            continue
        kept.append(" " if category.startswith(("C", "Z")) else character)
    name = " ".join("".join(kept).split())[:_NAME_MOST].strip()
    if name:
        return name
    try:
        return (urlsplit(uri).hostname or "An app")[:_NAME_MOST]
    except ValueError:
        return "An app"


class Validator(OAuth2Validator):
    """The library's validator with the rules the spec fixes.

    It never fetches a client's metadata document: a `client_id` that is not already stored is
    an unknown client. The token and revocation endpoints use it. The library loads a client
    before it checks a code, so a client that fetched there would let anyone store a client
    with a made-up code, and no code can exist for a client that was never stored, because
    codes are issued only at consent. `ConsentValidator` is the one that fetches.
    """

    fetches = False

    def _load_application(self, client_id: str, request: Any) -> Any:
        if not self.fetches:
            try:
                known = Application.objects.filter(client_id=client_id).exists()
            except ValueError:  # a character the database cannot hold
                return None
            if not known:
                return None
        return super()._load_application(client_id, request)

    def validate_redirect_uri(
        self, client_id: str, redirect_uri: str, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        registered = request.client.redirect_uris.split()
        return redirect_allowed(redirect_uri, registered)

    def validate_scopes(
        self,
        client_id: str,
        scopes: list[str],
        client: Any,
        request: Any,
        *args: Any,
        **kwargs: Any,
    ) -> bool:
        """Drop a scope Footfall does not know, and give `runs` to a request left with none."""
        known = [scope for scope in scopes if scope in SCOPES]
        request.scopes = known or ["runs"]
        return True

    def validate_refresh_token(
        self, refresh_token: str, client: Any, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        """Refuse a refresh token made more than 30 days ago. The library's own lapse counts
        from when its access token expired, which is an hour later."""
        if not super().validate_refresh_token(refresh_token, client, request, *args, **kwargs):
            return False
        made = request.refresh_token_instance.created
        if made <= timezone.now() - REFRESH_LAPSES:
            return False
        return self._person_allows(request.user.pk, made, client)

    def validate_code(
        self, client_id: str, code: str, client: Any, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        """Accept a code of a person the orchestrator still lets in, made after their last
        refusal. A code the library refuses is not looked into."""
        if not super().validate_code(client_id, code, client, request, *args, **kwargs):
            return False
        made = Grant.objects.get(code=code, application=client).created
        return self._person_allows(request.user.pk, made, client)

    @staticmethod
    def _person_allows(person_id: int, made: datetime, application: Application) -> bool:
        """Whether the person is still let in, and `application` is still a client Settings
        allows. A client it no longer allows is refused and its tokens are kept, so that
        clearing the list lets it back. It passes no wait, so a code swap or a refresh waits as
        long as the orchestrator does. Only the endpoint gives up after `ORCHESTRATOR_WAIT` and
        answers 503."""
        access = allowed_person(person_id)
        if access is None or not client_allowed(application, access.allowed_clients):
            return False
        if _voided(access, made):
            forget_tokens_of(person_id, before=datetime.fromisoformat(str(access.void_before)))
            return False
        return True


class ConsentValidator(Validator):
    """The validator of the consent page, where a client's metadata document is fetched the
    first time the client is seen."""

    fetches = True
