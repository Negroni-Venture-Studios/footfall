"""What the web process and the orchestrator share about a GitHub webhook delivery.

The web process checks a delivery's size, headers, and signature, and hands the body on.
The orchestrator reads what the event asks for. Both import this module, so it uses only
the standard library. Nothing here logs a secret, a signature, or a body.
"""

import hashlib
import hmac
import json
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "BODY_MOST",
    "CHECK",
    "DELIVERY",
    "ENCODED_MOST",
    "EVENT",
    "PING",
    "REMEMBERED",
    "SIGNATURE",
    "RecentDeliveries",
    "Revoke",
    "Throttle",
    "action_of",
    "signed",
]

BODY_MOST: Final = 40 * 1024
# What base64 makes of the largest body: 4 * ceil(BODY_MOST / 3).
ENCODED_MOST: Final = 54_616
REMEMBERED: Final = 1000

# Callers use `fullmatch` with each of these.
EVENT: Final = re.compile(r"[a-z_]{1,64}")
DELIVERY: Final = re.compile(r"[A-Za-z0-9-]{1,64}")
SIGNATURE: Final = re.compile(r"sha256=[0-9a-f]{64}")

PING: Final = "ping"
CHECK: Final = "check"


def signed(secret: str, body: bytes, signature: str) -> bool:
    """Whether `signature` is what GitHub sends for this body under this secret."""
    if not secret:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


class RecentDeliveries:
    """The last few delivery ids, so that a redelivery is not acted on twice."""

    def __init__(self, most: int = REMEMBERED) -> None:
        self._most = most
        self._seen: OrderedDict[str, None] = OrderedDict()

    def first(self, delivery: str) -> bool:
        """True the first time this id is seen. Seeing it again does not refresh it."""
        if delivery in self._seen:
            return False
        self._seen[delivery] = None
        if len(self._seen) > self._most:
            self._seen.popitem(last=False)
        return True

    def forget(self, delivery: str) -> None:
        """Forget an id, so that a redelivery of it is new again. A stranger is no error."""
        self._seen.pop(delivery, None)


class Throttle:
    """One log line per reason per `every` seconds; counts the lines held back."""

    def __init__(self, every: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        self._every = every
        self._clock = clock
        self._last: dict[str, float] = {}
        self._held: dict[str, int] = {}

    def let_through(self, reason: str) -> int | None:
        """None while this reason's line is held back; otherwise how many were held back
        since its last line."""
        now = self._clock()
        last = self._last.get(reason)
        if last is not None and now - last < self._every:
            self._held[reason] = self._held.get(reason, 0) + 1
            return None
        self._last[reason] = now
        return self._held.pop(reason, 0)


@dataclass(frozen=True)
class Revoke:
    """Someone revoked the App's authorisation: forget the sign-ins of this GitHub user."""

    person_id: int


def action_of(event: str, body: bytes) -> Revoke | Literal["ping", "check"]:
    """What a delivery asks for: nothing (a ping), a revocation, or a check of access."""
    if event == PING:
        return PING
    if event != "github_app_authorization":
        return CHECK
    try:
        parsed = json.loads(body)
        if parsed["action"] == "revoked":
            sender = parsed["sender"]["id"]
            if type(sender) is int and sender >= 1:
                return Revoke(sender)
    except (ValueError, RecursionError, KeyError, TypeError, AttributeError):
        pass
    return CHECK
