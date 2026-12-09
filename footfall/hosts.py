"""Which outside hosts an app may name, and whether an address is public.

The manifest check uses `validate_host_name`. The egress proxy uses `resolve_public`, so
a sandboxed app can reach public internet addresses only: never the droplet, its
metadata service or a private network. `Hosts` is the proxy's record of the hosts a run
reached and the names it refused, as the runner and the orchestrator pass it on, and
`parse_hosts` checks one as it arrives over the proxy's or the runner's socket.
"""

import asyncio
import functools
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from concurrent.futures import Executor
from dataclasses import dataclass
from typing import Final

__all__ = [
    "MOST_REFUSED",
    "HostError",
    "Hosts",
    "IPAddress",
    "Resolver",
    "is_host_list",
    "is_public_address",
    "own_addresses",
    "parse_addresses",
    "parse_hosts",
    "pooled_resolver",
    "resolve_public",
    "system_resolver",
    "validate_host_name",
]


class HostError(ValueError):
    """A host name is not acceptable, or it does not lead to a public address."""


MOST_REFUSED: Final = 32  # distinct refused names the proxy keeps for each run


@dataclass(frozen=True, slots=True)
class Hosts:
    """The egress proxy's record of a run's hosts outside the server.

    `reached` holds the hosts the proxy connected to. `refused` holds the names it recorded as
    refused. Each list is sorted and without repeats. The proxy keeps at most `MOST_REFUSED`
    refused names, and `more_refused` counts the requests it refused for any other. Some
    refusals, such as a request for an address, are only in the proxy's log. A refused name
    was chosen by the code under test.
    """

    reached: list[str]
    refused: list[str]
    more_refused: int


type Resolver = Callable[[str, int], Awaitable[list[str]]]
type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_MAX_NAME = 253
# A label a resolver may read as a number: decimal, octal with a leading 0, or hexadecimal.
_NUMBER = re.compile(r"[0-9]+|0x[0-9a-f]*")


def _is_address_literal(name: str) -> bool:
    """Whether a resolver could take this name for an IP address.

    `ipaddress` knows only the dotted-quad and IPv6 forms, while a C library's resolver
    also takes short, octal and hexadecimal IPv4 forms such as 127.1 and 0x7f.1. Rather
    than ask the C library, a name whose last label is a number in any of those bases is
    taken for an address, as the WHATWG URL standard does. No top-level domain is a number.
    """
    try:
        ipaddress.ip_address(name)
    except ValueError:
        pass
    else:
        return True
    return _NUMBER.fullmatch(name.rsplit(".", 1)[-1]) is not None


def validate_host_name(name: str) -> str:
    """Return the lower-case ASCII (IDNA) form of a host name, or raise `HostError`.

    A name needs at least one dot, labels of 1 to 63 letters, digits and hyphens that
    neither start nor end with a hyphen, at most 253 characters in all, and must not be
    an IP address in any form.
    """
    try:
        ascii_name = name.lower().encode("idna").decode("ascii")
    except UnicodeError as error:
        raise HostError(f"{name!r} is not a valid host name") from error
    labels = ascii_name.split(".")
    if (
        len(ascii_name) > _MAX_NAME
        or len(labels) < 2
        or not all(_LABEL.fullmatch(label) for label in labels)
        or _is_address_literal(ascii_name)
    ):
        raise HostError(f"{name!r} is not a valid host name")
    return ascii_name


def is_host_list(value: object) -> bool:
    """Whether a value is a list of host names as a run's `Hosts` holds them: each in the
    form `validate_host_name` gives, sorted and without repeats."""
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        return False
    try:
        checked = [validate_host_name(name) for name in value]
    except HostError:
        return False
    return value == checked and checked == sorted(set(checked))


def parse_hosts(result: object) -> Hosts | None:
    """A run's `Hosts` from its form on the proxy's and the runner's sockets, or None for
    null, which says the proxy holds no record of the run.

    Anything else must be an object with exactly `reached`, `refused` and `more_refused`:
    two lists that `is_host_list` accepts, at most `MOST_REFUSED` refused names, and a count
    that is a whole number and not negative. Otherwise it raises ValueError.
    """
    if result is None:
        return None
    if (
        not isinstance(result, dict)
        or result.keys() != {"reached", "refused", "more_refused"}
        or not is_host_list(result["reached"])
        or not is_host_list(result["refused"])
        or len(result["refused"]) > MOST_REFUSED
        or not isinstance(result["more_refused"], int)
        or isinstance(result["more_refused"], bool)
        or result["more_refused"] < 0
    ):
        raise ValueError("not a run's hosts")
    return Hosts(
        reached=result["reached"],
        refused=result["refused"],
        more_refused=result["more_refused"],
    )


# IPv6 ranges that carry an IPv4 address inside, which `is_global` can pass while the
# address within is private: NAT64 (global and local-use), 6to4 and Teredo.
_TRANSLATED = tuple(
    ipaddress.ip_network(network)
    for network in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")
)
_GLOBAL_UNICAST = ipaddress.ip_network("2000::/3")
# Special-purpose ranges that `is_global` passes but where no public host lives: the
# deprecated 6to4 relay anycast, the Port Control Protocol, TURN, AS112 and AMT anycast
# ranges, and ORCHIDv2 identifiers, which are not routable. An allow list should never
# reach a special-purpose anycast address.
_NOT_PUBLIC = tuple(
    ipaddress.ip_network(network)
    for network in (
        "192.88.99.0/24",  # 6to4 relay anycast, RFC 7526
        "192.0.0.9/32",  # Port Control Protocol anycast, RFC 7723
        "192.0.0.10/32",  # TURN anycast, RFC 8155
        "192.31.196.0/24",  # AS112-v4, RFC 7535
        "192.52.193.0/24",  # AMT, RFC 7450
        "192.175.48.0/24",  # Direct Delegation AS112 Service, RFC 7534
        "2001:1::1/128",  # Port Control Protocol anycast, RFC 7723
        "2001:1::2/128",  # TURN anycast, RFC 8155
        "2001:3::/32",  # AMT, RFC 7450
        "2001:4:112::/48",  # AS112-v6, RFC 7535
        "2001:20::/28",  # ORCHIDv2, RFC 7343
        "2620:4f:8000::/48",  # Direct Delegation AS112 Service, RFC 7534
    )
)


def is_public_address(address: str) -> bool:
    """Whether an IP address is on the public internet. Unparseable text is not.

    It fails closed. An IPv6 address must lie in global unicast 2000::/3, be global, and
    be outside the translated ranges; that refuses the IPv4-compatible and IPv4-translated
    ranges, site-local and multicast addresses, which `is_global` does not catch. An
    IPv4-mapped address is judged by the IPv4 address inside it. An IPv4 address must be
    global and neither multicast nor reserved. Neither may lie in a special-purpose range
    that `is_global` passes but where no public host lives.
    """
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if any(ip in network for network in _NOT_PUBLIC):
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_public_address(str(ip.ipv4_mapped))
        return (
            ip in _GLOBAL_UNICAST
            and ip.is_global
            and not any(ip in network for network in _TRANSLATED)
        )
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


async def system_resolver(host: str, port: int) -> list[str]:
    """Resolve a name with the system resolver, returning every address found."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def pooled_resolver(executor: Executor) -> Resolver:
    """The system resolver, with each lookup's blocking call on `executor` rather than on
    asyncio's pool, which the whole process shares."""

    async def resolve(host: str, port: int) -> list[str]:
        loop = asyncio.get_running_loop()
        lookup = functools.partial(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
        infos = await loop.run_in_executor(executor, lookup)
        return [str(info[4][0]) for info in infos]

    return resolve


def _canonical(address: str) -> IPAddress | None:
    """An address without its scope, and an IPv4-mapped one as the IPv4 address inside it.
    Unparseable text gives None."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def parse_addresses(text: str) -> frozenset[IPAddress]:
    """The IP addresses in comma-separated text, an IPv4-mapped one as its IPv4 address.

    Empty text gives an empty set. Anything that is not an IP address raises `HostError`.
    """
    if not text.strip():
        return frozenset()
    found: set[IPAddress] = set()
    for item in text.split(","):
        ip = _canonical(item.strip()) if "%" not in item else None
        if ip is None:
            raise HostError(f"{item.strip()!r} is not an IP address")
        found.add(ip)
    return frozenset(found)


async def own_addresses(
    domain: str | None, listed: frozenset[IPAddress], resolver: Resolver = system_resolver
) -> frozenset[IPAddress]:
    """The listed addresses and every address `domain` resolves to on port 443.

    Raises `HostError` if the domain does not resolve.
    """
    if domain is None:
        return listed
    try:
        answer = await resolver(domain, 443)
    except OSError:
        answer = []
    found = {ip for ip in map(_canonical, answer) if ip is not None}
    if not found:
        raise HostError(f"FOOTFALL_DOMAIN, {domain}, does not resolve")
    return listed | found


async def resolve_public(
    host: str,
    port: int,
    resolver: Resolver = system_resolver,
    *,
    own: frozenset[IPAddress] = frozenset(),
) -> str:
    """Resolve a host and return its first address, only if every address is public.

    Raises `HostError` if the name does not resolve, if any address it resolves to is not
    public, or if any is one of `own`, the server's own addresses, so that a sandboxed app
    cannot reach Footfall through its public address. The caller connects to the address
    returned, so a name that resolves differently a moment later cannot slip past (DNS
    rebinding).
    """
    try:
        addresses = await resolver(host, port)
    except OSError as error:
        raise HostError(f"{host} does not resolve") from error
    if not addresses:
        raise HostError(f"{host} does not resolve")
    for address in addresses:
        if _canonical(address) in own:
            raise HostError(f"{host} resolves to {address}, which is this server's own address")
        if not is_public_address(address):
            raise HostError(f"{host} resolves to {address}, which is not a public address")
    return addresses[0].split("%", 1)[0]
