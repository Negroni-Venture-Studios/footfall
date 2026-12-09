"""The egress proxy's allow lists, one per client address, and its record of each run's hosts."""

from typing import Any

import pytest

from footfall.hosts import MOST_REFUSED, Hosts
from footfall.proxy.policy import ALLOWED_PORTS, UNKNOWN_CLIENT, Decision, Policy

RUN = "r_abcdefghijklmnopqrstuvwxyz"
OTHER = "r_" + "q" * 26
APP = "10.89.0.10"
BROWSERS = "10.89.0.11"
NONE = Hosts(reached=[], refused=[], more_refused=0)


@pytest.fixture
def policy() -> Policy:
    value = Policy()
    value.open(RUN)  # as the proxy does when it starts listening for the run
    value.allow(APP, RUN, ["api.example.com", "Tiles.Example.ORG"])
    return value


def test_allowed_ports_are_80_and_443() -> None:
    assert frozenset({80, 443}) == ALLOWED_PORTS


def test_exact_names_only(policy: Policy) -> None:
    assert policy.decide(APP, "api.example.com", 443) == Decision(True, "allowed", RUN)
    assert policy.decide(APP, "API.EXAMPLE.COM", 443).allowed
    assert policy.decide(APP, "tiles.example.org", 80).allowed
    for host in (
        "example.com",
        "x.api.example.com",
        "api.example.com.attacker.example",
        "api-example.com",
        "fonts.gstatic.com",
    ):
        decision = policy.decide(APP, host, 443)
        assert not decision.allowed, host
        assert decision.run_id == RUN
        assert decision.off_list, host
        assert "not on" in decision.reason


@pytest.mark.parametrize(
    "host", ["169.254.169.254", "127.0.0.1", "127.1", "[::1]", "::1", "0x7f.1", "", "a b.com"]
)
def test_addresses_and_bad_names_are_refused(policy: Policy, host: str) -> None:
    decision = policy.decide(APP, host, 443)
    assert decision == Decision(False, "not a valid host name", RUN)


@pytest.mark.parametrize("port", [0, 22, 8080, 8443, 65536, -1])
def test_other_ports_are_refused(policy: Policy, port: int) -> None:
    decision = policy.decide(APP, "api.example.com", port)
    assert decision == Decision(False, f"port {port} is not allowed", RUN)


def test_unknown_client(policy: Policy) -> None:
    assert policy.decide(BROWSERS, "api.example.com", 443) == Decision(False, UNKNOWN_CLIENT, None)
    assert policy.decide("not an address", "api.example.com", 443) == Decision(
        False, UNKNOWN_CLIENT, None
    )


def test_an_ipv4_mapped_client_address_is_the_ipv4_address(policy: Policy) -> None:
    assert policy.decide(f"::ffff:{APP}", "api.example.com", 443).allowed
    policy.allow(f"::ffff:{BROWSERS}", RUN, ["fonts.gstatic.com"])
    assert policy.decide(BROWSERS, "fonts.gstatic.com", 443).allowed


def test_run_of_names_the_run_an_address_belongs_to(policy: Policy) -> None:
    assert policy.run_of(APP) == RUN
    assert policy.run_of(f"::ffff:{APP}") == RUN
    assert policy.run_of("10.89.0.99") is None
    assert policy.run_of("not an address") is None
    policy.revoke(APP)
    assert policy.run_of(APP) is None


def test_revoke(policy: Policy) -> None:
    policy.revoke(APP)
    assert policy.decide(APP, "api.example.com", 443).run_id is None
    policy.revoke(APP)  # twice is harmless
    policy.revoke(BROWSERS)  # never allowed


def test_allow_replaces_the_earlier_list_of_the_same_run(policy: Policy) -> None:
    policy.allow(APP, RUN, ["fonts.gstatic.com"])
    assert not policy.decide(APP, "api.example.com", 443).allowed
    assert policy.decide(APP, "fonts.gstatic.com", 443) == Decision(True, "allowed", RUN)
    policy.allow(APP, RUN, [])
    assert not policy.decide(APP, "fonts.gstatic.com", 443).allowed
    assert policy.decide(APP, "fonts.gstatic.com", 443).run_id == RUN


def test_allow_never_takes_an_address_from_another_run(policy: Policy) -> None:
    with pytest.raises(ValueError, match="another run"):
        policy.allow(APP, OTHER, ["fonts.gstatic.com"])
    with pytest.raises(ValueError, match="another run"):
        policy.allow(f"::ffff:{APP}", OTHER, [])
    assert policy.decide(APP, "api.example.com", 443) == Decision(True, "allowed", RUN)
    assert not policy.decide(APP, "fonts.gstatic.com", 443).allowed
    policy.revoke(APP)  # once revoked, the address may go to any run
    policy.allow(APP, OTHER, ["fonts.gstatic.com"])
    assert policy.decide(APP, "fonts.gstatic.com", 443) == Decision(True, "allowed", OTHER)


def test_revoke_run_revokes_every_list_of_that_run(policy: Policy) -> None:
    policy.allow(BROWSERS, RUN, ["fonts.gstatic.com"])
    policy.allow("10.90.0.10", OTHER, ["api.example.com"])
    assert sorted(policy.revoke_run(RUN)) == [APP, BROWSERS]  # the addresses it revoked
    assert policy.decide(APP, "api.example.com", 443).run_id is None
    assert policy.decide(BROWSERS, "fonts.gstatic.com", 443).run_id is None
    assert policy.decide("10.90.0.10", "api.example.com", 443).allowed
    assert policy.revoke_run(RUN) == []  # twice is harmless


@pytest.mark.parametrize(
    ("ip", "run_id", "hosts"),
    [
        ("10.89.0.300", RUN, ["api.example.com"]),
        ("", RUN, ["api.example.com"]),
        (APP, "r_short", ["api.example.com"]),
        (APP, "../../etc", ["api.example.com"]),
        (APP, RUN, ["169.254.169.254"]),
        (APP, RUN, ["*.example.com"]),
        (APP, RUN, "api.example.com"),
    ],
)
def test_allow_refuses_bad_input_and_changes_nothing(
    policy: Policy, ip: str, run_id: str, hosts: Any
) -> None:
    with pytest.raises(ValueError, match=r"."):
        policy.allow(ip, run_id, hosts)
    assert policy.decide(APP, "api.example.com", 443) == Decision(True, "allowed", RUN)


def test_revoke_refuses_bad_input() -> None:
    policy = Policy()
    with pytest.raises(ValueError, match="address"):
        policy.revoke("not an address")
    with pytest.raises(ValueError, match="run id"):
        policy.revoke_run("r_short")
    with pytest.raises(ValueError, match="run id"):
        policy.hosts("r_short")
    with pytest.raises(ValueError, match="run id"):
        policy.open("r_short")


def test_reached_is_deduplicated_and_sorted(policy: Policy) -> None:
    policy.open(OTHER)
    policy.record(RUN, "tiles.example.org")
    policy.record(RUN, "api.example.com")
    policy.record(RUN, "tiles.example.org")
    policy.record(OTHER, "fonts.gstatic.com")
    assert policy.hosts(RUN) == Hosts(
        reached=["api.example.com", "tiles.example.org"], refused=[], more_refused=0
    )
    assert policy.hosts(OTHER) == Hosts(reached=["fonts.gstatic.com"], refused=[], more_refused=0)


def test_refused_names_are_kept_sorted_and_without_repeats(policy: Policy) -> None:
    policy.open(OTHER)
    policy.refuse(RUN, "zeta.example.net")
    policy.refuse(RUN, "evil.example.com")
    policy.refuse(RUN, "zeta.example.net")
    policy.refuse(OTHER, "other.example.org")
    assert policy.hosts(RUN) == Hosts(
        reached=[], refused=["evil.example.com", "zeta.example.net"], more_refused=0
    )
    assert policy.hosts(OTHER) == Hosts(reached=[], refused=["other.example.org"], more_refused=0)


def test_a_name_both_reached_and_refused_is_in_both_lists(policy: Policy) -> None:
    # One of the run's containers may hold a list that names a host while another's does not.
    policy.refuse(RUN, "tiles.example.org")
    policy.record(RUN, "tiles.example.org")
    assert policy.hosts(RUN) == Hosts(
        reached=["tiles.example.org"], refused=["tiles.example.org"], more_refused=0
    )


def test_past_32_refused_names_the_rest_are_counted(policy: Policy) -> None:
    assert MOST_REFUSED == 32
    # They arrive in the reverse of the order they sort in, so that the names kept, the first
    # 32 to arrive, are not the first 32 in sorted order.
    names = [f"n{index:02}.example.com" for index in reversed(range(40))]
    for _ in range(2):
        for name in names:
            policy.refuse(RUN, name)
    hosts = policy.hosts(RUN)
    assert hosts is not None
    assert hosts.refused == sorted(names[:32])
    assert hosts.refused[0] == "n08.example.com"
    assert hosts.more_refused == 16  # 8 names not kept, each refused twice
    assert hosts.reached == []


def test_hosts_survive_revoke_run(policy: Policy) -> None:
    policy.record(RUN, "api.example.com")
    names = [f"n{index:02}.example.com" for index in range(34)]
    for name in names:
        policy.refuse(RUN, name)
    before = policy.hosts(RUN)
    assert before == Hosts(reached=["api.example.com"], refused=names[:32], more_refused=2)
    policy.revoke_run(RUN)  # the run's page still needs what it reached and was refused
    assert policy.hosts(RUN) == before


def test_hosts_of_a_run_with_no_record_is_none(policy: Policy) -> None:
    policy.open(OTHER)
    policy.record(OTHER, "fonts.gstatic.com")
    policy.refuse(OTHER, "evil.example.com")
    assert policy.hosts("r_" + "z" * 26) is None  # never opened, so the policy never saw it


def test_an_opened_run_that_reached_nothing_has_empty_hosts(policy: Policy) -> None:
    assert policy.hosts(RUN) == NONE  # the fixture opened it, and nothing was recorded
    policy.revoke(APP)
    assert policy.hosts(RUN) == NONE
    policy.open(OTHER)
    policy.allow(BROWSERS, OTHER, ["fonts.gstatic.com"])
    policy.revoke_run(OTHER)
    assert policy.hosts(OTHER) == NONE  # revoking the run keeps its record


def test_opening_a_record_again_keeps_what_it_holds(policy: Policy) -> None:
    policy.record(RUN, "api.example.com")
    policy.refuse(RUN, "evil.example.com")
    policy.open(RUN)  # as listening again for the same run does
    assert policy.hosts(RUN) == Hosts(
        reached=["api.example.com"], refused=["evil.example.com"], more_refused=0
    )


def test_allow_alone_opens_no_record() -> None:
    """A proxy that restarted in the middle of a run is never told to listen for it again,
    so the allow of the run's next container must not start a record that would read as
    every host the run asked for."""
    policy = Policy()
    policy.allow(APP, RUN, ["api.example.com"])
    policy.allow(BROWSERS, RUN, ["fonts.gstatic.com"])
    assert policy.hosts(RUN) is None


def test_record_and_refuse_add_nothing_to_a_run_with_no_record() -> None:
    policy = Policy(remembered_runs=1)
    policy.open(OTHER)
    policy.allow(APP, RUN, ["api.example.com"])
    policy.record(RUN, "api.example.com")
    policy.refuse(RUN, "evil.example.com")
    assert policy.hosts(RUN) is None
    assert policy.hosts(OTHER) == NONE  # nor did they make a record that forgot another run's


def test_open_opens_records_under_the_same_bound() -> None:
    policy = Policy(remembered_runs=2)
    first, second, third = ["r_" + letter * 26 for letter in "abc"]
    policy.open(first)
    policy.allow(APP, first, ["api.example.com"])
    policy.open(second)
    policy.refuse(second, "evil.example.com")
    policy.open(third)  # forgets the first, which is still allowed
    assert policy.hosts(first) is None
    assert policy.hosts(second) == Hosts(reached=[], refused=["evil.example.com"], more_refused=0)
    assert policy.hosts(third) == NONE


def test_a_forgotten_run_gains_no_new_record() -> None:
    policy = Policy(remembered_runs=2)
    first, second, third = ["r_" + letter * 26 for letter in "abc"]
    policy.open(first)
    policy.allow(APP, first, ["api.example.com"])
    policy.open(second)
    policy.open(third)  # forgets the first while its containers still run
    policy.allow(BROWSERS, first, ["fonts.gstatic.com"])  # its next container
    policy.refuse(first, "evil.example.com")
    policy.record(first, "api.example.com")
    assert policy.hosts(first) is None
    assert policy.hosts(second) == NONE
    assert policy.hosts(third) == NONE


def test_reached_remembers_a_bounded_number_of_runs() -> None:
    policy = Policy(remembered_runs=2)
    runs = ["r_" + letter * 26 for letter in "abc"]
    for run_id in runs:
        policy.open(run_id)
        policy.record(run_id, "api.example.com")
    assert policy.hosts(runs[0]) is None
    assert policy.hosts(runs[1]) == Hosts(reached=["api.example.com"], refused=[], more_refused=0)
    assert policy.hosts(runs[2]) == Hosts(reached=["api.example.com"], refused=[], more_refused=0)
    with pytest.raises(ValueError, match="remembered_runs"):
        Policy(remembered_runs=0)


def test_refused_names_share_the_bound_on_remembered_runs() -> None:
    policy = Policy(remembered_runs=2)
    first, second, third = ["r_" + letter * 26 for letter in "abc"]
    policy.open(first)
    policy.record(first, "api.example.com")
    policy.open(second)
    policy.refuse(second, "evil.example.com")
    policy.record(second, "api.example.com")
    policy.open(third)  # a third run forgets the first, reached and all
    policy.refuse(third, "evil.example.com")
    assert policy.hosts(first) is None
    assert policy.hosts(second) == Hosts(
        reached=["api.example.com"], refused=["evil.example.com"], more_refused=0
    )
    assert policy.hosts(third) == Hosts(reached=[], refused=["evil.example.com"], more_refused=0)
