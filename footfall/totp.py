"""Authenticator codes, for an app that asks for one after the password.

Footfall makes a throwaway secret for each run of such an app and gives it only to the seed
step. The orchestrator works out each code from it by RFC 6238 with SHA-1, six digits, and
30 seconds, and the browsers see only codes. Neither a secret nor a code is ever logged.
"""

import asyncio
import base64
import hashlib
import hmac
import secrets
import struct
import time
from collections.abc import Awaitable, Callable
from typing import Final

__all__ = ["DIGITS", "MIN_LEFT", "PERIOD", "SECRET_BYTES", "code", "fresh_code", "new_secret"]

PERIOD: Final = 30  # seconds for which each code holds
DIGITS: Final = 6
SECRET_BYTES: Final = 20  # 160 bits, which base32 writes in 32 characters with no padding
MIN_LEFT: Final = 5  # seconds a code must have left for Footfall to type it


def new_secret() -> str:
    """A fresh secret for one run: random bytes in base32, as authenticator apps take it."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii")


def _code_for_step(secret: str, step: int) -> str:
    """HOTP (RFC 4226) for the counter `step`: HMAC-SHA1, dynamic truncation, six digits."""
    key = base64.b32decode(secret)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    (number,) = struct.unpack(">I", digest[offset : offset + 4])
    return str((number & 0x7FFFFFFF) % 10**DIGITS).zfill(DIGITS)


def code(secret: str, at: float) -> str:
    """The code for the Unix time `at`."""
    return _code_for_step(secret, int(at // PERIOD))


async def fresh_code(
    secret: str,
    *,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> str:
    """The code to type now. With fewer than `MIN_LEFT` seconds of the current code left, it
    waits for the next one, so that the app has the code before it expires.

    The next code is counted from the step it follows, never from a second reading of the
    clock, so that a sleep that returns a moment early still gives the next code."""
    at = clock()
    step = int(at // PERIOD)
    left = PERIOD - at % PERIOD
    if left < MIN_LEFT:
        await sleep(left)
        step += 1
    return _code_for_step(secret, step)
