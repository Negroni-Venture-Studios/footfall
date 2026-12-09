"""Authenticator codes by RFC 6238, and the wait for a fresh one."""

import base64
from collections.abc import Awaitable, Callable

import pytest

from footfall.totp import code, fresh_code, new_secret

# Base32 of RFC 6238's seed for SHA-1, "12345678901234567890". Its test vectors have eight
# digits; a six-digit code is their last six.
RFC = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


def record(slept: list[float]) -> Callable[[float], Awaitable[None]]:
    """A sleep that only notes how long it was asked to sleep."""

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    return sleep


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        (59, "287082"),
        (1111111109, "081804"),
        (1111111111, "050471"),
        (1234567890, "005924"),
        (2000000000, "279037"),
        (20000000000, "353130"),
    ],
)
def test_codes_match_rfc_6238(at: int, expected: str) -> None:
    assert code(RFC, at) == expected


def test_a_new_secret_is_twenty_random_bytes_in_base32() -> None:
    first, second = new_secret(), new_secret()
    assert len(first) == 32
    assert "=" not in first
    assert len(base64.b32decode(first)) == 20
    assert first != second


async def test_a_code_with_five_seconds_left_is_typed_at_once() -> None:
    slept: list[float] = []
    assert await fresh_code(RFC, clock=lambda: 25.0, sleep=record(slept)) == code(RFC, 0)
    assert slept == []


async def test_a_code_with_under_five_seconds_left_waits_for_the_next() -> None:
    slept: list[float] = []
    assert await fresh_code(RFC, clock=lambda: 25.5, sleep=record(slept)) == "287082"
    assert slept == [pytest.approx(4.5)]


async def test_the_next_code_is_counted_from_the_step_not_from_the_clock() -> None:
    readings = iter([25.5, 29.999])  # a sleep that returns a moment early
    assert await fresh_code(RFC, clock=lambda: next(readings), sleep=record([])) == "287082"
