"""The rules a client's metadata must meet, for a registration and a fetched document alike.

A client has from 1 to 10 redirect addresses, which `redirect_fit` holds to a plain host
name, so that no address carries a character that could reach a request line or a Content
Security Policy. A client is public and asks for the authorisation code grant, and may add
the refresh token grant. A client serves the same document to every server. Its document may
therefore list grants that Footfall does not serve. Footfall ignores those grants. A client holds
no secret. Each refusal says fixed words and never repeats what it was given, because a client
wrote it.
"""

import re
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from footfall.hosts import HostError, validate_host_name

__all__ = [
    "LOOPBACK",
    "NAME_MOST",
    "REDIRECTS_MOST",
    "REDIRECT_MOST",
    "ClientMetadata",
    "MetadataRefused",
    "Refusal",
    "check",
    "judge",
    "redirect_fit",
]

LOOPBACK: Final = frozenset({"127.0.0.1", "::1", "localhost"})
REDIRECTS_MOST: Final = 10
REDIRECT_MOST: Final = 2000
NAME_MOST: Final = 255
_PORT_MOST: Final = 65535
_AUTHORITY: Final = re.compile(r"(?P<host>[a-z0-9.-]+|\[::1\])(?::(?P<port>[1-9][0-9]{0,4}))?")
_GRANTS: Final = frozenset({"authorization_code", "refresh_token"})

_NOT_OBJECT: Final = "The client's metadata must be a JSON object."
_REDIRECTS: Final = (
    "Give from 1 to 10 redirect addresses. Each must use https, or http on this computer, "
    "and a plain host name."
)
_GRANT_OR_RESPONSE: Final = (
    "Footfall serves only the authorization_code and refresh_token grants and the code "
    "response type."
)
_PUBLIC_ONLY: Final = (
    "Footfall's clients are public and hold no secret. Leave token_endpoint_auth_method out "
    "or set it to none."
)
_NAME: Final = "client_name must be text of at most 255 characters."
_CLIENT_ID: Final = "The document's client_id must be the address it was fetched from."


class MetadataRefused(ValueError):
    """A client's metadata breaks the rules. `error` is the code RFC 7591 gives it, and the
    message is fixed words that never repeat the input."""

    def __init__(self, error: str, message: str) -> None:
        super().__init__(message)
        self.error = error


@dataclass(frozen=True)
class ClientMetadata:
    """What Footfall keeps of a client's metadata: a name, which may be empty, and its
    redirect addresses."""

    name: str
    redirect_uris: tuple[str, ...]


def redirect_fit(uri: str) -> bool:
    """Whether `uri` is a redirect address Footfall accepts.

    It is at most 2,000 characters of printable ASCII with no space. It uses `https` with a
    host name that `validate_host_name` returns unchanged, or `http` or `https` with
    `localhost`, `127.0.0.1`, or `[::1]`. Its authority is exactly the host and an optional
    port from 1 to 65535, with no user information, and it has no fragment.
    """
    if not uri or len(uri) > REDIRECT_MOST or not all("!" <= char <= "~" for char in uri):
        return False
    try:
        parts = urlsplit(uri)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or parts.fragment or "#" in uri:
        return False
    found = _AUTHORITY.fullmatch(parts.netloc)
    if found is None:
        return False
    port = found["port"]
    if port is not None and int(port) > _PORT_MOST:
        return False
    host = found["host"]
    if host.startswith("["):
        host = host[1:-1]
    if host in LOOPBACK:
        return True
    if parts.scheme != "https":
        return False
    try:
        return validate_host_name(host) == host
    except HostError:
        return False


@dataclass(frozen=True)
class Refusal:
    """Why a client's metadata breaks the rules: the code RFC 7591 gives it, and fixed words
    that never repeat the input."""

    error: str
    description: str


def check(metadata: object, *, client_id: str | None = None) -> ClientMetadata:
    """The metadata a client may have, or `MetadataRefused`. `judge` says the same as a value."""
    kept = judge(metadata, client_id=client_id)
    if isinstance(kept, Refusal):
        raise MetadataRefused(kept.error, kept.description)
    return kept


def judge(metadata: object, *, client_id: str | None = None) -> ClientMetadata | Refusal:
    """The metadata a client may have, or why it may not. The registration view answers with
    the refusal, so it takes it as a value rather than an exception.

    With `client_id`, the metadata's own `client_id` must equal it, as a fetched document's
    must, and grants Footfall does not serve are ignored. A registration is made to Footfall
    alone, so it may list only the grants Footfall serves. `scope` and every field Footfall does
    not know are ignored.
    """
    if not isinstance(metadata, dict):
        return Refusal("invalid_client_metadata", _NOT_OBJECT)
    uris = metadata.get("redirect_uris")
    if (
        not isinstance(uris, list)
        or not 1 <= len(uris) <= REDIRECTS_MOST
        or not all(isinstance(uri, str) and redirect_fit(uri) for uri in uris)
    ):
        return Refusal("invalid_redirect_uri", _REDIRECTS)
    grants = metadata.get("grant_types", ["authorization_code"])
    if (
        not isinstance(grants, list)
        or not all(isinstance(grant, str) for grant in grants)
        or "authorization_code" not in grants
        or (client_id is None and not set(grants) <= _GRANTS)
        or metadata.get("response_types", ["code"]) != ["code"]
    ):
        return Refusal("invalid_client_metadata", _GRANT_OR_RESPONSE)
    if (
        metadata.get("token_endpoint_auth_method", "none") != "none"
        or "client_secret" in metadata
        or "client_secret_expires_at" in metadata
    ):
        return Refusal("invalid_client_metadata", _PUBLIC_ONLY)
    name = metadata.get("client_name", "")
    if not isinstance(name, str) or len(name) > NAME_MOST:
        return Refusal("invalid_client_metadata", _NAME)
    if client_id is not None and metadata.get("client_id") != client_id:
        return Refusal("invalid_client_metadata", _CLIENT_ID)
    return ClientMetadata(name, tuple(uris))
