"""The loop that runs every access check.

One check runs a minute after the start, so that a restart does not put it off by an hour, and
then once an hour. A webhook delivery asks for an extra, fresh one through `ask`. The check
waits `SETTLE` seconds after the latest delivery, so that a burst of them costs one check, but
never longer than `GAP` seconds after the first delivery it has not yet answered, so that a
stream of them cannot put it off for ever. No check begins within `GAP` seconds of the start of
the last, so a stream costs at most twelve an hour. A check that fails for any reason is logged
by its class and frames, never its message, and the loop carries on.

`Deliveries` takes a webhook delivery the web process passes on: it checks the signature,
skips a redelivery, and asks the loop for a check or ends a revoked person's access. It logs
a delivery's id and event and nothing else of it, never its body or signature.
"""

import asyncio
import contextlib
import logging
import math
import time
import traceback
from collections.abc import Awaitable, Callable
from typing import Final

from footfall.webhook import (
    CHECK,
    REMEMBERED,
    RecentDeliveries,
    Revoke,
    action_of,
    signed,
)

LOG = logging.getLogger(__name__)

FIRST_CHECK: Final = 60.0  # seconds from the start to the first hourly check
CHECK_EVERY: Final = 3600.0  # seconds from one hourly check to the next
SETTLE: Final = 10.0  # seconds a delivery waits for others before its check
GAP: Final = 300.0  # seconds from the start of one check to the earliest start of the next

type Wait = Callable[[asyncio.Event, float], Awaitable[None]]


async def wait_or_wake(woken: asyncio.Event, seconds: float) -> None:
    """Return after `seconds`, or sooner when `woken` is set."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(woken.wait(), seconds)


class CheckLoop:
    """Runs `check(fresh)` when one is due: hourly, or soon after `ask`."""

    def __init__(
        self,
        check: Callable[[bool], Awaitable[None]],
        *,
        clock: Callable[[], float] = time.monotonic,
        wait: Wait = wait_or_wake,
    ) -> None:
        self._check = check
        self._clock = clock
        self._wait = wait
        self._woken = asyncio.Event()
        self._hourly_due = clock() + FIRST_CHECK
        self._asked = False
        self._first = 0.0  # the first delivery not yet answered
        self._latest = 0.0  # the latest delivery
        self._last_began = -math.inf

    def ask(self) -> None:
        """A delivery: ask for a fresh check soon. It waits `SETTLE` seconds for more
        deliveries, and no longer than `GAP` seconds from the first one unanswered."""
        self._latest = self._clock()
        if not self._asked:
            self._first = self._latest
        self._asked = True
        self._woken.set()

    async def run(self) -> None:
        """Run checks until cancelled. A fresh check that fails raises the flag again, so that
        the delivery that asked for it is not lost: the retry comes `GAP` seconds after the
        failed check began. A check that was not fresh waits for the next hourly one."""
        while True:
            self._woken.clear()  # first, so that a delivery after this still wakes the wait
            now = self._clock()
            asked_due = min(self._latest + SETTLE, self._first + GAP) if self._asked else math.inf
            due = max(min(self._hourly_due, asked_due), self._last_began + GAP)
            if due > now:
                await self._wait(self._woken, due - now)
                continue
            fresh = self._asked
            if now >= self._latest + SETTLE:
                self._asked = False
            else:  # deliveries still arriving: the next check answers those from here on
                self._first = now
            self._last_began = now
            hourly = now >= self._hourly_due
            try:
                await self._check(fresh)
            except Exception as error:  # noqa: BLE001  # any kind, logged by class and frames
                LOG.warning(
                    "the access check failed (%s); the next one tries again\n%s",
                    type(error).__name__,
                    "".join(traceback.format_tb(error.__traceback__)),
                )
                if fresh:
                    self._asked = True
                    self._first = now
            if hourly:
                self._hourly_due = self._clock() + CHECK_EVERY


class Deliveries:
    """Verifies and acts on the webhook deliveries the web process passes on.

    Everything here runs on the orchestrator's event loop, which `RecentDeliveries` needs,
    since it is not thread-safe. `secret` gives the webhook secret or None, `revoke` ends a
    person's access, and `ask` asks the check loop for a fresh check."""

    def __init__(
        self,
        *,
        secret: Callable[[], Awaitable[str | None]],
        revoke: Callable[[int], Awaitable[bool]],
        ask: Callable[[], None],
        remembered: int = REMEMBERED,
    ) -> None:
        self._secret = secret
        self._revoke = revoke
        self._ask = ask
        self._recent = RecentDeliveries(remembered)
        self._revocations: set[asyncio.Task[None]] = set()

    async def take(self, event: str, delivery: str, signature: str, body: bytes) -> bool:
        """Act on one delivery. True when it is taken, or was taken already; false when it is
        refused, for want of a secret or for a signature that does not match. A revocation
        runs on after this returns."""
        secret = await self._secret()
        if not secret:
            LOG.warning(
                "refused delivery %s (%s): the orchestrator has no webhook secret", delivery, event
            )
            return False
        if not signed(secret, body, signature):
            LOG.warning("refused delivery %s (%s): its signature does not match", delivery, event)
            return False
        if not self._recent.first(delivery):
            LOG.info("skipped delivery %s (%s): taken already", delivery, event)
            return True
        LOG.info("took delivery %s (%s)", delivery, event)
        action = action_of(event, body)
        if isinstance(action, Revoke):
            task = asyncio.create_task(self._revoking(delivery, action.person_id))
            self._revocations.add(task)
            task.add_done_callback(self._revocations.discard)
        elif action == CHECK:
            self._ask()
        return True

    async def _revoking(self, delivery: str, person_id: int) -> None:
        try:
            await self._revoke(person_id)
        except Exception as error:  # noqa: BLE001  # any kind, logged by class and frames
            LOG.warning(
                "the revocation failed (%s)\n%s",
                type(error).__name__,
                "".join(traceback.format_tb(error.__traceback__)),
            )
            # GitHub redelivers on a failure to answer; the redelivery must be acted on.
            self._recent.forget(delivery)

    async def finish(self) -> None:
        """Wait until no revocation is under way, including one that starts meanwhile."""
        while self._revocations:
            await asyncio.gather(*self._revocations)
            await asyncio.sleep(0)  # let each finished task leave the set
