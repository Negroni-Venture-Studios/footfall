"""The suite's own network guard, in `tests/conftest.py`."""

import socket
import subprocess
import sys
from pathlib import Path

import pytest
from playwright.async_api import Browser

from tests.app_server import AppServer

# TEST-NET-1 (RFC 5737): documentation only, so nothing would answer even if a packet left.
ELSEWHERE = ("192.0.2.1", 9)


@pytest.mark.parametrize("loopback_browser", ["chromium", "webkit"], indirect=True)
async def test_the_browser_takes_another_host_to_the_other_server(
    loopback_browser: Browser, app_server: AppServer, other_server: AppServer
) -> None:
    app_server.page("/here", "<h1>Here</h1>")
    other_server.page("/there", "<h1>There</h1>")
    page = await loopback_browser.new_page()
    await page.goto(app_server.origin + "/here")
    await page.goto("http://evil.test/there")
    assert await page.inner_text("h1") == "There"
    assert app_server.paths() == ["/here"]
    assert {hit.host for hit in other_server.hits} == {"evil.test"}


@pytest.mark.parametrize("loopback_browser", ["webkit"], indirect=True)
async def test_webkit_reaches_a_page_on_ipv6_loopback_without_the_proxy(
    loopback_browser: Browser, other_server: AppServer
) -> None:
    with AppServer(host="::1") as six:
        six.page("/six", "<h1>Six</h1>")
        page = await loopback_browser.new_page()
        await page.goto(six.origin + "/six")
        assert (await page.inner_text("body"), other_server.paths()) == ("Six", [])
        assert six.paths() == ["/six"]


@pytest.mark.parametrize("method", ["connect", "connect_ex"])
def test_a_connection_off_this_machine_is_refused(method: str) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        with pytest.raises(OSError, match=r"network blocked in tests: 192\.0\.2\.1"):
            getattr(sock, method)(ELSEWHERE)


# Neither address the guard allows: TEST-NET-1, and one on the loopback network that is not
# 127.0.0.1, which never leaves this machine even unguarded.
@pytest.mark.parametrize("elsewhere", [ELSEWHERE, ("127.0.0.2", 9)])
def test_a_datagram_off_this_machine_is_refused(elsewhere: tuple[str, int]) -> None:
    blocked = "network blocked in tests: " + elsewhere[0].replace(".", r"\.")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        with pytest.raises(OSError, match=blocked):
            sock.sendto(b"guard-marker", elsewhere)
        with pytest.raises(OSError, match=blocked):
            sock.sendto(b"guard-marker", 0, elsewhere)
        with pytest.raises(OSError, match=blocked):
            sock.sendmsg([b"guard-marker"], [], 0, elsewhere)


def test_a_datagram_to_loopback_is_still_sent() -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender,
    ):
        receiver.bind(("127.0.0.1", 0))
        receiver.settimeout(2)
        sender.sendto(b"first-marker", receiver.getsockname())
        sender.sendto(b"second-marker", 0, receiver.getsockname())
        sender.sendmsg([b"third-marker"], [], 0, receiver.getsockname())
        received = [receiver.recv(64) for _ in range(3)]
    assert received == [b"first-marker", b"second-marker", b"third-marker"]


# A name no resolver may answer, and one only this machine's hosts file may, if any does.
@pytest.mark.parametrize("name", ["footfall-guard-check.invalid", "broadcasthost"])
def test_a_name_lookup_is_refused(name: str) -> None:
    for spelt in (name, name.encode()):
        with pytest.raises(socket.gaierror, match=f"name lookups blocked in tests: {name}"):
            socket.getaddrinfo(spelt, 443)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", None])
def test_localhost_and_written_out_addresses_are_still_looked_up(host: str | None) -> None:
    assert socket.getaddrinfo(host, 80, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)


@pytest.mark.parametrize("method", ["connect", "connect_ex"])
def test_loopback_is_still_reachable(method: str) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            result = getattr(client, method)(server.getsockname())
            assert result in (None, 0)


def test_the_guard_covers_stdmcps_tests_too() -> None:
    """stdmcp's tests sit outside tests/, so tests/conftest.py alone would not reach them."""
    root = Path(__file__).resolve().parent.parent
    plan = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--setup-plan",
            "-q",
            "-p",
            "no:cacheprovider",
            "stdmcp/tests/test_auth.py::BearerTests::test_a_cookie_is_never_a_credential",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert plan.returncode == 0, plan.stdout + plan.stderr
    assert "SETUP    F no_network" in plan.stdout
