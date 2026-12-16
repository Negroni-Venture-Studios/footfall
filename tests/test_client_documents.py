"""Fetching a client's metadata document in the orchestrator."""

import asyncio
import contextlib
import datetime
import ipaddress
import json
import logging
import socket
import ssl
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from oauth2_provider.settings import oauth2_settings

from footfall.hosts import Resolver
from footfall.orchestrator import client_documents
from footfall.orchestrator.client_documents import (
    BODY_MOST,
    FETCH_SECONDS,
    RAW_MOST,
    Document,
    DocumentRefused,
    document_url,
    exchange,
    fetch,
)

URL = "https://claude.ai/oauth/footfall-test-client-metadata"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
PUBLIC = "93.184.215.14"
REQUEST = (
    b"GET /oauth/footfall-test-client-metadata HTTP/1.1\r\nHost: claude.ai\r\n"
    b"Accept: application/json\r\nAccept-Encoding: identity\r\nUser-Agent: Footfall\r\n"
    b"Connection: close\r\n\r\n"
)


def answers(*addresses: str) -> Resolver:
    async def resolve(host: str, port: int) -> list[str]:
        return list(addresses)

    return resolve


class Canned:
    """An exchange that returns `raw` and records each call."""

    def __init__(self, raw: bytes) -> None:
        self.raw = raw
        self.calls: list[tuple[str, str, bytes]] = []

    async def __call__(self, address: str, host: str, request: bytes) -> bytes:
        self.calls.append((address, host, request))
        return self.raw


def document(**fields: object) -> dict[str, object]:
    return {"client_id": URL, "client_name": "Claude", "redirect_uris": [CALLBACK], **fields}


def served(
    body: bytes | dict[str, object],
    *,
    status: str = "200 OK",
    headers: dict[str, str] | None = None,
    chunked: bool = False,
) -> bytes:
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    given = {"Content-Type": "application/json; charset=utf-8", **(headers or {})}
    if chunked:
        given["Transfer-Encoding"] = "chunked"
        payload = (
            b"".join(
                f"{len(data[i : i + 1000]):x}".encode() + b"\r\n" + data[i : i + 1000] + b"\r\n"
                for i in range(0, len(data), 1000)
            )
            + b"0\r\n\r\n"
        )
    else:
        given["Content-Length"] = str(len(data))
        payload = data
    head = "".join(f"{name}: {value}\r\n" for name, value in given.items())
    return f"HTTP/1.1 {status}\r\n{head}\r\n".encode() + payload


def padded(size: int) -> bytes:
    """A JSON document of exactly `size` bytes."""
    base = json.dumps(document()).encode()
    return base[:-1] + b" " * (size - len(base)) + b"}"


async def fetched(raw: bytes, *, allowed: tuple[str, ...] = (), url: str = URL) -> Document:
    return await fetch(url, allowed=allowed, resolver=answers(PUBLIC), exchange=Canned(raw))


async def test_a_document_is_fetched_from_its_vetted_address() -> None:
    canned = Canned(served(document(), headers={"Cache-Control": "max-age=3600"}))
    found = await fetch(URL, allowed=(), resolver=answers(PUBLIC), exchange=canned)
    assert found == Document("Claude", (CALLBACK,), 3600)
    assert canned.calls == [(PUBLIC, "claude.ai", REQUEST)]


@pytest.mark.parametrize(
    "url",
    [
        "http://claude.ai/x",
        "https://claude.ai",
        "https://user@claude.ai/x",
        "https://claude.ai/x#f",
        "https://claude.ai/a/../x",
        "https://claude.ai/./x",
        "https://claude.ai/a/%2e%2e/x",
        "https://claude.ai:8443/x",
        "https://10.0.0.1/x",
        "https://[::1]/x",
        "https://localhost/x",
        "https://claude.ai/x y",
        "https://claude.ai/x\r\nHost: zed.example",
        "https://Claude.ai/x",
        "https://bücher.example/x",
        "https://claude.ai;x/y",
        "https://claude.ai/" + "a" * 240,
    ],
)
async def test_an_address_footfall_cannot_fetch_is_refused_before_any_lookup(url: str) -> None:
    looked: list[str] = []

    async def resolve(host: str, port: int) -> list[str]:
        looked.append(host)
        return [PUBLIC]

    with pytest.raises(DocumentRefused):
        await fetch(url, allowed=(), resolver=resolve, exchange=Canned(b""))
    assert looked == []


async def test_the_default_port_may_be_written_out() -> None:
    assert document_url("https://claude.ai:443/x") == ("claude.ai", "/x")
    canned = Canned(served(document(client_id="https://claude.ai:443/x")))
    await fetch("https://claude.ai:443/x", allowed=(), resolver=answers(PUBLIC), exchange=canned)
    assert b"Host: claude.ai\r\n" in canned.calls[0][2]


async def test_a_host_off_the_list_is_refused_before_any_lookup() -> None:
    looked: list[str] = []

    async def resolve(host: str, port: int) -> list[str]:
        looked.append(host)
        return [PUBLIC]

    zed = "https://zed.example/client.json"
    raw = served(document(client_id=zed))
    with pytest.raises(DocumentRefused):
        await fetch(zed, allowed=("claude.ai",), resolver=resolve, exchange=Canned(raw))
    assert looked == []
    assert (await fetch(zed, allowed=(), resolver=resolve, exchange=Canned(raw))).name == "Claude"


@pytest.mark.parametrize(
    "addresses",
    [
        ["10.0.0.5"],
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["100.64.0.1"],
        ["::1"],
        ["fe80::1"],
        ["::ffff:10.0.0.1"],
        [PUBLIC, "192.168.1.9"],
    ],
)
async def test_a_host_with_any_address_that_is_not_public_is_refused(
    addresses: list[str],
) -> None:
    canned = Canned(served(document()))
    with pytest.raises(DocumentRefused):
        await fetch(URL, allowed=(), resolver=answers(*addresses), exchange=canned)
    assert canned.calls == []


@pytest.mark.parametrize(
    "status", ["302 Found", "301 Moved", "307 T", "308 P", "204 No", "404 N", "500 E"]
)
async def test_a_redirect_is_not_followed(status: str) -> None:
    canned = Canned(
        served(document(), status=status, headers={"Location": "https://claude.ai/other"})
    )
    with pytest.raises(DocumentRefused):
        await fetch(URL, allowed=(), resolver=answers(PUBLIC), exchange=canned)
    assert len(canned.calls) == 1


async def test_a_document_that_takes_too_long_is_refused() -> None:
    async def slow(address: str, host: str, request: bytes) -> bytes:
        await asyncio.sleep(1)
        return served(document())

    async def slow_resolver(host: str, port: int) -> list[str]:
        await asyncio.sleep(1)
        return [PUBLIC]

    started = time.monotonic()
    with pytest.raises(DocumentRefused):
        await fetch(URL, allowed=(), resolver=answers(PUBLIC), exchange=slow, within=0.05)
    with pytest.raises(DocumentRefused):
        await fetch(URL, allowed=(), resolver=slow_resolver, exchange=Canned(b""), within=0.05)
    assert time.monotonic() - started < 0.5


def test_the_limits_are_the_librarys() -> None:
    assert FETCH_SECONDS == oauth2_settings.CIMD_FETCH_TIMEOUT_SECONDS == 5
    assert BODY_MOST == oauth2_settings.CIMD_MAX_DOCUMENT_SIZE == 16384
    assert client_documents.AGE_LEAST == oauth2_settings.CIMD_METADATA_MIN_AGE_SECONDS
    assert client_documents.AGE_MOST == oauth2_settings.CIMD_METADATA_MAX_AGE_SECONDS


async def test_a_body_over_16_kib_is_refused() -> None:
    assert (await fetched(served(padded(BODY_MOST)))).name == "Claude"
    with pytest.raises(DocumentRefused):
        await fetched(served(padded(BODY_MOST + 1)))


async def test_a_chunked_body_is_held_to_the_same_limit() -> None:
    assert (await fetched(served(padded(BODY_MOST), chunked=True))).name == "Claude"
    with pytest.raises(DocumentRefused):
        await fetched(served(padded(BODY_MOST + 1), chunked=True))


async def test_an_answer_past_32_kib_is_refused() -> None:
    with pytest.raises(DocumentRefused):
        await fetched(b"x" * (RAW_MOST + 1))


@pytest.mark.parametrize(
    "raw",
    [
        served(document(), headers={"Content-Type": "text/html"}),
        served(document(), headers={"Content-Encoding": "gzip"}),
        served(b"[]"),
        served(b"not json"),
        served(b"\xff\xfe"),
        served(b"[" * 5000 + b"]" * 5000),
        b"",
        b"garbage with no status line",
    ],
    ids=["html", "gzip", "array", "not json", "not utf-8", "nested", "empty", "no status"],
)
async def test_an_answer_that_is_not_a_json_object_is_refused(raw: bytes) -> None:
    with pytest.raises(DocumentRefused):
        await fetched(raw)


@pytest.mark.parametrize(
    "fields",
    [
        {"client_id": "https://claude.ai/oauth/claude-code-client-metadata"},
        {"grant_types": ["client_credentials"]},
        {"grant_types": ["refresh_token", "urn:ietf:params:oauth:grant-type:jwt-bearer"]},
        {"client_secret": "zed-marker-31"},
        {"redirect_uris": ["https://zed.example;script-src/cb"]},
    ],
    ids=["another address", "client credentials", "no code grant", "a secret", "an unfit address"],
)
async def test_a_document_is_held_to_the_rules(fields: dict[str, object]) -> None:
    with pytest.raises(DocumentRefused):
        await fetched(served(document(**fields)))


async def test_claudes_own_document_is_kept() -> None:
    """The document Claude's web, desktop, and mobile apps served on 16 December 2026, byte for
    byte. It lists the jwt-bearer grant, which Footfall does not serve and ignores."""
    url = "https://claude.ai/oauth/mcp-oauth-client-metadata"
    body = (
        b'{"client_id":"https://claude.ai/oauth/mcp-oauth-client-metadata","client_name":"Claude",'
        b'"client_uri":"https://claude.ai","redirect_uris":["https://claude.ai/api/mcp/auth_callback"],'
        b'"grant_types":["authorization_code","refresh_token",'
        b'"urn:ietf:params:oauth:grant-type:jwt-bearer"],"response_types":["code"],'
        b'"token_endpoint_auth_method":"none"}'
    )
    assert len(body) == 342
    assert await fetched(served(body), url=url) == Document("Claude", (CALLBACK,), 86400)


@pytest.mark.parametrize(
    ("header", "age"),
    [
        (None, 86400),
        ("max-age=10", 300),
        ("max-age=999999", 86400),
        ("no-store", 300),
        ("public, max-age=7200", 7200),
    ],
)
async def test_the_lifetime_follows_cache_control(header: str | None, age: int) -> None:
    headers = {} if header is None else {"Cache-Control": header}
    assert (await fetched(served(document(), headers=headers))).max_age == age


async def test_no_document_reaches_the_log(caplog: pytest.LogCaptureFixture) -> None:
    marker = "zed-marker-31"
    raw = served(document(client_name=marker, redirect_uris=[f"https://zed.example;{marker}/cb"]))
    with caplog.at_level(logging.DEBUG), pytest.raises(DocumentRefused):
        await fetched(raw)
    assert "claude.ai" in caplog.text
    assert marker not in caplog.text
    assert "footfall-test-client-metadata" not in caplog.text


# ---------------------------------------------------------------- the real exchange, over TLS


def certificate_for(name: str) -> tuple[bytes, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(hours=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    return (
        cert.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


class TlsServer:
    def __init__(self, port: int) -> None:
        self.port = port
        self.requests: list[bytes] = []
        self.names: list[str | None] = []


@asynccontextmanager
async def tls_server(
    name: str, send: bytes, trust: str | None = None
) -> AsyncIterator[tuple[TlsServer, ssl.SSLContext]]:
    cert, key = certificate_for(name)
    with tempfile.TemporaryDirectory() as folder:
        chain, private = Path(folder) / "chain.pem", Path(folder) / "key.pem"
        chain.write_bytes(cert)
        private.write_bytes(key)
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(chain, private)
        client_context = ssl.create_default_context(cadata=cert.decode())
    held: TlsServer

    def named(sock: Any, server_name: str | None, context: Any) -> None:
        held.names.append(server_name)

    server_context.sni_callback = named

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.requests.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(send)
        with contextlib.suppress(OSError):
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=server_context)
    held = TlsServer(server.sockets[0].getsockname()[1])
    try:
        yield held, client_context
    finally:
        server.close()
        await server.wait_closed()


async def test_the_exchange_speaks_tls_to_the_address_it_is_given() -> None:
    async with tls_server("claude.ai", b"HTTP/1.1 200 OK\r\n\r\nhello") as (server, context):
        got = await exchange("127.0.0.1", "claude.ai", REQUEST, port=server.port, context=context)
    assert got == b"HTTP/1.1 200 OK\r\n\r\nhello"
    assert server.requests == [REQUEST]
    assert server.names == ["claude.ai"]


async def test_the_exchange_refuses_a_certificate_for_another_host() -> None:
    async with tls_server("zed.example", b"HTTP/1.1 200 OK\r\n\r\nhello") as (server, context):
        with pytest.raises(ssl.SSLCertVerificationError):
            await exchange("127.0.0.1", "claude.ai", REQUEST, port=server.port, context=context)

        async def over_tls(address: str, host: str, request: bytes) -> bytes:
            return await exchange(address, host, request, port=server.port, context=context)

        with pytest.raises(DocumentRefused):
            await fetch(URL, allowed=(), resolver=answers(PUBLIC), exchange=_to_loopback(over_tls))


def _to_loopback(
    inner: Callable[[str, str, bytes], Awaitable[bytes]],
) -> Callable[[str, str, bytes], Awaitable[bytes]]:
    """An exchange that connects to loopback where the fetch vetted a public address."""

    async def send(address: str, host: str, request: bytes) -> bytes:
        assert ipaddress.ip_address(address).is_global
        return await inner("127.0.0.1", host, request)

    return send


async def test_the_exchange_stops_reading_past_32_kib() -> None:
    async with tls_server("claude.ai", b"x" * 40 * 1024) as (server, context):
        got = await exchange("127.0.0.1", "claude.ai", REQUEST, port=server.port, context=context)
    assert RAW_MOST < len(got) <= RAW_MOST + 1


def test_the_default_context_checks_certificates(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[ssl.SSLContext] = []

    async def open_connection(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["ssl"])
        raise OSError("stop here")

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    with pytest.raises(OSError, match="stop here"):
        asyncio.run(exchange("127.0.0.1", "claude.ai", REQUEST))
    context = seen[0]
    assert context.check_hostname
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2


async def test_a_server_that_stalls_cannot_hold_the_fetch_past_its_limit() -> None:
    """A server that sends half an answer and then never reads or writes again. Closing the
    connection politely waits for it to answer the TLS shutdown, which asyncio gives 30 seconds
    for, so the exchange aborts the connection instead."""
    cert, key = certificate_for("claude.ai")
    half = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{"
    release = threading.Event()
    with tempfile.TemporaryDirectory() as folder:
        chain, private = Path(folder) / "chain.pem", Path(folder) / "key.pem"
        chain.write_bytes(cert)
        private.write_bytes(key)
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(chain, private)
    client_context = ssl.create_default_context(cadata=cert.decode())
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]

    def stall() -> None:
        connection, _ = listener.accept()
        with server_context.wrap_socket(connection, server_side=True) as secured:
            secured.recv(4096)
            secured.send(half)
            release.wait(60)

    thread = threading.Thread(target=stall, daemon=True)
    thread.start()

    async def over_tls(address: str, host: str, request: bytes) -> bytes:
        return await exchange("127.0.0.1", host, request, port=port, context=client_context)

    started = time.monotonic()
    try:
        with pytest.raises(DocumentRefused):
            await fetch(URL, allowed=(), resolver=answers(PUBLIC), exchange=over_tls, within=1.0)
        assert time.monotonic() - started < 2.5
    finally:
        release.set()
        thread.join(5)
        listener.close()
