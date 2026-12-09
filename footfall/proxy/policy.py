"""Which hosts each container may reach through the egress proxy.

The runner gives the proxy an allow list for each container's address on a run's network, and
revokes it when the container goes. An address another run still holds is never handed over:
it must be revoked first. A list names hosts exactly: no wildcards, no subdomains, and
no addresses. Only ports 80 and 443 are ever allowed. A client address with no list is refused
everything.

The policy also remembers, for the run's page, the hosts each run reached and the names it was
refused. A run's record opens, empty, when the proxy starts listening for the run. The runner
asks for that once, as it prepares the run. A run the policy never saw has no record. Nothing
else opens one: neither an allow list, nor a host reached, nor a name refused. A proxy that
restarts in the middle of a run is never told to listen for it again, so it holds no record of
the run. A run forgotten past `remembered_runs` gains no new record either. Neither holds a
record of only what came later. The proxy records a host as reached once it has connected to
it. It records a name as refused when the name is not on the client's allow list, is on it but
does not resolve to public addresses only, or is asked for on a port the proxy does not allow.
Other refusals, such as a request for an address, are only in the proxy's log. A refused name is
chosen by the code under test, so each run keeps only the first `MOST_REFUSED` names it is
refused, and counts each later request for any other. A run's record outlives `revoke_run`, so
that the runner can ask for it once the run has stopped, and only the last `remembered_runs`
runs are kept.
"""

import ipaddress
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final

from footfall.hosts import MOST_REFUSED, HostError, Hosts, validate_host_name

__all__ = [
    "ALLOWED_PORTS",
    "NOT_ON_LIST",
    "UNKNOWN_CLIENT",
    "Decision",
    "Policy",
    "canonical_address",
    "check_run_id",
]

ALLOWED_PORTS: Final = frozenset({80, 443})
UNKNOWN_CLIENT: Final = "unknown client"
NOT_ON_LIST: Final = "is not on this client's allow list"  # the end of the reason, after the host
ALLOWED: Final = "allowed"
INVALID_HOST: Final = "not a valid host name"

_RUN_ID: Final = re.compile(r"r_[a-z2-7]{26}")


@dataclass(frozen=True, slots=True)
class Decision:
    """Whether a client may reach a host and port; `run_id` is None for an unknown client.

    `off_list` is set only when the host is a valid name that is not on the client's list.
    """

    allowed: bool
    reason: str
    run_id: str | None
    off_list: bool = False


@dataclass(slots=True)
class _Record:
    """What one run reached and was refused."""

    reached: set[str] = field(default_factory=set)
    refused: set[str] = field(default_factory=set)  # the first MOST_REFUSED names to arrive
    more_refused: int = 0  # requests refused for a name past those


def canonical_address(ip: str) -> str:
    """The canonical text of an IP address, with an IPv4-mapped address as plain IPv4.

    Raises ValueError for anything that is not an address.
    """
    try:
        parsed = ipaddress.ip_address(ip)
    except ValueError:
        raise ValueError("not an IP address") from None
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        return str(parsed.ipv4_mapped)
    return str(parsed)


def check_run_id(run_id: str) -> str:
    """Return `run_id` if it is a valid run id; raise ValueError if it is not."""
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("not a valid run id")
    return run_id


class Policy:
    """Allow lists by client address, and the hosts each run reached and was refused.

    Every method is safe to call from any thread.
    """

    def __init__(self, *, remembered_runs: int = 1024) -> None:
        if remembered_runs < 1:
            raise ValueError("remembered_runs must be at least 1")
        self._remembered_runs = remembered_runs
        self._lock = threading.Lock()
        self._lists: dict[str, tuple[str, frozenset[str]]] = {}
        self._records: dict[str, _Record] = {}  # in the order each run's record opened

    def open(self, run_id: str) -> None:
        """Open a run's record of hosts, empty, as the proxy starts listening for the run. A run
        that has a record keeps it. Past `remembered_runs`, the oldest run's record goes.

        Raises ValueError for a bad run id.
        """
        check_run_id(run_id)
        with self._lock:
            if run_id in self._records:
                return
            if len(self._records) >= self._remembered_runs:
                del self._records[next(iter(self._records))]  # forget the oldest run
            self._records[run_id] = _Record()

    def allow(self, ip: str, run_id: str, hosts: Iterable[str]) -> None:
        """Give an address its allow list, replacing any list the same run gave it; it never
        merges.

        Raises ValueError, changing nothing, for a bad address, run id or host name, or for an
        address that holds another run's list.
        """
        key = canonical_address(ip)
        check_run_id(run_id)
        if isinstance(hosts, str | bytes):
            raise ValueError("hosts must be a list of host names, not a string")
        names = frozenset(validate_host_name(host) for host in hosts)
        with self._lock:
            current = self._lists.get(key)
            if current is not None and current[0] != run_id:
                raise ValueError(f"{key} already has an allow list for another run")
            self._lists[key] = (run_id, names)

    def revoke(self, ip: str) -> str | None:
        """Take away an address's allow list, and return the run it belonged to. Revoking one
        that has none is harmless, and returns None."""
        key = canonical_address(ip)
        with self._lock:
            held = self._lists.pop(key, None)
        return None if held is None else held[0]

    def run_of(self, ip: str) -> str | None:
        """The run whose allow list an address holds, or None for an address with none or one
        that is not an address."""
        try:
            key = canonical_address(ip)
        except ValueError:
            return None
        with self._lock:
            entry = self._lists.get(key)
        return None if entry is None else entry[0]

    def runs(self) -> set[str]:
        """The runs that hold an allow list."""
        with self._lock:
            return {owner for owner, _ in self._lists.values()}

    def revoke_run(self, run_id: str) -> list[str]:
        """Take away every allow list that belongs to a run, and return their addresses."""
        check_run_id(run_id)
        with self._lock:
            keys = [key for key, (owner, _) in self._lists.items() if owner == run_id]
            for key in keys:
                del self._lists[key]
        return keys

    def decide(self, ip: str, host: str, port: int) -> Decision:
        """Whether the client at `ip` may reach `host` on `port`.

        An unknown client is refused first, so that the caller can tell that case apart and
        wait for the runner's allow. The reason never repeats a host that is not a valid name.
        """
        try:
            key = canonical_address(ip)
        except ValueError:
            return Decision(False, UNKNOWN_CLIENT, None)
        with self._lock:
            entry = self._lists.get(key)
        if entry is None:
            return Decision(False, UNKNOWN_CLIENT, None)
        run_id, names = entry
        if isinstance(port, bool) or port not in ALLOWED_PORTS:
            return Decision(False, f"port {port} is not allowed", run_id)
        try:
            name = validate_host_name(host)
        except HostError:
            return Decision(False, INVALID_HOST, run_id)
        if name not in names:
            return Decision(False, f"{name} {NOT_ON_LIST}", run_id, off_list=True)
        return Decision(True, ALLOWED, run_id)

    def record(self, run_id: str, host: str) -> None:
        """Note that a run reached a host, if the run has a record. The caller records only
        allowed, checked hosts."""
        with self._lock:
            record = self._records.get(run_id)
            if record is not None:
                record.reached.add(host)

    def refuse(self, run_id: str, host: str) -> None:
        """Note that a run was refused a host, if the run has a record. The caller refuses only
        checked names.

        Past `MOST_REFUSED` names, a request for a name not kept is counted instead.
        """
        with self._lock:
            record = self._records.get(run_id)
            if record is None or host in record.refused:
                return
            if len(record.refused) < MOST_REFUSED:
                record.refused.add(host)
            else:
                record.more_refused += 1

    def hosts(self, run_id: str) -> Hosts | None:
        """The hosts a run reached and the names it was refused, each list sorted, each name
        once; or None if the policy holds no record of the run, as when the proxy never
        listened for it, forgot it past `remembered_runs`, or has restarted since it began to
        listen for it."""
        check_run_id(run_id)
        with self._lock:
            record = self._records.get(run_id)
            if record is None:
                return None
            return Hosts(
                reached=sorted(record.reached),
                refused=sorted(record.refused),
                more_refused=record.more_refused,
            )
