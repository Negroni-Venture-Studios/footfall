"""The rules Footfall fixes for its OAuth server, and the validator that applies them.

django-oauth-toolkit holds the protocol. What the spec leaves to Footfall is here: which
redirect addresses a client may use, where it returns to, how it is named, what the issuer and
the resource are, and which scopes exist. Nothing here logs a token, a code, or a verifier.
"""

import unicodedata
from collections.abc import Iterable
from datetime import timedelta
from typing import Any, Final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.utils import timezone
from oauth2_provider.models import Application
from oauth2_provider.models import clear_expired as clear_library_expired
from oauth2_provider.oauth2_validators import OAuth2Validator

__all__ = [
    "REFRESH_LAPSES",
    "SCOPES",
    "Validator",
    "clear_expired",
    "client_name",
    "issuer",
    "redirect_allowed",
    "resource",
    "returns_to",
    "with_issuer",
]

SCOPES: Final = ("runs", "read")
# A refresh token unused for this long is refused, whatever the library's own lapse says.
REFRESH_LAPSES: Final = timedelta(days=30)
_LOOPBACK: Final = frozenset({"127.0.0.1", "::1", "localhost"})
_DEFAULT_PORT: Final = {"http": 80, "https": 443}
_NAME_MOST: Final = 64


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
    loopback = scheme == "http" and host in _LOOPBACK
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
    return None if host in _LOOPBACK else host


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


def client_name(application: Application, uri: str) -> str:
    """The client's name on one line: a control character is a space, a format character such as
    one that reverses the text is dropped, runs of space are one, and the name is cut to 64
    characters. A client with no name is called by the host of its callback."""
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
        return urlsplit(uri).hostname or "An app"
    except ValueError:
        return "An app"


class Validator(OAuth2Validator):
    """The library's validator with the rules the spec fixes."""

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
        return bool(made > timezone.now() - REFRESH_LAPSES)
