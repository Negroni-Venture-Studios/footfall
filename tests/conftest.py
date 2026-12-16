"""Shared fixtures."""

import asyncio
import ipaddress
import os
import shutil
import socket
import sqlite3
import tempfile
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from asgiref.sync import sync_to_async
from playwright.async_api import Browser, ProxySettings, async_playwright

# Before footfall.db is imported: the databases' settings read these when they load, and no
# test may be left to reach the defaults under /var/lib, where a real database may be.
UNUSED_DATABASE = Path(tempfile.gettempdir()) / "footfall-tests-unused.sqlite3"
os.environ["FOOTFALL_DATABASE"] = str(UNUSED_DATABASE)
UNUSED_WEB_DATABASE = Path(tempfile.gettempdir()) / "footfall-tests-unused-web.sqlite3"
os.environ["FOOTFALL_WEB_DATABASE"] = str(UNUSED_WEB_DATABASE)
# A key for signing sessions, which Django reads when the settings load.
os.environ["FOOTFALL_SECRET_KEY"] = "test-only-key-" + "0123456789abcdef" * 4

from django.db import connections  # noqa: E402

from footfall import db  # noqa: E402
from tests.app_server import AppServer  # noqa: E402
from tests.fake_api import Api  # noqa: E402

LOOPBACK = {"127.0.0.1", "::1"}
# The names a test may look up, which the system answers from its hosts file.
LOOPBACK_NAMES = {"", "localhost"}
# Host names the browser tests use for "somewhere else". Chromium resolves them to the
# second server and every other name to nothing. WebKit sends every host but this machine to
# the second server as its proxy. Either way a browser test reaches no network even when the
# code under test lets a request through.
OTHER_HOSTS = ("evil.test", "assets.test")


def _check(sock: socket.socket, address: Any) -> None:
    """Raise unless the address is a Unix socket or loopback."""
    if sock.family == socket.AF_UNIX:
        return
    host = address[0] if isinstance(address, tuple) else address
    if host not in LOOPBACK:
        raise OSError(f"network blocked in tests: {host}")


def _check_name(host: Any) -> None:
    """Raise unless looking up `host` needs no resolver: no name at all, localhost, or an
    address written out, which is checked again when it is connected or sent to."""
    name = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host or "")
    if name.rstrip(".").lower() in LOOPBACK_NAMES:
        return
    try:
        ipaddress.ip_address(name.split("%", 1)[0])
    except ValueError:
        raise socket.gaierror(socket.EAI_NONAME, f"name lookups blocked in tests: {name}") from None


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reaches the internet from the test process: only loopback and Unix sockets
    may be connected or sent to, and only localhost and written-out addresses looked up.

    Four ways a socket reaches another are guarded: `connect`, and `connect_ex`, which
    returns an error number instead of raising, and `sendto` and `sendmsg`, which send a
    datagram without connecting. A refused `connect_ex` raises all the same, so that no
    caller mistakes the refusal for an ordinary failure to connect. Of the ways to look a
    name up, `getaddrinfo` is guarded, which asyncio and `socket.create_connection` use; a
    refused lookup raises `socket.gaierror`, as a name that does not resolve would. The
    older `gethostbyname` and its kin are not guarded, and nor are the programs the tests
    start, such as git and the browsers; the browsers are given name rules of their own.
    """
    real_connect: Callable[[socket.socket, Any], None] = socket.socket.connect
    real_connect_ex: Callable[[socket.socket, Any], int] = socket.socket.connect_ex
    real_sendto: Callable[..., int] = socket.socket.sendto
    real_sendmsg: Callable[..., int] = socket.socket.sendmsg
    real_getaddrinfo: Callable[..., Any] = socket.getaddrinfo

    def guarded(self: socket.socket, address: Any) -> None:
        _check(self, address)
        return real_connect(self, address)

    def guarded_ex(self: socket.socket, address: Any) -> int:
        _check(self, address)
        return real_connect_ex(self, address)

    def guarded_sendto(self: socket.socket, data: Any, *rest: Any) -> int:
        if rest:  # sendto(data, address) or sendto(data, flags, address)
            _check(self, rest[-1])
        return real_sendto(self, data, *rest)

    def guarded_sendmsg(self: socket.socket, *arguments: Any, **options: Any) -> int:
        address = options.get("address", arguments[3] if len(arguments) > 3 else None)
        if address is not None:
            _check(self, address)
        return real_sendmsg(self, *arguments, **options)

    def guarded_getaddrinfo(host: Any, *arguments: Any, **options: Any) -> Any:
        _check_name(host)
        return real_getaddrinfo(host, *arguments, **options)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_ex)
    monkeypatch.setattr(socket.socket, "sendto", guarded_sendto)
    monkeypatch.setattr(socket.socket, "sendmsg", guarded_sendmsg)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)


@pytest.fixture
def app_server() -> Iterator[AppServer]:
    """The app under test, on 127.0.0.1."""
    with AppServer() as server:
        yield server


@pytest.fixture
def other_server() -> Iterator[AppServer]:
    """Every other host: the browser's names in OTHER_HOSTS all lead here."""
    with AppServer() as server:
        yield server


@pytest.fixture
async def loopback_browser(
    request: pytest.FixtureRequest, other_server: AppServer
) -> AsyncIterator[Browser]:
    """A local browser whose requests never leave this machine: Chromium, or WebKit for a
    test that passes this fixture "webkit" with `indirect=True`.

    Chromium sends the names in OTHER_HOSTS to `other_server` and fails to resolve every
    other name. WebKit has no such rules. It takes `other_server` as its proxy for every host
    instead. Both reach 127.0.0.1 and localhost directly. WebKit also reaches ::1 directly.
    Chromium's rules refuse it.
    """
    engine = getattr(request, "param", "chromium")
    if engine not in ("chromium", "webkit"):
        raise ValueError(f"no such browser engine: {engine!r}")
    rules = [f"MAP {host} 127.0.0.1:{other_server.port}" for host in OTHER_HOSTS]
    rules += ["MAP * ~NOTFOUND", "EXCLUDE 127.0.0.1", "EXCLUDE localhost"]
    async with async_playwright() as playwright:
        if engine == "webkit":
            proxy: ProxySettings = {
                "server": f"http://127.0.0.1:{other_server.port}",
                # WebKit on macOS reads [::1]. On Linux Playwright passes each entry to WebKit
                # as an ignored host, which writes the address without brackets.
                "bypass": "127.0.0.1,localhost,[::1],::1",
            }
            browser = await playwright.webkit.launch(proxy=proxy)
        else:
            browser = await playwright.chromium.launch(
                args=[f"--host-resolver-rules={', '.join(rules)}"]
            )
        try:
            yield browser
        finally:
            await browser.close()


@pytest.fixture
async def api() -> AsyncIterator[Api]:
    """A stand-in for the Messages API; see `tests/fake_api.py`."""
    fake = Api()
    try:
        yield fake
    finally:
        await fake.close()


@pytest.fixture
def no_umask() -> Iterator[None]:
    """A umask of 0 for the test, so that a file's mode is the one Footfall asked for."""
    old = os.umask(0)
    try:
        yield
    finally:
        os.umask(old)


def forget_the_database() -> None:
    """Close this thread's connections and point the default one at no test's file."""
    connections.close_all()
    # A stray ORM call after a test must not reconnect to that test's file.
    connections["default"].settings_dict["NAME"] = str(UNUSED_DATABASE)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Path]:
    """A fresh run database, migrated for the `runs` app, in a file of the test's own, closed
    afterwards."""
    file = tmp_path / "footfall.sqlite3"
    db.setup(file, "runs")
    try:
        yield file
    finally:
        forget_the_database()


@pytest.fixture(scope="session")
def migrated_web_database(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """A web database migrated once for the whole session, which each test copies. Migrating
    the web process's five apps for every test would make the web tests slow."""
    file = tmp_path_factory.mktemp("web-template") / "template.sqlite3"
    db.setup(file, "web")
    connections.close_all()
    # The write-ahead log is folded into the file, so that a copy of the file alone is whole.
    with sqlite3.connect(file) as connection:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.close()
    try:
        yield file
    finally:
        forget_the_database()


@pytest.fixture
def web_database(tmp_path: Path, migrated_web_database: Path) -> Iterator[Path]:
    """A fresh web database, migrated for the web process's apps, in a file of the test's own,
    closed afterwards. Only one database is open at a time: a test has this or `database`."""
    file = tmp_path / "footfall-web.sqlite3"
    shutil.copyfile(migrated_web_database, file)
    db.setup(file, "web")  # finds every migration applied, and sets the file's mode
    try:
        yield file
    finally:
        forget_the_database()


@pytest.fixture
async def web_serving(web_database: Path) -> AsyncIterator[int]:
    """`web_config()` served on a loopback socket, and its port. Loading the application sets
    the database's name from the environment, which is then pointed at the test's own file."""
    import footfall.web.asgi  # noqa: F401  # sets the name, as the server's load would
    from footfall.web.server import web_config

    # Only the name: the async ORM's thread, not this one, serves the requests, and its
    # connections are closed here so that it opens the test's own file.
    await sync_to_async(connections.close_all)()
    connections["default"].settings_dict["NAME"] = db.read_write_uri(web_database)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(web_config(host="127.0.0.1", port=0))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            assert not task.done(), "the server stopped before it started"
            await asyncio.sleep(0.01)
        yield int(sock.getsockname()[1])
    finally:
        server.should_exit = True
        await task
        sock.close()
        await sync_to_async(connections.close_all)()
        connections["default"].settings_dict["NAME"] = str(UNUSED_DATABASE)


@pytest.fixture
async def async_database(database: Path) -> AsyncIterator[Path]:
    """`database`, for a test that uses the async ORM.

    The async ORM runs every query in one long-lived thread of asgiref's, which keeps its
    connection to whichever database file it first opened. A test that does not close it
    would read an earlier test's file. So that connection is closed before the test, which
    opens the test's own file, and after it.
    """
    await sync_to_async(connections.close_all)()
    try:
        yield database
    finally:
        await sync_to_async(connections.close_all)()
