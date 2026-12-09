"""The egress proxy: plain HTTP to port 80 and CONNECT to port 443, for allowed hosts only.

Every byte a client sends comes from code under test, so the proxy reads requests strictly and
refuses anything it cannot read one way only. A request head is at most `MAX_HEAD` bytes, every
line ends with CRLF, header lines are never folded, and a request carrying Transfer-Encoding, or
more than one Content-Length, is refused, so that no request can be read two ways (smuggling).

A host must be a name, never an address, and must be on the allow list the runner gave the
client's address; it must also resolve to public addresses only, and the proxy connects to the
address it checked rather than looking the name up again. A client address with no allow list
may be a container that has just started, so its request waits up to `unknown_wait` seconds for
the runner's allow before it is refused. Every other refusal is immediate.

No allowed name may become a route to another site on the same server (domain fronting):

- Plain HTTP goes only to port 80. The proxy sends exactly one request upstream, in origin form,
  with the Host header set to the checked name, the client's Host and Proxy-* headers dropped,
  and with them the headers that name another host, such as X-Forwarded-Host and Forwarded,
  the body cut to its Content-Length, and `Connection: close`. It relays the response and
  closes.
- CONNECT goes only to port 443. After replying 200, the proxy reads the client's first TLS
  record before it connects upstream, and closes the connection unless the ClientHello in it
  names the CONNECT host and does not hide its real name with Encrypted Client Hello. It sends
  that record upstream first, then follows the records both ways until the server's
  ServerHello settles the handshake, holding any further ClientHello to the same checks, and
  then relays the rest untouched. `footfall.proxy.tls` says what this cannot stop.

The proxy listens only where the runner tells it: on its own address on each run's network,
for as long as that run lasts, so that no container on any other network can reach it. When the
runner revokes an address's allow list, every connection from that address is closed, open
tunnels included, so that nothing outlasts the list that allowed it. A connection idle for
`idle_timeout` seconds in both directions is closed, and connections are capped in all and per
client address. The proxy logs one line per decision, with the client's address, the run, the
host, the port and the outcome, and one when an allowed host could not be reached. It never
logs a path, a query string, a header value or a body.

So that no client can rotate earlier decisions out of the log by connecting, or being refused,
over and over, each client's lines for each run are written in full only up to a budget in
each window of `refusal_window` seconds. Each kind of line has its own budget, so that a flood
of one kind never uses up the lines kept for another: `routine_refusal_lines` for the 503 of a
connection or lookup bound and the policy's 403 for an unknown client or a host off the list,
the larger `other_refusal_lines` for every other refusal, such as a TLS hello that does not
match, `allowed_lines` for connections allowed, and `unreached_lines` for allowed hosts that
could not be reached. Past a budget nothing is dropped: lines are counted by host and outcome,
and written as one summary line for each, with its count and run, when the window closes, or
at once when the client's allow list is revoked.

Each run's names are looked up on a small pool of threads of its own, never on a pool that
runs share. It is made at the run's first lookup, and shut down when the run is revoked or once
the run holds neither an allow list nor a listener; a run the proxy no longer serves is given
none. A lookup's thread cannot be stopped, and one whose name server is slow or silent holds it
for as long as the system resolver waits, so a run that allows such a name can hold up only its
own lookups. A client's lookups in flight are bounded, and so are its run's. A lookup counts
from before it is queued until its thread returns, even when the request that asked for it has
given up waiting, and a request over a bound is refused with 503. Requests from one client for
a name already being looked up join that lookup, so that a burst of connections to one host
costs one thread.
"""

import asyncio
import contextlib
import functools
import http
import ipaddress
import logging
import re
import socket
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Final, Literal

from footfall.hosts import HostError, IPAddress, pooled_resolver, resolve_public, validate_host_name
from footfall.proxy.policy import (
    INVALID_HOST,
    UNKNOWN_CLIENT,
    Decision,
    Policy,
    canonical_address,
    check_run_id,
)
from footfall.proxy.tls import (
    HANDSHAKE,
    RECORD_HEADER,
    EncryptedClientHello,
    HandshakeError,
    ServerHellos,
    record_header,
    server_name,
)

__all__ = [
    "DEFAULT_PORT",
    "ESTABLISHED",
    "MAX_HEAD",
    "MAX_HEADERS",
    "Opener",
    "ProxyServer",
    "Resolve",
]

logger = logging.getLogger(__name__)

type Resolve = Callable[[str, int], Awaitable[str]]
type Opener = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]

DEFAULT_PORT: Final = 3128
MAX_HEAD: Final = 16 * 1024
MAX_HEADERS: Final = 100
ESTABLISHED: Final = b"HTTP/1.1 200 Connection established\r\n\r\n"

_HTTP_PORT: Final = 80
_TLS_PORT: Final = 443
_CHUNK: Final = 16 * 1024
_LINGER: Final = 1.0
_LINGER_BYTES: Final = 64 * 1024
_METHODS: Final = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT"})
_VERSIONS: Final = frozenset({"HTTP/1.0", "HTTP/1.1"})
_BODILESS: Final = frozenset({"GET", "HEAD"})
_TOKEN: Final = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_TARGET: Final = re.compile(r"[\x21-\x7e]+")
_HOST_CHARACTERS: Final = re.compile(r"[A-Za-z0-9.-]+")
_PORT: Final = re.compile(r"[0-9]{1,5}")
_LENGTH: Final = re.compile(r"[0-9]{1,15}")
# Control characters in a header value, the head being read as Latin-1: C0 but tab, DEL, and the
# C1 bytes 0x80 to 0x9F, which a server reading Latin-1 may take for a line break (0x85 is NEL).
_CONTROL: Final = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]")
_TOO_LARGE: Final = f"request headers are larger than {MAX_HEAD // 1024} KiB"
# Never passed upstream: hop-by-hop headers, the client's Host, Content-Length, which the
# proxy writes itself from the length it checked, and the headers some servers and the proxies
# in front of them read as the host asked for, which would let an allowed name front for
# another site on the same server.
_DROPPED: Final = frozenset(
    {
        "connection",
        "content-length",
        "forwarded",
        "host",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "x-forwarded-host",
        "x-forwarded-server",
        "x-host",
        "x-http-host-override",
        "x-original-host",
    }
)


class _Refusal(Exception):
    """A request the proxy refuses, with the status and one-line reason to send back.

    A routine refusal is one whose repeats the log may summarise.
    """

    def __init__(self, status: int, reason: str, *, routine: bool = False) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.routine = routine


@dataclass(frozen=True, slots=True)
class _Request:
    method: str
    host: str  # checked, in lower case
    port: int
    target: str  # origin form; empty for CONNECT
    version: str
    headers: tuple[tuple[str, str], ...]
    length: int | None  # the Content-Length, if the request has one


# ---------------------------------------------------------------- reading a request


def _host(text: str) -> str:
    """A host name from a request, checked; anything else, an address included, is refused."""
    if not _HOST_CHARACTERS.fullmatch(text):
        raise _Refusal(403, INVALID_HOST)
    try:
        return validate_host_name(text)
    except HostError:
        raise _Refusal(403, INVALID_HOST) from None


def _port(text: str) -> int:
    if not _PORT.fullmatch(text) or int(text) > 65535:
        raise _Refusal(400, "malformed port")
    return int(text)


def _headers(lines: list[str]) -> tuple[tuple[str, str], ...]:
    if len(lines) > MAX_HEADERS:
        raise _Refusal(431, f"more than {MAX_HEADERS} header lines")
    headers: list[tuple[str, str]] = []
    for line in lines:
        if line[:1] in (" ", "\t"):
            raise _Refusal(400, "folded header lines are not allowed")
        name, colon, value = line.partition(":")
        if not colon or not _TOKEN.fullmatch(name):
            raise _Refusal(400, "malformed header line")
        value = value.strip(" \t")
        if _CONTROL.search(value):
            raise _Refusal(400, "control character in a header value")
        headers.append((name, value))
    return tuple(headers)


def _canonical(name: str) -> str:
    """A header name as a server might read it: in lower case, with `_` as `-`, as CGI-style
    servers read it. Every check of a header name uses this form."""
    return name.lower().replace("_", "-")


def _content_length(method: str, headers: Iterable[tuple[str, str]]) -> int | None:
    """The request's Content-Length, refusing any framing that could be read two ways.

    A GET or HEAD with a body is refused too: a server that ignores such a body would read it
    as the next request (a CL.0 desync).
    """
    names = [_canonical(name) for name, _ in headers]
    lengths = [value for name, value in headers if _canonical(name) == "content-length"]
    if method in _BODILESS and ("transfer-encoding" in names or any(v != "0" for v in lengths)):
        raise _Refusal(400, f"a {method} request must not carry a body")
    if "transfer-encoding" in names:
        if lengths:
            raise _Refusal(
                400, "a request must not carry both Content-Length and Transfer-Encoding"
            )
        raise _Refusal(411, "Transfer-Encoding is not supported; send Content-Length")
    if not lengths:
        return None
    if len(lengths) > 1:
        raise _Refusal(400, "more than one Content-Length")
    if not _LENGTH.fullmatch(lengths[0]):
        raise _Refusal(400, "Content-Length must be a whole number")
    return int(lengths[0])


def _authority(target: str) -> tuple[str, int]:
    """The host and port of a CONNECT request's `host:port`."""
    host, colon, port = target.rpartition(":")
    if not colon:
        raise _Refusal(400, "CONNECT needs host:port")
    name = _host(host)
    return name, _port(port)


def _absolute(target: str) -> tuple[str, int, str]:
    """The host, port and origin form of an absolute `http://` request target."""
    if not _TARGET.fullmatch(target):
        raise _Refusal(400, "malformed request target")
    if target[:7].lower() != "http://":
        raise _Refusal(400, "only absolute http:// addresses are proxied; use CONNECT for https")
    rest = target[7:]
    if "#" in rest:
        raise _Refusal(400, "a request target must not carry a fragment")
    ends = [index for index in (rest.find("/"), rest.find("?")) if index != -1]
    end = min(ends, default=len(rest))
    authority, origin = rest[:end], rest[end:]
    if "@" in authority:
        raise _Refusal(400, "user information in the address is not allowed")
    if "[" in authority or "]" in authority:
        raise _Refusal(403, INVALID_HOST)
    host, colon, port = authority.partition(":")
    number = _port(port) if colon else _HTTP_PORT
    name = _host(host)
    # One leading slash: `//host/path` would read as another host to code that resolves the
    # path against a base address.
    origin = "/" + origin.lstrip("/")
    return name, number, origin


def _parse(head: bytes) -> _Request:
    """Read a request head, which ends with an empty line, or raise _Refusal."""
    if len(head) > MAX_HEAD:
        raise _Refusal(431, _TOO_LARGE)
    lines = head.decode("latin-1").removesuffix("\r\n\r\n").split("\r\n")
    if any("\r" in line or "\n" in line for line in lines):
        raise _Refusal(400, "every line must end with CRLF")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not all(parts):
        raise _Refusal(400, "malformed request line")
    method, target, version = parts
    if method not in _METHODS:
        raise _Refusal(405, "method not allowed")
    if version not in _VERSIONS:
        raise _Refusal(400, "only HTTP/1.0 and HTTP/1.1 are spoken")
    headers = _headers(lines[1:])
    length = _content_length(method, headers)
    if method == "CONNECT":
        if length is not None:
            raise _Refusal(400, "CONNECT must not carry a body")
        host, port = _authority(target)
        return _Request(method, host, port, "", version, headers, None)
    host, port, origin = _absolute(target)
    return _Request(method, host, port, origin, version, headers, length)


def _upstream_head(request: _Request) -> bytes:
    """The one request sent upstream: origin form, the checked Host, and `Connection: close`."""
    lines = [f"{request.method} {request.target} {request.version}", f"Host: {request.host}"]
    for name, value in request.headers:
        canonical = _canonical(name)
        if canonical not in _DROPPED and not canonical.startswith("proxy-"):
            lines.append(f"{name}: {value}")
    if request.length is not None:
        lines.append(f"Content-Length: {request.length}")
    lines.append("Connection: close")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


def _response(status: int, reason: str) -> bytes:
    body = f"footfall egress proxy: {reason}\n".encode()
    phrase = http.HTTPStatus(status).phrase
    head = (
        f"HTTP/1.1 {status} {phrase}\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    )
    return head.encode() + body


def _log(client: str, run_id: str | None, host: str, port: int | None, outcome: str) -> None:
    """One line per decision. `host` is a checked name or "-", never a client's raw text."""
    port_text = "-" if port is None else str(port)
    logger.info("%s run=%s host=%s port=%s %s", client, run_id or "-", host, port_text, outcome)


type Kind = Literal["routine refusals", "other refusals", "allowed connections", "unreached hosts"]
KINDS: Final[tuple[Kind, ...]] = (
    "routine refusals",
    "other refusals",
    "allowed connections",
    "unreached hosts",
)
# What a summary line counts, for each kind.
_COUNTED: Final[dict[Kind, str]] = {
    "routine refusals": "refusals",
    "other refusals": "refusals",
    "allowed connections": "connections",
    "unreached hosts": "connections",
}


@dataclass(eq=False)
class _Budget:
    """The lines of one kind a client has written for a run in a window, and what it holds."""

    kind: Kind  # for the lines that say what happened
    lines: int
    written: int = 0
    held: Counter[tuple[str, str]] = field(default_factory=Counter)  # by host and outcome
    others: int = 0  # held past MOST_HELD hosts and outcomes


@dataclass(eq=False)
class _Window:
    """One client's lines for one run, from the first until the window closes."""

    timer: asyncio.TimerHandle
    budgets: dict[Kind, _Budget]


class _DecisionLog:
    """Writes the proxy's decision lines, summarising what is past a budget.

    For each client and run, a window of `window` seconds starts with the first line. In it,
    as many lines of each kind as `lines` gives it are written in full. Past its budget a line
    is counted by host and outcome, for up to `MOST_HELD` of them and together for any more,
    and each count is written as one summary line when the window closes or the client is
    forgotten, under the run it belongs to. Every method runs on the event loop.
    """

    MOST_HELD: Final = 32

    def __init__(self, lines: Mapping[Kind, int], window: float) -> None:
        self._lines = dict(lines)
        self._window = window
        self._windows: dict[tuple[str, str | None], _Window] = {}  # by client and run

    def write(
        self,
        client: str,
        run_id: str | None,
        host: str,
        port: int | None,
        outcome: str,
        *,
        kind: Kind,
    ) -> None:
        key = (_client_key(client), run_id)
        window = self._windows.get(key)
        if window is None:
            timer = asyncio.get_running_loop().call_later(self._window, self._close, key)
            window = self._windows[key] = _Window(
                timer, {each: _Budget(each, self._lines[each]) for each in KINDS}
            )
        budget = window.budgets[kind]
        if budget.written < budget.lines:
            budget.written += 1
            if budget.written == budget.lines:
                outcome += (
                    f"; further {budget.kind} for this client and run are summarised"
                    f" for up to {self._window:g} s"
                )
            _log(client, run_id, host, port, outcome)
        elif (host, outcome) in budget.held or len(budget.held) < self.MOST_HELD:
            budget.held[host, outcome] += 1
        else:
            budget.others += 1

    def forget(self, client: str) -> None:
        """Write what is held for a client, under each run it was held for, and forget it."""
        key_client = _client_key(client)
        for key in [key for key in self._windows if key[0] == key_client]:
            self._close(key)

    def close(self) -> None:
        """Write everything held, as the proxy shuts down."""
        for key in list(self._windows):
            self._close(key)

    def _close(self, key: tuple[str, str | None]) -> None:
        window = self._windows.pop(key, None)
        if window is None:
            return
        window.timer.cancel()
        client, run_id = key
        for budget in window.budgets.values():
            counted = _COUNTED[budget.kind]
            for (host, outcome), count in budget.held.items():
                _log(client, run_id, host, None, f"summary of {count} more {counted}: {outcome}")
            if budget.others:
                _log(
                    client,
                    run_id,
                    "-",
                    None,
                    f"summary of {budget.others} more {budget.kind} for other hosts and outcomes",
                )


# ---------------------------------------------------------------- moving bytes


class _Activity:
    """When a connection last moved a byte in either direction, and waits bounded by that.

    A tunnel that streams in one direction only is not idle, so each wait is cut short only
    once neither direction has moved for the idle timeout.
    """

    def __init__(self, idle: float) -> None:
        self._idle = idle
        self._loop = asyncio.get_running_loop()
        self._last = self._loop.time()

    def touch(self) -> None:
        self._last = self._loop.time()

    async def within[T](self, step: Callable[[], Awaitable[T]]) -> T:
        while True:
            remaining = self._last + self._idle - self._loop.time()
            if remaining <= 0:
                raise TimeoutError("the connection was idle for too long")
            scope = asyncio.timeout(remaining)
            try:
                async with scope:
                    return await step()
            except TimeoutError:
                if not scope.expired():
                    raise
                # The other direction may have moved meanwhile, so look again.


async def _pump(
    source: asyncio.StreamReader,
    sink: asyncio.StreamWriter,
    activity: _Activity,
    limit: int | None = None,
) -> None:
    """Copy bytes until the source ends, or until `limit` bytes if one is given.

    When the source ends, the sink is half-closed, so the other side learns that nothing more
    is coming and can still answer.
    """
    remaining = limit
    while remaining is None or remaining > 0:
        size = _CHUNK if remaining is None else min(remaining, _CHUNK)
        data = await activity.within(functools.partial(source.read, size))
        if not data:
            _pass_end(sink)
            return
        activity.touch()
        if remaining is not None:
            remaining -= len(data)
        sink.write(data)
        await activity.within(sink.drain)
        activity.touch()


def _pass_end(sink: asyncio.StreamWriter) -> None:
    """Half-close `sink`, as its source did."""
    if sink.can_write_eof() and not sink.is_closing():
        sink.write_eof()


class _TunnelRefused(Exception):
    """A tunnel closed for something it carried; the message is the reason to log."""


# How a relay is expected to end, besides finishing: cancelled, a peer gone or quiet, or a
# refusal that the tunnel logs itself.
_EXPECTED_ENDS: Final = (
    asyncio.CancelledError,
    OSError,
    TimeoutError,
    asyncio.IncompleteReadError,
    _TunnelRefused,
)


async def _finish(client: str, tasks: Iterable[asyncio.Task[None]]) -> list[object]:
    """Cancel tasks and collect their outcomes, so that none is left unretrieved.

    An outcome nobody expected is a bug in the proxy, so it is logged with its traceback, as
    on the path that serves requests; the bytes relayed never are.
    """
    tasks = list(tasks)
    for task in tasks:
        task.cancel()
    outcomes: list[object] = await asyncio.gather(*tasks, return_exceptions=True)
    for outcome in outcomes:
        if isinstance(outcome, BaseException) and not isinstance(outcome, _EXPECTED_ENDS):
            logger.error("the proxy failed unexpectedly relaying for %s", client, exc_info=outcome)
    return outcomes


def _hello_refusal(record: bytes, host: str) -> str | None:
    """Why a ClientHello record may not pass for the CONNECT host `host`; None if it may."""
    try:
        name = server_name(record)
    except EncryptedClientHello as error:
        return str(error)
    except HandshakeError as error:
        return f"not a TLS ClientHello the proxy can read ({error})"
    if name is None:
        return "the TLS ClientHello names no server"
    if name.lower() != host:
        return "the TLS server name is not the CONNECT host"
    return None


async def _read_record(
    reader: asyncio.StreamReader, activity: _Activity, side: str
) -> tuple[int, bytes] | None:
    """One whole TLS record, with its content type, or None if the stream ended cleanly.

    Raises _TunnelRefused for anything that is not a record the proxy can read.
    """
    stopped = f"the {side} stopped inside a TLS record"
    try:
        header = await activity.within(functools.partial(reader.readexactly, RECORD_HEADER))
    except asyncio.IncompleteReadError as error:
        if error.partial:
            raise _TunnelRefused(stopped) from None
        return None  # the end, between records
    try:
        content_type, length = record_header(header)
    except HandshakeError as error:
        raise _TunnelRefused(f"the {side} sent a record the proxy cannot read ({error})") from None
    try:
        payload = await activity.within(functools.partial(reader.readexactly, length))
    except asyncio.IncompleteReadError:
        raise _TunnelRefused(stopped) from None
    activity.touch()
    return content_type, header + payload


async def _check_client(
    reader: asyncio.StreamReader,
    sink: asyncio.StreamWriter,
    host: str,
    hellos: ServerHellos,
    activity: _Activity,
) -> None:
    """Relay the client's records, holding each ClientHello to the checks of the first, until
    the server's ServerHello settles the handshake; then relay the rest untouched."""
    while not hellos.settled:
        read = await _read_record(reader, activity, "client")
        if read is None:
            _pass_end(sink)
            return
        content_type, record = read
        if content_type == HANDSHAKE and not hellos.settled:
            reason = _hello_refusal(record, host)
            if reason is not None:
                raise _TunnelRefused(reason)
        sink.write(record)
        await activity.within(sink.drain)
        activity.touch()
    await _pump(reader, sink, activity)


async def _follow_server(
    reader: asyncio.StreamReader,
    sink: asyncio.StreamWriter,
    hellos: ServerHellos,
    activity: _Activity,
) -> None:
    """Relay the server's records, following its handshake until a ServerHello settles it;
    then relay the rest untouched. Each record is judged before it is relayed, so the client
    cannot answer a ServerHello the proxy has not yet seen."""
    while not hellos.settled:
        read = await _read_record(reader, activity, "server")
        if read is None:
            _pass_end(sink)
            return
        content_type, record = read
        if content_type == HANDSHAKE:
            try:
                hellos.feed(record[RECORD_HEADER:])
            except HandshakeError as error:
                raise _TunnelRefused(
                    f"the server's handshake cannot be followed ({error})"
                ) from None
        sink.write(record)
        await activity.within(sink.drain)
        activity.touch()
    await _pump(reader, sink, activity)


async def _linger(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Half-close, then read and drop what the client still sends, briefly and boundedly.

    Closing a socket that holds unread bytes resets the connection, which can destroy the
    reply before the client reads it.
    """
    with contextlib.suppress(OSError, RuntimeError, TimeoutError):
        if writer.can_write_eof() and not writer.is_closing():
            writer.write_eof()
        async with asyncio.timeout(_LINGER):
            left = _LINGER_BYTES
            while left > 0:
                chunk = await reader.read(min(left, _CHUNK))
                if not chunk:
                    return
                left -= len(chunk)


async def _open_upstream(
    address: str, port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection(address, port, limit=_CHUNK)


# ---------------------------------------------------------------- the server


def _client_key(ip: str) -> str:
    """A client's address in the form the policy keys it by, or the text itself if it is not
    an address."""
    try:
        return canonical_address(ip)
    except ValueError:
        return ip


async def _awaited[T](awaitable: Awaitable[T]) -> T:
    return await awaitable


async def _look_up(
    pool: ThreadPoolExecutor, host: str, port: int, own: frozenset[IPAddress] = frozenset()
) -> str:
    """Resolve `host` with the system resolver on a run's pool, to public addresses only and
    none of the server's `own`."""
    try:
        return await resolve_public(host, port, resolver=pooled_resolver(pool), own=own)
    except RuntimeError:
        # The pool was shut down, as its run was revoked, before this lookup was queued. The
        # name was never looked up, so this is no refusal of the name.
        raise _Refusal(
            403, f"{host} was not looked up, as its run has ended", routine=True
        ) from None


def _add[K](counts: dict[K, int], key: K, change: int) -> None:
    """Change a count, keeping only counts above zero."""
    count = counts.get(key, 0) + change
    if count > 0:
        counts[key] = count
    else:
        counts.pop(key, None)


class ProxyServer:
    """Serves the egress proxy for the allow lists held in `policy`.

    `resolve` turns a checked name into the one public address to connect to; it raises
    HostError for a name that does not resolve to public addresses only. By default it is
    `resolve_public` on the system resolver, run for each run on a pool of `lookup_threads`
    threads of the run's own, and it refuses every address in `own`, the server's own.
    `open_upstream` connects to an address and port. Tests replace both, so that they stay on
    loopback. `port` is the port each run's listener opens, on the address `listen` is given.

    The connection bounds: `max_connections` in all, `max_per_client` for one address, and
    `max_per_run` open at once for one run, so that a run cannot starve the others. The clients
    the proxy cannot place in a run, which have no allow list, share one pool of `unknown_pool`.
    The runner starts a container before it allows the container's address, so a container's
    first connections can land in the pool and wait there, up to `unknown_wait`, for its list;
    the pool's size bounds every connection waiting for a list, across all runs at once. A
    connection keeps the place it took when it arrived: one placed in the pool whose client
    then gets a list is served under its run but counted against the pool until it closes.
    A connection takes its place when it arrives and gives it back when it closes, however it
    ends. Over a bound it is refused with the routine 503.

    The lookup bounds: a client may have `max_lookups_per_client` names being looked up at
    once, and all of a run's clients `max_lookups_per_run`. An allow list names a few hosts,
    and requests for a name already being looked up join that lookup, so 8 is well above what
    an app or a browser loading a page needs. A run's pool has as many threads as the run may
    have lookups, 16, so its lookups never wait for one another; a thread blocked in a lookup
    costs little, and the pool makes its threads only as its lookups need them.
    """

    def __init__(
        self,
        policy: Policy,
        resolve: Resolve | None = None,
        *,
        port: int = DEFAULT_PORT,
        idle_timeout: float = 60.0,
        unknown_wait: float = 3.0,
        unknown_poll: float = 0.1,
        max_connections: int = 512,
        max_per_client: int = 128,
        max_per_run: int = 256,
        unknown_pool: int = 16,
        max_lookups_per_client: int = 8,
        max_lookups_per_run: int = 16,
        routine_refusal_lines: int = 20,
        other_refusal_lines: int = 100,
        allowed_lines: int = 100,
        unreached_lines: int = 100,
        refusal_window: float = 60.0,
        lookup_threads: int = 16,
        open_upstream: Opener = _open_upstream,
        own: frozenset[IPAddress] = frozenset(),
    ) -> None:
        if idle_timeout <= 0 or unknown_poll <= 0 or unknown_wait < 0:
            raise ValueError(
                "idle_timeout and unknown_poll must be positive, unknown_wait not less"
            )
        if max_connections < 1 or max_per_client < 1 or max_per_run < 1 or unknown_pool < 1:
            raise ValueError(
                "max_connections, max_per_client, max_per_run and unknown_pool must be at least 1"
            )
        if max_lookups_per_client < 1 or max_lookups_per_run < 1 or lookup_threads < 1:
            raise ValueError("the lookup bounds and lookup_threads must be at least 1")
        budgets: dict[Kind, int] = {
            "routine refusals": routine_refusal_lines,
            "other refusals": other_refusal_lines,
            "allowed connections": allowed_lines,
            "unreached hosts": unreached_lines,
        }
        if min(budgets.values()) < 1 or refusal_window <= 0:
            raise ValueError("the log's budgets must be at least 1, refusal_window positive")
        if resolve is not None and own:
            raise ValueError("own applies to the default resolver, so it cannot go with resolve")
        if not 0 <= port <= 65535:
            raise ValueError("port must be from 0 to 65535")
        self._policy = policy
        self._port = port
        self._listeners: dict[str, tuple[str, asyncio.Server]] = {}  # address -> run, server
        self._listening = asyncio.Lock()
        self._own = own
        self._resolve = resolve  # None: the system resolver, on each run's own pool
        self._lookup_threads = lookup_threads
        self._lookup_pools: dict[str, ThreadPoolExecutor] = {}  # by run
        self._max_lookups_per_client = max_lookups_per_client
        self._max_lookups_per_run = max_lookups_per_run
        self._decisions = _DecisionLog(budgets, refusal_window)
        # Lookups in flight, by run, client, name and port, and how many each of a run's clients
        # and each run holds. A client is counted with its run, so that a run given an address
        # another run held starts with nothing counted against it.
        self._lookups: dict[tuple[str, str, str, int], asyncio.Task[str]] = {}
        self._lookups_by_client: dict[tuple[str, str], int] = {}
        self._lookups_by_run: dict[str, int] = {}
        self._idle = idle_timeout
        self._unknown_wait = unknown_wait
        self._unknown_poll = unknown_poll
        self._max_connections = max_connections
        self._max_per_client = max_per_client
        self._max_per_run = max_per_run
        # The runner starts a container before it allows its address, so a container's first
        # connections can land in this pool before its list exists. The pool bounds all of them,
        # for every run together.
        self._unknown_pool = unknown_pool
        self._open_upstream = open_upstream
        self._open = 0
        self._per_client: dict[str, int] = {}
        # Connections open by run; those of clients with no allow list are counted under None.
        self._per_run: dict[str | None, int] = {}
        # The task serving each connection, with its client's address in canonical form.
        self._serving: dict[asyncio.Task[None], str] = {}

    @property
    def policy(self) -> Policy:
        """The allow lists this proxy serves."""
        return self._policy

    @property
    def connections(self) -> int:
        """How many client connections are being served."""
        return self._open

    async def start(self, host: str, port: int) -> asyncio.Server:
        """Listen on `host` and `port`; the caller serves and closes the server it returns.

        Tests use it to listen on loopback. The proxy itself listens through `listen` alone.
        """
        return await asyncio.start_server(self._handle, host, port, limit=MAX_HEAD)

    # ------------------------------------------------------------ listeners

    async def listen(self, ip: str, run_id: str) -> None:
        """Accept connections at `ip`, on the proxy's port, for the run `run_id`, and open the
        run's record of hosts once the listener is up.

        `ip` is the proxy's own address on the run's network, so that only that network's
        containers can reach the listener. Listening again where the same run listens is
        harmless. Raises ValueError, opening nothing, for a bad address or run id, for an
        address that means every interface, for an address another run listens on, and for an
        address the proxy cannot listen on, with the operating system's reason.
        """
        address = canonical_address(ip)
        check_run_id(run_id)
        parsed = ipaddress.ip_address(address)
        if parsed.is_unspecified:
            raise ValueError(f"{address} means every interface; name the run's own address")
        async with self._listening:
            held = self._listeners.get(address)
            if held is not None:
                if held[0] != run_id:
                    raise ValueError(f"another run already listens on {address}")
                return
            # Bound here rather than by asyncio, which drops the system's reason for an address
            # this host does not have.
            family = socket.AF_INET6 if parsed.version == 6 else socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((address, self._port))
                server = await asyncio.start_server(self._handle, sock=sock, limit=MAX_HEAD)
            except OSError as error:
                sock.close()
                reason = error.strerror or str(error)
                raise ValueError(
                    f"could not listen on {address} port {self._port}: {reason}"
                ) from None
            self._listeners[address] = (run_id, server)
            self._policy.open(run_id)

    async def close_run(self, run_id: str) -> int:
        """Stop listening wherever a run listens, and shut its lookup pool down. Returns how
        many listeners closed."""
        pool = self._lookup_pools.pop(run_id, None)
        if pool is not None:
            # Threads blocked in a lookup cannot be stopped; they end when the resolver gives up.
            pool.shutdown(wait=False, cancel_futures=True)
        async with self._listening:
            addresses = [key for key, (owner, _) in self._listeners.items() if owner == run_id]
            for address in addresses:
                _, server = self._listeners.pop(address)
                server.close()  # frees the address at once; connections are left to their run
        return len(addresses)

    def runs(self) -> list[str]:
        """Every run the proxy holds something for: an allow list, a listener or a lookup pool."""
        listening = {owner for owner, _ in self._listeners.values()}
        return sorted(self._policy.runs() | listening | set(self._lookup_pools))

    def release_if_gone(self, run_id: str) -> bool:
        """Shut a run's lookup pool down if the run holds neither an allow list nor a
        listener, as once its last address is revoked; whether it did."""
        if self._serves(run_id):
            return False
        pool = self._lookup_pools.pop(run_id, None)
        if pool is None:
            return False
        pool.shutdown(wait=False, cancel_futures=True)
        return True

    def _serves(self, run_id: str) -> bool:
        listening = any(owner == run_id for owner, _ in self._listeners.values())
        return listening or run_id in self._policy.runs()

    async def close(self) -> None:
        """Stop listening everywhere, and write what the refusal log holds, as the proxy shuts
        down."""
        async with self._listening:
            for _, server in self._listeners.values():
                server.close()
            self._listeners.clear()
        for pool in self._lookup_pools.values():
            pool.shutdown(wait=False, cancel_futures=True)
        self._lookup_pools.clear()
        self._decisions.close()

    # ------------------------------------------------------------ connections

    def _admit(self, client: str, run_id: str | None) -> bool:
        count = self._per_client.get(client, 0)
        cap = self._max_per_run if run_id is not None else self._unknown_pool
        if (
            self._open >= self._max_connections
            or count >= self._max_per_client
            or self._per_run.get(run_id, 0) >= cap
        ):
            return False
        self._open += 1
        self._per_client[client] = count + 1
        _add(self._per_run, run_id, 1)
        return True

    def _release(self, client: str, run_id: str | None) -> None:
        self._open -= 1
        count = self._per_client[client] - 1
        if count:
            self._per_client[client] = count
        else:
            del self._per_client[client]
        _add(self._per_run, run_id, -1)

    def drop(self, ip: str) -> int:
        """Close every connection from the client at `ip`, as its allow list is revoked, and
        return how many there were. Each closes as its task is cancelled. What the refusal log
        holds for the client is written first, under the run it belongs to."""
        self._decisions.forget(ip)
        key = _client_key(ip)
        tasks = [task for task, client in self._serving.items() if client == key]
        for task in tasks:
            task.cancel()
        return len(tasks)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        client = str(peer[0]) if isinstance(peer, tuple) and peer else ""
        # The run is the one the client's allow list belongs to when the connection arrives, and
        # the connection keeps its place there, or in the pool of clients with no list, until
        # it closes, whatever the policy says by then.
        placed = self._policy.run_of(client)
        if not self._admit(client, placed):
            # Closed without reading or lingering, so that a flood holds nothing open.
            where = (
                f"run {placed} (cap of {self._max_per_run})"
                if placed is not None
                else f"clients with no allow list (cap of {self._unknown_pool})"
            )
            self._decisions.write(
                client,
                placed,
                "-",
                None,
                f"refused (503): too many connections for {where}",
                kind="routine refusals",
            )
            writer.write(_response(503, "too many connections"))
            writer.close()
            return
        task = asyncio.current_task()
        if task is not None:
            self._serving[task] = _client_key(client)
        try:
            await self._serve(client, reader, writer)
        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            pass  # the client or the upstream went away, or went quiet
        except Exception:
            # Nothing from the request is logged: it may carry a secret in a header or body.
            logger.exception("the proxy failed unexpectedly serving %s", client)
        finally:
            try:
                if task is None or not task.cancelling():
                    await _linger(reader, writer)
            finally:
                writer.close()
                self._release(client, placed)
                if task is not None:
                    self._serving.pop(task, None)

    async def _serve(
        self, client: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        run_id: str | None = None
        host, port = "-", None
        try:
            try:
                async with asyncio.timeout(self._idle):
                    head = await reader.readuntil(b"\r\n\r\n")
            except asyncio.LimitOverrunError:
                raise _Refusal(431, _TOO_LARGE) from None
            except asyncio.IncompleteReadError:
                return  # the client left before it finished a request
            except TimeoutError:
                raise _Refusal(408, "no request arrived in time") from None
            request = _parse(head)
            host, port = request.host, request.port
            if request.method == "CONNECT" and request.port != _TLS_PORT:
                self._refuse_port(client, request.host)
                raise _Refusal(403, "CONNECT is allowed only to port 443")
            if request.method != "CONNECT" and request.port != _HTTP_PORT:
                self._refuse_port(client, request.host)
                raise _Refusal(403, "plain HTTP is allowed only to port 80")
            decision = await self._decide(client, request.host, request.port)
            run_id = decision.run_id
            if not decision.allowed or run_id is None:
                if decision.off_list and run_id is not None:
                    self._policy.refuse(run_id, request.host)
                routine = decision.reason == UNKNOWN_CLIENT or decision.off_list
                raise _Refusal(403, decision.reason, routine=routine)
            address = await self._resolved(client, run_id, request.host, request.port)
        except _Refusal as refusal:
            self._decisions.write(
                client,
                run_id,
                host,
                port,
                f"refused ({refusal.status}): {refusal.reason}",
                kind="routine refusals" if refusal.routine else "other refusals",
            )
            writer.write(_response(refusal.status, refusal.reason))
            async with asyncio.timeout(self._idle):
                await writer.drain()
            return
        if request.method == "CONNECT":
            await self._tunnel(client, run_id, request, address, reader, writer)
        else:
            self._decisions.write(client, run_id, host, port, "allowed", kind="allowed connections")
            await self._forward(client, run_id, request, address, reader, writer)

    def _refuse_port(self, client: str, host: str) -> None:
        """Record a checked name as refused to the client's run when the client asked for it on
        a port the proxy does not allow. Only a client that holds an allow list now has a run.
        The proxy does not wait for one that has none, and records nothing for it."""
        run_id = self._policy.run_of(client)
        if run_id is not None:
            self._policy.refuse(run_id, host)

    async def _decide(self, client: str, host: str, port: int) -> Decision:
        """The policy's decision, waiting a little for the allow of a client not yet known."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._unknown_wait
        decision = self._policy.decide(client, host, port)
        while decision.run_id is None and loop.time() < deadline:
            await asyncio.sleep(min(self._unknown_poll, deadline - loop.time()))
            decision = self._policy.decide(client, host, port)
        return decision

    async def _resolved(self, client: str, run_id: str, host: str, port: int) -> str:
        lookup = self._lookup(client, run_id, host, port)
        try:
            async with asyncio.timeout(self._idle):
                # Shielded, so that giving up the wait leaves the lookup counted until it ends.
                return await asyncio.shield(lookup)
        except HostError:
            self._policy.refuse(run_id, host)
            raise _Refusal(403, f"{host} does not resolve to public addresses only") from None
        except TimeoutError:
            raise _Refusal(504, f"{host} did not resolve in time") from None

    def _lookup(self, client: str, run_id: str, host: str, port: int) -> asyncio.Task[str]:
        """The client's lookup of `host` in flight, or a new one if the bounds allow it.

        A new lookup is counted against the client and its run before it is queued, and the
        count is given back only when the lookup ends, which for the system resolver is when its
        thread returns.
        """
        key = (run_id, client, host, port)
        lookup = self._lookups.get(key)
        if lookup is not None:
            return lookup
        if self._resolve is None and run_id not in self._lookup_pools and not self._serves(run_id):
            # Decided before its run was revoked: a pool made now would never be shut down.
            raise _Refusal(403, f"run {run_id} is no longer served", routine=True)
        if self._lookups_by_client.get((run_id, client), 0) >= self._max_lookups_per_client:
            raise _Refusal(503, "too many name lookups in flight for this client", routine=True)
        if self._lookups_by_run.get(run_id, 0) >= self._max_lookups_per_run:
            raise _Refusal(503, "too many name lookups in flight for this run", routine=True)
        _add(self._lookups_by_client, (run_id, client), 1)
        _add(self._lookups_by_run, run_id, 1)
        if self._resolve is not None:
            lookup = asyncio.create_task(_awaited(self._resolve(host, port)))
        else:
            lookup = asyncio.create_task(_look_up(self._lookup_pool(run_id), host, port, self._own))
        self._lookups[key] = lookup
        lookup.add_done_callback(functools.partial(self._looked_up, key))
        return lookup

    def _lookup_pool(self, run_id: str) -> ThreadPoolExecutor:
        """The run's own lookup pool, made at its first lookup."""
        pool = self._lookup_pools.get(run_id)
        if pool is None:
            pool = self._lookup_pools[run_id] = ThreadPoolExecutor(
                self._lookup_threads, thread_name_prefix=f"footfall-lookup-{run_id}"
            )
        return pool

    def _looked_up(self, key: tuple[str, str, str, int], lookup: asyncio.Task[str]) -> None:
        del self._lookups[key]
        run_id, client, _, _ = key
        _add(self._lookups_by_client, (run_id, client), -1)
        _add(self._lookups_by_run, run_id, -1)
        if not lookup.cancelled():
            lookup.exception()  # retrieved here, as every waiter may have given up

    async def _connect(
        self, client: str, run_id: str, host: str, address: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
        try:
            async with asyncio.timeout(self._idle):
                return await self._open_upstream(address, port)
        except (OSError, TimeoutError) as error:
            outcome = f"could not reach: {type(error).__name__}"
            self._decisions.write(client, run_id, host, port, outcome, kind="unreached hosts")
            return None

    # ------------------------------------------------------------ plain HTTP

    async def _forward(
        self,
        client: str,
        run_id: str,
        request: _Request,
        address: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        upstream = await self._connect(client, run_id, request.host, address, request.port)
        if upstream is None:
            writer.write(_response(502, f"could not reach {request.host}"))
            async with asyncio.timeout(self._idle):
                await writer.drain()
            return
        self._policy.record(run_id, request.host)
        upstream_reader, upstream_writer = upstream
        try:
            activity = _Activity(self._idle)
            upstream_writer.write(_upstream_head(request))
            await activity.within(upstream_writer.drain)
            # The body goes up while the response comes down, so that a server that answers
            # `Expect: 100-continue`, or answers early, is relayed at once. Nothing the client
            # sends after its Content-Length is ever read.
            upload = asyncio.create_task(
                _pump(reader, upstream_writer, activity, request.length or 0)
            )
            try:
                await _pump(upstream_reader, writer, activity)
            finally:
                await _finish(client, [upload])
        finally:
            upstream_writer.close()

    # ------------------------------------------------------------ CONNECT

    async def _tunnel(
        self,
        client: str,
        run_id: str,
        request: _Request,
        address: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        writer.write(ESTABLISHED)
        try:
            async with asyncio.timeout(self._idle):
                await writer.drain()
                header = await reader.readexactly(RECORD_HEADER)
                _, length = record_header(header)
                record = header + await reader.readexactly(length)
            refusal = _hello_refusal(record, request.host)
        except HandshakeError as error:
            refusal = f"not a TLS ClientHello the proxy can read ({error})"
        except (asyncio.IncompleteReadError, TimeoutError):
            refusal = "no TLS ClientHello arrived"
        if refusal is not None:
            self._decisions.write(
                client,
                run_id,
                request.host,
                request.port,
                f"refused: {refusal}",
                kind="other refusals",
            )
            return
        self._decisions.write(
            client, run_id, request.host, request.port, "allowed", kind="allowed connections"
        )
        upstream = await self._connect(client, run_id, request.host, address, request.port)
        if upstream is None:
            return
        self._policy.record(run_id, request.host)
        upstream_reader, upstream_writer = upstream
        try:
            activity = _Activity(self._idle)
            upstream_writer.write(record)
            await activity.within(upstream_writer.drain)
            hellos = ServerHellos()
            tasks = [
                asyncio.create_task(
                    _check_client(reader, upstream_writer, request.host, hellos, activity)
                ),
                asyncio.create_task(_follow_server(upstream_reader, writer, hellos, activity)),
            ]
            # A side that ends cleanly has half-closed the other, which may still answer, so the
            # tunnel lasts until both have ended. A refusal, a failure or the idle timeout ends
            # both at once.
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
            finally:
                outcomes = await _finish(client, tasks)
            for outcome in outcomes:
                if isinstance(outcome, _TunnelRefused):
                    self._decisions.write(
                        client,
                        run_id,
                        request.host,
                        request.port,
                        f"refused: {outcome}",
                        kind="other refusals",
                    )
        finally:
            upstream_writer.close()
