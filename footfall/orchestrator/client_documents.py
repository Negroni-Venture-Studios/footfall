"""Fetching a client's metadata document, for an OAuth client that connects with one.

The web process stays off the internet, so the orchestrator makes the one request. It vets the
host with `footfall.hosts`, connects to the address it vetted with the host for the TLS
handshake, and sends one `GET`. It follows no redirect, takes 5 seconds in all, and reads at
most 32 KiB of answer and 16 KiB of body. What it keeps of the document is what
`footfall.client_metadata` accepts. It logs a refused document's host and a fixed reason, and
never the rest of its address or any of its contents.
"""

import asyncio
import http.client
import io
import json
import logging
import re
import ssl
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from typing import Final
from urllib.parse import unquote, urlsplit

from footfall.client_metadata import MetadataRefused, check
from footfall.hosts import HostError, Resolver, resolve_public, system_resolver, validate_host_name

__all__ = [
    "AGE_LEAST",
    "AGE_MOST",
    "BODY_MOST",
    "BUSY_DOCUMENT",
    "FETCH_SECONDS",
    "RAW_MOST",
    "Document",
    "DocumentBusy",
    "DocumentRefused",
    "Exchange",
    "LookupBusy",
    "document_url",
    "exchange",
    "fetch",
]

FETCH_SECONDS: Final = 5
BODY_MOST: Final = 16 * 1024
RAW_MOST: Final = 32 * 1024
AGE_LEAST: Final = 300
AGE_MOST: Final = 86400
# What the orchestrator answers when it cannot take a fetch for want of capacity. It says
# nothing of the client's document, so the web process keeps no backoff against the client.
BUSY_DOCUMENT: Final = "Footfall is busy fetching metadata documents. Try again shortly."
_URL_MOST: Final = 255
_PORT: Final = 443
_AUTHORITY: Final = re.compile(r"(?P<host>[a-z0-9.-]+)(?::(?P<port>[0-9]+))?")
_MAX_AGE: Final = re.compile(r"max-age\s*=\s*(\d+)", re.IGNORECASE)

log = logging.getLogger(__name__)

type Exchange = Callable[[str, str, bytes], Awaitable[bytes]]


class DocumentRefused(Exception):
    """A document Footfall will not use. The message is a fixed reason, for the log."""


class DocumentBusy(DocumentRefused):
    """A fetch refused for want of capacity: a lookup for the host is still running. It says
    nothing of the document."""


class LookupBusy(Exception):
    """A resolver raises this for a host that it still has a lookup running for, even one whose
    fetch has timed out."""


@dataclass(frozen=True)
class Document:
    """What Footfall keeps of a client's document: its name, which may be empty, its redirect
    addresses, and how long to keep it, in seconds."""

    name: str
    redirect_uris: tuple[str, ...]
    max_age: int


def document_url(url: str) -> tuple[str, str]:
    """The host and the request target of a document's address, or `DocumentRefused`.

    The address must be `https` on port 443, at most 255 characters of printable ASCII, with a
    host name that `validate_host_name` returns unchanged and a path, and with no user
    information, fragment, or dot segment.
    """
    if not url or len(url) > _URL_MOST or not all("!" <= char <= "~" for char in url):
        raise DocumentRefused("the address is not printable ASCII of at most 255 characters")
    try:
        parts = urlsplit(url)
    except ValueError as error:
        raise DocumentRefused("the address does not parse") from error
    found = _AUTHORITY.fullmatch(parts.netloc)
    if parts.scheme != "https" or found is None or "#" in url:
        raise DocumentRefused("the address is not a plain https address")
    if found["port"] not in (None, str(_PORT)):
        raise DocumentRefused("the address is not on port 443")
    host = found["host"]
    try:
        if validate_host_name(host) != host:
            raise DocumentRefused("the host name is not in its plain form")
    except HostError as error:
        raise DocumentRefused("the host is not a host name") from error
    path = parts.path
    if not path.startswith("/") or any(
        unquote(segment) in (".", "..") for segment in path.split("/")
    ):
        raise DocumentRefused("the address has no path, or a dot segment")
    return host, path + (f"?{parts.query}" if parts.query else "")


async def exchange(
    address: str,
    host: str,
    request: bytes,
    *,
    port: int = _PORT,
    context: ssl.SSLContext | None = None,
) -> bytes:
    """Send `request` over TLS to `address`, checking the certificate for `host`, and read
    until the server closes or the answer is past `RAW_MOST` bytes."""
    if context is None:
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
    reader, writer = await asyncio.open_connection(address, port, ssl=context, server_hostname=host)
    try:
        writer.write(request)
        await writer.drain()
        pieces: list[bytes] = []
        held = 0
        while held <= RAW_MOST:
            piece = await reader.read(RAW_MOST + 1 - held)
            if not piece:
                break
            pieces.append(piece)
            held += len(piece)
        return b"".join(pieces)
    finally:
        # Abort, and never close politely: a server that has stopped answering would make the
        # TLS shutdown wait for as long as asyncio allows, 30 seconds, past the fetch's limit.
        # The request says `Connection: close`, so there is nothing left to flush.
        writer.transport.abort()


class _Replay:
    """What `http.client.HTTPResponse` reads from, over bytes already held."""

    def __init__(self, data: bytes) -> None:
        self._data = data

    def makefile(self, mode: str) -> io.BytesIO:
        return io.BytesIO(self._data)


def _lifetime(cache_control: str | None) -> int:
    """The cache lifetime the library's own fetcher gives: `max-age`, `no-store` and `no-cache`
    the least, and no header the most, held between the two."""
    age = AGE_MOST
    if cache_control:
        if "no-store" in cache_control.lower() or "no-cache" in cache_control.lower():
            age = AGE_LEAST
        elif (found := _MAX_AGE.search(cache_control)) is not None:
            age = int(found.group(1))
    return max(AGE_LEAST, min(age, AGE_MOST))


def _read(url: str, raw: bytes) -> Document:
    if len(raw) > RAW_MOST:
        raise DocumentRefused("the answer is too long")
    response = http.client.HTTPResponse(_Replay(raw))  # type: ignore[arg-type]
    response.begin()
    if response.status != 200:
        raise DocumentRefused("the answer is not a 200")
    media = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
    if media != "application/json":
        raise DocumentRefused("the document is not application/json")
    if response.getheader("Content-Encoding") is not None:
        raise DocumentRefused("the document has a content coding")
    body = response.read(BODY_MOST + 1)
    if len(body) > BODY_MOST:
        raise DocumentRefused("the document is too long")
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError as error:  # JSONDecodeError and UnicodeDecodeError
        raise DocumentRefused("the document is not JSON") from error
    try:
        kept = check(data, client_id=url)
    except MetadataRefused as error:
        raise DocumentRefused("the document breaks the rules for a client's metadata") from error
    return Document(kept.name, kept.redirect_uris, _lifetime(response.getheader("Cache-Control")))


async def _fetch(
    url: str,
    allowed: Collection[str],
    resolver: Resolver,
    send: Exchange,
    hosts: list[str],
) -> Document:
    host, target = document_url(url)
    hosts.append(host)
    if allowed and host not in allowed:
        raise DocumentRefused("the host is not on the allow list")
    try:
        address = await resolve_public(host, _PORT, resolver)
    except LookupBusy as error:
        raise DocumentBusy("a lookup for the host is still running") from error
    except HostError as error:
        raise DocumentRefused("the host does not lead to a public address") from error
    request = (
        f"GET {target} HTTP/1.1\r\nHost: {host}\r\nAccept: application/json\r\n"
        "Accept-Encoding: identity\r\nUser-Agent: Footfall\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    return _read(url, await send(address, host, request))


async def fetch(
    url: str,
    *,
    allowed: Collection[str],
    resolver: Resolver = system_resolver,
    exchange: Exchange = exchange,
    within: float = FETCH_SECONDS,
) -> Document:
    """The document at `url`, or `DocumentRefused`.

    The host must be in `allowed` when that is not empty, and each address it resolves to
    must be public. Everything, the lookup and the exchange, is held to `within` seconds.
    """
    hosts: list[str] = []
    reason = "the document could not be fetched"
    busy = False
    try:
        async with asyncio.timeout(within):
            return await _fetch(url, allowed, resolver, exchange, hosts)
    except DocumentRefused as error:
        reason = str(error)
        busy = isinstance(error, DocumentBusy)
    except TimeoutError:
        reason = "the fetch took too long"
    except ssl.SSLError:
        reason = "the certificate or the handshake failed"
    except (OSError, http.client.HTTPException, ValueError):
        reason = "the connection or the answer failed"
    log.info("client document refused: host=%s reason=%s", hosts[0] if hosts else "-", reason)
    raise (DocumentBusy if busy else DocumentRefused)(reason)
