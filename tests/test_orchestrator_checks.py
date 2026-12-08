"""The loop that runs every access check: the hourly one, and the extra one a webhook delivery
asks for. The tests play it against a clock of their own."""

import asyncio
import logging
from dataclasses import dataclass, field

import pytest

from footfall.orchestrator.checks import CheckLoop, wait_or_wake


@dataclass
class Script:
    """A clock that moves only when the loop waits or a check takes time, and deliveries at
    set times. The wait stops at the next delivery, as the real one wakes for it."""

    deliveries: list[float] = field(default_factory=list)
    takes: float = 0.0  # seconds each check takes
    stop_after: int = 3  # checks, then CancelledError
    asks_during_check: bool = False  # a delivery arrives during each fresh check
    fails: set[int] = field(default_factory=set)  # numbers of the checks that raise
    now: float = 0.0
    waits: list[float] = field(default_factory=list)
    checks: list[tuple[float, bool]] = field(default_factory=list)
    loop: CheckLoop = field(init=False)

    def __post_init__(self) -> None:
        self.loop = CheckLoop(self.check, clock=lambda: self.now, wait=self.wait)

    async def wait(self, woken: asyncio.Event, seconds: float) -> None:
        self.waits.append(seconds)
        end = self.now + seconds
        upcoming = [t for t in self.deliveries if self.now < t <= end]
        self.now = upcoming[0] if upcoming else end
        if upcoming:
            self.loop.ask()

    async def check(self, fresh: bool) -> None:
        self.checks.append((self.now, fresh))
        if fresh and self.asks_during_check:
            self.loop.ask()
        self.now += self.takes
        if len(self.checks) == self.stop_after:
            raise asyncio.CancelledError
        if len(self.checks) in self.fails:
            raise RuntimeError("the check failed")


async def played(script: Script) -> Script:
    with pytest.raises(asyncio.CancelledError):
        await script.loop.run()
    return script


async def test_the_first_check_comes_a_minute_after_the_start_and_then_every_hour() -> None:
    script = await played(Script(takes=1.0))
    assert script.checks == [(60.0, False), (3661.0, False), (7262.0, False)]
    assert script.waits == [60.0, 3600.0, 3600.0]


async def test_the_first_change_after_a_quiet_spell_is_checked_ten_seconds_later() -> None:
    script = await played(Script(deliveries=[1000.0], stop_after=2))
    assert script.checks == [(60.0, False), (1010.0, True)]


async def test_a_delivery_soon_after_a_check_waits_five_minutes_from_its_start() -> None:
    script = await played(Script(deliveries=[100.0], stop_after=2))
    assert script.checks == [(60.0, False), (360.0, True)]


async def test_a_burst_of_deliveries_costs_one_check() -> None:
    script = await played(Script(deliveries=[1000.0, 1001.0, 1002.0]))
    assert script.checks == [(60.0, False), (1012.0, True), (3660.0, False)]


async def test_a_stream_of_deliveries_costs_a_check_every_five_minutes() -> None:
    script = await played(Script(deliveries=[float(t) for t in range(5, 405, 5)], stop_after=4))
    assert script.checks == [(60.0, True), (360.0, True), (660.0, True), (3660.0, False)]


async def test_a_stream_after_a_quiet_spell_is_checked_five_minutes_after_its_first_delivery() -> (
    None
):
    script = await played(Script(deliveries=[float(t) for t in range(1000, 1405, 5)]))
    assert script.checks == [(60.0, False), (1300.0, True), (1600.0, True)]


async def test_a_delivery_during_a_check_asks_for_another() -> None:
    script = await played(Script(deliveries=[1000.0], asks_during_check=True))
    assert script.checks == [(60.0, False), (1010.0, True), (1310.0, True)]


async def test_a_fresh_check_that_fails_is_tried_again_five_minutes_after_it_began() -> None:
    script = await played(Script(deliveries=[1000.0], fails={2}))
    assert script.checks == [(60.0, False), (1010.0, True), (1310.0, True)]


async def test_a_check_that_fails_is_logged_and_the_next_one_runs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[bool] = []

    async def check(fresh: bool) -> None:
        calls.append(fresh)
        if len(calls) == 1:
            raise PermissionError(13, "denied at /var/lib/secret-" + "path-marker")
        raise asyncio.CancelledError

    now = 0.0

    async def wait(woken: asyncio.Event, seconds: float) -> None:
        nonlocal now
        now += seconds

    loop = CheckLoop(check, clock=lambda: now, wait=wait)
    with caplog.at_level(logging.WARNING), pytest.raises(asyncio.CancelledError):
        await loop.run()
    assert len(calls) == 2
    assert "the access check failed (PermissionError)" in caplog.text
    assert "orchestrator/checks.py" in caplog.text  # the loop's own frame
    assert "in run" in caplog.text
    assert "secret-path-marker" not in caplog.text


async def test_waiting_ends_when_a_delivery_wakes_it() -> None:
    woken = asyncio.Event()
    task = asyncio.create_task(wait_or_wake(woken, 3600.0))
    woken.set()
    async with asyncio.timeout(1):
        await task


async def test_waiting_ends_after_its_seconds() -> None:
    async with asyncio.timeout(1):
        await wait_or_wake(asyncio.Event(), 0.0)
