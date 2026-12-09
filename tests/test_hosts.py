"""Host-name rules and the public-address check."""

import ipaddress
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from footfall.hosts import (
    MOST_REFUSED,
    HostError,
    Hosts,
    Resolver,
    is_host_list,
    is_public_address,
    own_addresses,
    parse_addresses,
    parse_hosts,
    pooled_resolver,
    resolve_public,
    system_resolver,
    validate_host_name,
)


@pytest.mark.parametrize(
    "name",
    [
        "tile.openstreetmap.org",
        "Example.COM",
        "bücher.example",
        # Numbers are fine anywhere but the last label, and a label merely starting 0x is no number.
        "123.example.com",
        "0x7f.example.com",
        "example.0xg1",
        "example.x123",
    ],
)
def test_valid_names(name: str) -> None:
    assert validate_host_name(name) == name.lower().encode("idna").decode()


@pytest.mark.parametrize(
    "name",
    [
        "",
        "localhost",
        "example",
        "*.example.com",
        "10.0.0.1",
        "[::1]",
        "169.254.169.254",
        "exa mple.com",
        "example.com:443",
        "https://example.com",
        "a" * 254,
        "-x.example.com",
        "x-.example.com",
        "a..example.com",
        "127.1",
        "0x7f.0x1",
        "2130706433.",
        ("a" * 63 + ".") * 4 + "com",
        # Forms a resolver reads as an IPv4 address: a final label that is a number.
        "0x7f.1",
        "017.0.0.1",
        "10.0.0.0x1",
        "a.0x",
        "example.123",
        "example.0xff",
        "example.0XFF",
    ],
)
def test_invalid_names(name: str) -> None:
    with pytest.raises(HostError):
        validate_host_name(name)


@pytest.mark.parametrize(
    "value",
    [[], ["api.example.com"], ["a.example.com", "b.example.com"], ["xn--bcher-kva.example"]],
)
def test_host_lists(value: list[str]) -> None:
    assert is_host_list(value)


@pytest.mark.parametrize(
    "value",
    [
        "api.example.com",
        None,
        {"api.example.com": 1},
        [7],
        ["Api.example.com"],
        ["bücher.example"],
        ["10.0.0.1"],
        ["localhost"],
        ["b.example.com", "a.example.com"],
        ["a.example.com", "a.example.com"],
    ],
)
def test_values_that_are_not_host_lists(value: object) -> None:
    assert not is_host_list(value)


RECORD = {"reached": ["api.example.com"], "refused": ["tracker.example.net"], "more_refused": 2}
MOST = [f"n{number:02}.example.com" for number in range(MOST_REFUSED)]


def test_a_run_keeps_at_most_32_refused_names() -> None:
    assert MOST_REFUSED == 32


@pytest.mark.parametrize(
    ("result", "hosts"),
    [
        (RECORD, Hosts(["api.example.com"], ["tracker.example.net"], 2)),
        ({**RECORD, "refused": MOST}, Hosts(["api.example.com"], MOST, 2)),
        ({"reached": [], "refused": [], "more_refused": 0}, Hosts([], [], 0)),
        (None, None),
    ],
)
def test_parse_hosts(result: object, hosts: Hosts | None) -> None:
    assert parse_hosts(result) == hosts


@pytest.mark.parametrize(
    "result",
    [
        pytest.param([], id="a list"),
        pytest.param(False, id="false"),
        pytest.param(0, id="zero"),
        pytest.param("", id="empty text"),
        pytest.param({"reached": [], "refused": []}, id="a missing key"),
        pytest.param({**RECORD, "extra": 1}, id="an extra key"),
        pytest.param({**RECORD, "reached": "api.example.com"}, id="text for a list"),
        pytest.param({**RECORD, "reached": [7]}, id="a number for a name"),
        pytest.param({**RECORD, "refused": ["Tracker.example.net"]}, id="upper case"),
        pytest.param({**RECORD, "refused": ["10.0.0.1"]}, id="an address"),
        pytest.param({**RECORD, "reached": ["b.example.com", "a.example.com"]}, id="unsorted"),
        pytest.param({**RECORD, "reached": ["a.example.com", "a.example.com"]}, id="a repeat"),
        pytest.param({**RECORD, "refused": [*MOST, "n32.example.com"]}, id="33 refused"),
        pytest.param({**RECORD, "more_refused": -1}, id="a negative count"),
        pytest.param({**RECORD, "more_refused": 1.5}, id="a fractional count"),
        pytest.param({**RECORD, "more_refused": "2"}, id="a count in text"),
        pytest.param({**RECORD, "more_refused": True}, id="a boolean count"),
        pytest.param({**RECORD, "more_refused": None}, id="a null count"),
    ],
)
def test_parse_hosts_refuses_anything_else(result: object) -> None:
    with pytest.raises(ValueError, match="not a run's hosts"):
        parse_hosts(result)


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("93.184.215.14", True),
        ("10.1.2.3", False),
        ("127.0.0.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("::1", False),
        ("fe80::1", False),
        ("fe80::1%eth0", False),
        ("64:ff9b::a00:1", False),
        ("64:ff9b:1::1", False),
        ("2002:a00:1::", False),
        ("2001::1", False),
        ("::ffff:10.0.0.1", False),
        ("::ffff:93.184.215.14", True),
        ("2606:4700::1111", True),
        ("::10.0.0.1", False),
        ("::127.0.0.1", False),
        ("::a9fe:a9fe", False),
        ("::ffff:0:10.0.0.1", False),
        ("fec0::1", False),
        ("224.0.0.1", False),
        ("239.1.1.1", False),
        ("240.0.0.1", False),
        ("255.255.255.255", False),
        ("ff02::1", False),
        ("ff0e::1", False),
        ("4000::1", False),
        # Special-purpose ranges that `is_global` passes but that are no public host.
        ("192.88.99.1", False),  # the deprecated 6to4 relay anycast
        ("192.88.99.255", False),
        ("::ffff:192.88.99.1", False),
        ("192.0.0.9", False),  # Port Control Protocol anycast
        ("192.0.0.8", False),
        ("192.0.0.10", False),  # TURN anycast
        ("2001:1::1", False),  # Port Control Protocol anycast
        ("2001:1::2", False),  # TURN anycast
        ("::ffff:192.0.0.10", False),
        ("2001:20::1", False),  # ORCHIDv2
        ("2001:2f:ffff:ffff::1", False),
        # AS112 (RFC 7534, RFC 7535) and AMT (RFC 7450) anycast: the first and last address.
        ("192.31.196.0", False),  # AS112-v4
        ("192.31.196.255", False),
        ("192.52.193.0", False),  # AMT
        ("192.52.193.255", False),
        ("192.175.48.0", False),  # Direct Delegation AS112 Service
        ("192.175.48.255", False),
        ("::ffff:192.175.48.1", False),
        ("2001:3::", False),  # AMT
        ("2001:3:ffff:ffff:ffff:ffff:ffff:ffff", False),
        ("2001:4:112::", False),  # AS112-v6
        ("2001:4:112:ffff:ffff:ffff:ffff:ffff", False),
        ("2620:4f:8000::", False),  # Direct Delegation AS112 Service
        ("2620:4f:8000:ffff:ffff:ffff:ffff:ffff", False),
        # Their neighbours stay public.
        ("192.88.98.255", True),
        ("192.88.100.1", True),
        ("2001:30::1", True),
        ("192.31.195.255", True),
        ("192.31.197.0", True),
        ("192.52.192.255", True),
        ("192.52.194.0", True),
        ("192.175.47.255", True),
        ("192.175.49.0", True),
        ("2620:4f:7fff:ffff:ffff:ffff:ffff:ffff", True),
        ("2620:4f:8001::", True),
        # 2001:3::/32 and 2001:4:112::/48 lie in the IETF's 2001::/23, whose other addresses
        # are not global, so the nearest public neighbour is past it.
        ("2001:200::1", True),
    ],
)
def test_public_addresses(address: str, public: bool) -> None:
    assert is_public_address(address) is public


def test_unparseable_address_is_not_public() -> None:
    assert is_public_address("not-an-address") is False


async def test_resolve_public_refuses_any_private_answer() -> None:
    async def mixed(host: str, port: int) -> list[str]:
        return ["93.184.215.14", "10.0.0.5"]

    with pytest.raises(HostError, match="not a public address"):
        await resolve_public("example.com", 443, resolver=mixed)


async def test_resolve_public_returns_the_first_address() -> None:
    async def answers(host: str, port: int) -> list[str]:
        assert (host, port) == ("example.com", 443)
        return ["93.184.215.14", "2606:4700::1111"]

    assert await resolve_public("example.com", 443, resolver=answers) == "93.184.215.14"


async def test_resolve_public_refuses_an_empty_answer() -> None:
    async def nothing(host: str, port: int) -> list[str]:
        return []

    with pytest.raises(HostError, match="does not resolve"):
        await resolve_public("example.com", 443, resolver=nothing)


async def test_resolve_public_refuses_a_failed_lookup() -> None:
    async def failing(host: str, port: int) -> list[str]:
        raise OSError("no such host")

    with pytest.raises(HostError, match="does not resolve"):
        await resolve_public("example.com", 443, resolver=failing)


async def test_system_resolver_resolves_localhost_locally() -> None:
    addresses = await system_resolver("localhost", 80)
    assert addresses
    assert all(not is_public_address(address) for address in addresses)


async def test_pooled_resolver_looks_up_on_its_own_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    threads: list[str] = []

    def lookup(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        threads.append(threading.current_thread().name)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    with ThreadPoolExecutor(1, thread_name_prefix="own-pool") as pool:
        assert await pooled_resolver(pool)("example.com", 443) == ["93.184.215.14"]
    assert len(threads) == 1
    assert threads[0].startswith("own-pool")


async def test_resolve_public_refuses_localhost() -> None:
    with pytest.raises(HostError, match="not a public address"):
        await resolve_public("localhost", 80)


@pytest.mark.parametrize("name", ["127.1", "0x7f.0x1", "017.0.0.1", "example.123"])
def test_address_forms_are_refused_without_asking_libc(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule is Footfall's own, so it holds whatever the C library accepts."""

    def accepts_nothing(text: str) -> bytes:
        raise OSError("illegal IP address string passed to inet_aton")

    monkeypatch.setattr("socket.inet_aton", accepts_nothing)
    with pytest.raises(HostError):
        validate_host_name(name)


def fake(names: dict[str, list[str]]) -> Resolver:
    async def resolver(host: str, port: int) -> list[str]:
        if host not in names:
            raise OSError("no such host")
        return names[host]

    return resolver


async def test_a_host_that_resolves_to_the_servers_own_address_is_refused() -> None:
    own = parse_addresses("1.1.1.1")
    answer = fake({"footfall.example.com": ["1.1.1.1"]})
    with pytest.raises(HostError, match="this server's own address"):
        await resolve_public("footfall.example.com", 443, answer, own=own)


async def test_the_servers_address_is_refused_wherever_it_comes_in_the_answer() -> None:
    own = parse_addresses("2606:4700:4700::1111")
    answer = {"mixed.example.com": ["8.8.4.4", "2606:4700:4700::1111"]}
    with pytest.raises(HostError, match="this server's own address"):
        await resolve_public("mixed.example.com", 443, fake(answer), own=own)


async def test_the_mapped_form_of_the_servers_address_is_refused() -> None:
    own = parse_addresses("1.1.1.1")
    answer = fake({"mapped.example.com": ["::ffff:1.1.1.1"]})
    with pytest.raises(HostError, match="this server's own address"):
        await resolve_public("mapped.example.com", 443, answer, own=own)


async def test_a_scoped_form_of_the_servers_address_is_refused() -> None:
    own = parse_addresses("2606:4700:4700::1111")
    answer = fake({"scoped.example.com": ["2606:4700:4700::1111%eth0"]})
    with pytest.raises(HostError, match="this server's own address"):
        await resolve_public("scoped.example.com", 443, answer, own=own)


async def test_other_public_hosts_still_resolve() -> None:
    own = parse_addresses("1.1.1.1")
    answer = fake({"dns.example.com": ["8.8.4.4"]})
    assert await resolve_public("dns.example.com", 443, answer, own=own) == "8.8.4.4"


def test_parse_addresses() -> None:
    assert parse_addresses("") == frozenset()
    assert parse_addresses(" 1.1.1.1, 2606:4700:4700::1111 ") == {
        ipaddress.ip_address("1.1.1.1"),
        ipaddress.ip_address("2606:4700:4700::1111"),
    }
    assert parse_addresses("::ffff:1.1.1.1") == {ipaddress.ip_address("1.1.1.1")}
    for bad in ("1.1.1", "footfall.example.com", "1.1.1.1,,8.8.4.4", "fe80::1%eth0"):
        with pytest.raises(HostError, match="is not an IP address"):
            parse_addresses(bad)


async def test_own_addresses_adds_every_address_the_domain_resolves_to() -> None:
    answer = {"footfall.example.com": ["1.1.1.1", "2606:4700:4700::1111"]}
    found = await own_addresses("footfall.example.com", parse_addresses("8.8.4.4"), fake(answer))
    assert found == parse_addresses("1.1.1.1, 2606:4700:4700::1111, 8.8.4.4")


async def test_own_addresses_refuses_a_domain_that_does_not_resolve() -> None:
    with pytest.raises(
        HostError, match=r"FOOTFALL_DOMAIN, nowhere\.example\.com, does not resolve"
    ):
        await own_addresses("nowhere.example.com", frozenset(), fake({}))


async def test_own_addresses_without_a_domain_is_the_listed_addresses() -> None:
    listed = parse_addresses("8.8.4.4")
    assert await own_addresses(None, listed, fake({})) == listed
