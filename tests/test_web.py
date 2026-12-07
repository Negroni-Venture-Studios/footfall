"""The web process: its health check, its settings and the socket it answers on."""

import asyncio
import socket
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import uvicorn
from django.db import connections
from django.test import Client, override_settings

from footfall.web.server import WEB_PORT, web_config
from tests.conftest import UNUSED_DATABASE

DOMAIN = "footfall.example"


def use_database(name: str) -> None:
    """Close this thread's connection and give the default one `name`, as asgi.py does."""
    connections.close_all()
    connections["default"].settings_dict["NAME"] = name


@pytest.fixture(autouse=True)
def the_domain() -> Iterator[None]:
    with override_settings(ALLOWED_HOSTS=[DOMAIN], CSRF_TRUSTED_ORIGINS=[f"https://{DOMAIN}"]):
        yield


@pytest.fixture
def client(database: Path) -> Client:
    return Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")


def test_the_health_check_answers_ok(client: Client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.content == b"ok\n"
    assert response["Content-Type"].startswith("text/plain")
    assert response["Cache-Control"] == "no-store"


def test_the_health_check_answers_a_head_request(client: Client) -> None:
    response = client.head("/health")
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"


def test_the_web_process_never_makes_the_database(client: Client, tmp_path: Path) -> None:
    missing = tmp_path / "never-made.sqlite3"
    use_database(f"file:{missing}?mode=rw")
    response = client.get("/health")
    assert response.status_code == 503
    assert response.content == b"the database is not ready\n"
    assert not missing.exists()


def test_the_health_check_takes_no_other_method(client: Client) -> None:
    checking = Client(enforce_csrf_checks=True, HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    assert checking.post("/health").status_code == 405
    assert checking.delete("/health").status_code == 405


def test_the_unready_health_check_answers_a_head_request(client: Client, tmp_path: Path) -> None:
    use_database(f"file:{tmp_path / 'never-made.sqlite3'}?mode=rw")
    response = client.head("/health")
    assert response.status_code == 503
    assert response["Cache-Control"] == "no-store"


def test_a_path_with_a_hash_and_a_percent_reaches_its_own_file(
    client: Client, tmp_path: Path
) -> None:
    from footfall import db
    from footfall.web.asgi import read_write_uri

    odd = tmp_path / "a#b%25c?d.sqlite3"
    db.setup(odd)  # migrated; the `database` fixture's reset follows
    use_database(read_write_uri(str(odd)))
    assert client.get("/health").status_code == 200
    assert sorted(
        path.name
        for path in tmp_path.iterdir()
        if "sqlite3" in path.name and not path.name.endswith(("-wal", "-shm"))
    ) == sorted([odd.name, "footfall.sqlite3"])


def test_a_request_for_another_host_is_refused(client: Client) -> None:
    assert client.get("/health", HTTP_HOST="192.0.2.10").status_code == 400


def test_an_unknown_path_is_not_found(client: Client) -> None:
    assert client.get("/admin/").status_code == 404


def test_the_content_security_policy_is_the_strict_one(client: Client) -> None:
    policy = client.get("/health")["Content-Security-Policy"]
    assert policy == (
        "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    )


def test_the_web_process_is_configured_for_caddy() -> None:
    config = web_config()
    assert (config.host, config.port) == ("0.0.0.0", WEB_PORT)  # noqa: S104
    assert WEB_PORT == 8000
    assert config.app == "footfall.web.asgi:application"
    assert config.proxy_headers and config.forwarded_allow_ips == "*"
    assert config.server_header is False
    assert (config.lifespan, config.ws, config.http) == ("off", "none", "h11")
    assert config.log_config is None and config.access_log


@pytest.fixture
async def serving(async_database: Path) -> AsyncIterator[int]:
    """`web_config()` served on a loopback socket, and its port. Loading the application sets
    the database's name from the environment, which is then pointed at the test's own file."""
    import footfall.web.asgi  # noqa: F401  # sets the name, as the server's load would

    # Only the name: the async ORM's thread, not this one, holds the connections, and
    # `async_database` has closed them.
    connections["default"].settings_dict["NAME"] = f"file:{async_database}?mode=rw"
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
        connections["default"].settings_dict["NAME"] = str(UNUSED_DATABASE)


async def test_the_web_process_answers_on_its_socket(serving: int) -> None:
    reader, writer = await asyncio.open_connection("127.0.0.1", serving)
    writer.write(
        f"GET /health HTTP/1.1\r\nHost: {DOMAIN}\r\nX-Forwarded-Proto: https\r\n"
        "Connection: close\r\n\r\n".encode()
    )
    await writer.drain()
    raw = await reader.read()
    writer.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200")
    assert body == b"ok\n"
    assert b"server:" not in head.lower()
