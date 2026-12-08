"""What the web process and the orchestrator share about a GitHub webhook delivery."""

import base64
import json

import pytest

from footfall.webhook import (
    BODY_MOST,
    ENCODED_MOST,
    RecentDeliveries,
    Revoke,
    action_of,
    signed,
)
from tests.github_fake import signature_for

SECRET = "It's a Secret to Everybody"
EXAMPLE = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"


def test_the_signature_matches_githubs_own_example() -> None:
    # From GitHub's page on validating deliveries; checked with openssl on 8 December 2026
    assert signed(SECRET, b"Hello, World!", EXAMPLE)


@pytest.mark.parametrize(
    "secret, body, signature",
    [
        ("another secret", b"Hello, World!", EXAMPLE),
        (SECRET, b"Hello, World?", EXAMPLE),
        (SECRET, b"Hello, World!", EXAMPLE.removeprefix("sha256=")),
        (SECRET, b"Hello, World!", EXAMPLE.upper()),
        (SECRET, b"Hello, World!", ""),
    ],
)
def test_any_other_signature_does_not_match(secret: str, body: bytes, signature: str) -> None:
    assert not signed(secret, body, signature)


def test_an_empty_secret_matches_nothing() -> None:
    assert not signed("", b"{}", signature_for("", b"{}"))


def test_the_helper_signs_as_github_does() -> None:
    assert signature_for(SECRET, b"Hello, World!") == EXAMPLE


def test_a_delivery_is_new_once() -> None:
    recent = RecentDeliveries()
    assert recent.first("72d3162e") and not recent.first("72d3162e")


def test_the_oldest_of_a_thousand_and_one_is_forgotten() -> None:
    recent = RecentDeliveries()
    assert all(recent.first(f"d{n}") for n in range(1001))
    assert not recent.first("d1") and not recent.first("d1000")
    assert recent.first("d0")


def test_seeing_an_id_again_does_not_refresh_it() -> None:
    recent = RecentDeliveries(3)
    assert all(recent.first(d) for d in ("a", "b", "c"))
    assert not recent.first("a")
    assert recent.first("d")  # pushes out "a", the first seen, despite the repeat
    assert recent.first("a")


def test_a_forgotten_id_is_new_again_and_forgetting_a_stranger_is_harmless() -> None:
    recent = RecentDeliveries()
    assert recent.first("72d3162e")
    recent.forget("72d3162e")
    recent.forget("never-seen")
    assert recent.first("72d3162e")


def test_a_ping_asks_for_nothing() -> None:
    assert action_of("ping", b'{"zen": "Keep it logically awesome."}') == "ping"


def test_a_revoked_authorisation_names_its_sender() -> None:
    body = json.dumps({"action": "revoked", "sender": {"id": 583231, "login": "octocat"}}).encode()
    assert action_of("github_app_authorization", body) == Revoke(583231)


@pytest.mark.parametrize(
    "body",
    [
        b'{"action": "granted", "sender": {"id": 583231}}',
        b'{"action": "revoked", "sender": {"id": true}}',
        b'{"action": "revoked", "sender": {"id": "583231"}}',
        b'{"action": "revoked", "sender": {"id": 0}}',
        b'{"action": "revoked", "sender": {"id": -5}}',
        b'{"action": "revoked", "sender": [1]}',
        b'{"action": "revoked"}',
        b"[1]",
        b"not json",
        b"\xff\xfe",
        b"[" * 40_000,
    ],
)
def test_an_authorisation_delivery_without_a_revoked_sender_asks_for_a_check(body: bytes) -> None:
    assert action_of("github_app_authorization", body) == "check"


@pytest.mark.parametrize(
    "event",
    [
        "installation",
        "installation_repositories",
        "repository",
        "member",
        "membership",
        "organization",
        "team",
    ],
)
def test_every_other_event_asks_for_a_check(event: str) -> None:
    assert action_of(event, b"{}") == "check"


def test_the_largest_body_fits_the_encoded_limit() -> None:
    assert len(base64.b64encode(bytes(BODY_MOST))) == ENCODED_MOST
