"""The loop that runs every access check: the hourly one, and the extra one a webhook delivery
asks for. The tests play it against a clock of their own."""

import asyncio
import logging
from dataclasses import dataclass, field

import pytest
from django.db import DatabaseError

from footfall.orchestrator.checks import CheckLoop, Deliveries, wait_or_wake
from tests.github_fake import signature_for


@dataclass
class Script:
    """A clock that moves only when the loop waits or a check takes time, and deliveries at
    set times. The wait stops at the next delivery, as the real one wakes for it."""

    deliveries: list[float] = field(default_factory=list)
    takes: float = 0.0  # seconds each check takes
    stop_after: int = 3  # checks, then CancelledError
    asks_during_check: bool = False  # a delivery arrives during each fresh check
    fails: set[int] = field(default_factory=set)  # numbers of the checks that raise
    stops: set[int] = field(default_factory=set)  # numbers of the checks that return False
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

    async def check(self, fresh: bool) -> bool:
        self.checks.append((self.now, fresh))
        if fresh and self.asks_during_check:
            self.loop.ask()
        self.now += self.takes
        if len(self.checks) == self.stop_after:
            raise asyncio.CancelledError
        if len(self.checks) in self.fails:
            raise RuntimeError("the check failed")
        return len(self.checks) not in self.stops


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


async def test_a_fresh_check_that_returns_false_is_tried_again_five_minutes_after_it_began() -> (
    None
):
    script = await played(Script(deliveries=[1000.0], stops={2}, takes=7.0))
    assert script.checks == [(60.0, False), (1010.0, True), (1310.0, True)]


async def test_an_hourly_check_that_returns_false_waits_for_the_next_hour() -> None:
    script = await played(Script(stops={1}, takes=1.0))
    assert script.checks == [(60.0, False), (3661.0, False), (7262.0, False)]


async def test_a_check_that_fails_is_logged_and_the_next_one_runs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[bool] = []

    async def check(fresh: bool) -> bool:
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


# ---------------------------------------------------------------- deliveries

SECRET = "hook-c0de"
ID = "9f1c0e7a-5b1d-11ee-8c99-0242ac120002"


class Fake:
    """Stands in for the accounts and the loop behind `Deliveries`."""

    def __init__(self, secret: str | None = SECRET) -> None:
        self.secret = secret
        self.revoked: list[int] = []
        self.asked = 0
        self.gate: asyncio.Event | None = None
        self.fails: Exception | None = None
        self.ticks: dict[int, int] = {}  # event-loop turns a person's revocation takes
        self.now = 0.0
        self.deliveries = Deliveries(
            secret=self._secret, revoke=self._revoke, ask=self._ask, clock=lambda: self.now
        )

    async def _secret(self) -> str | None:
        return self.secret

    async def _revoke(self, person_id: int) -> bool:
        if self.gate is not None:
            await self.gate.wait()
        for _ in range(self.ticks.get(person_id, 0)):
            await asyncio.sleep(0)
        if self.fails is not None:
            raise self.fails
        self.revoked.append(person_id)
        return True

    def _ask(self) -> None:
        self.asked += 1


REVOKED = b'{"action": "revoked", "sender": {"id": 583231}}'


async def test_a_signed_delivery_is_taken_and_asks_for_a_check() -> None:
    fake = Fake()
    body = b'{"action": "removed"}'
    assert await fake.deliveries.take(
        "installation_repositories", ID, signature_for(SECRET, body), body
    )
    assert fake.asked == 1


async def test_a_refused_delivery_is_not_remembered() -> None:
    fake = Fake()
    body = b'{"action": "removed"}'
    wrong = signature_for("another", body)
    assert await fake.deliveries.take("installation", ID, wrong, body) is False
    assert fake.asked == 0
    assert await fake.deliveries.take("installation", ID, signature_for(SECRET, body), body)
    assert fake.asked == 1


async def test_every_delivery_is_refused_without_a_secret(caplog: pytest.LogCaptureFixture) -> None:
    fake = Fake(secret=None)
    body = b"{}"
    with caplog.at_level(logging.INFO):
        assert await fake.deliveries.take("ping", ID, signature_for(SECRET, body), body) is False
    assert fake.asked == 0
    assert f"refused delivery {ID} (ping): the orchestrator has no webhook secret" in caplog.text


async def test_forged_deliveries_write_one_line_a_minute_with_a_count_of_the_rest(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = Fake()
    body = b"{}"
    wrong = signature_for("another", body)
    with caplog.at_level(logging.INFO):
        assert not await fake.deliveries.take("ping", "one", wrong, body)
        fake.now = 30.0
        assert not await fake.deliveries.take("ping", "two", wrong, body)
        first = [r for r in caplog.records if "refused" in r.getMessage()]
        assert [r.levelno for r in first] == [logging.WARNING]
        assert not first[0].getMessage().endswith("since the last line")
        fake.now = 60.0
        assert not await fake.deliveries.take("ping", "three", wrong, body)
    refused = [r.getMessage() for r in caplog.records if "refused" in r.getMessage()]
    assert len(refused) == 2
    assert refused[1] == (
        "refused delivery three (ping): its signature does not match"
        "; 1 more like it since the last line"
    )


async def test_a_missing_secret_and_a_bad_signature_each_write_their_own_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    body = b"{}"
    wrong = signature_for("another", body)
    fake = Fake()
    other = Fake(secret=None)
    other.deliveries = Deliveries(
        secret=other._secret, revoke=other._revoke, ask=other._ask, clock=lambda: 0.0
    )
    with caplog.at_level(logging.INFO):
        assert not await fake.deliveries.take("ping", "one", wrong, body)
        assert not await fake.deliveries.take("ping", "two", wrong, body)
        assert not await other.deliveries.take("ping", "three", wrong, body)
        assert not await other.deliveries.take("ping", "four", wrong, body)
    refused = [r.getMessage() for r in caplog.records if "refused" in r.getMessage()]
    assert len(refused) == 2
    assert "its signature does not match" in refused[0]
    assert "has no webhook secret" in refused[1]


async def test_a_delivery_seen_already_is_taken_and_does_nothing_more(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = Fake()
    body = b'{"action": "added"}'
    signature = signature_for(SECRET, body)
    with caplog.at_level(logging.INFO):
        assert await fake.deliveries.take("installation", ID, signature, body)
        assert await fake.deliveries.take("installation", ID, signature, body)
    assert fake.asked == 1
    assert f"skipped delivery {ID} (installation): taken already" in caplog.text


async def test_a_ping_is_taken_and_asks_for_nothing() -> None:
    fake = Fake()
    body = b'{"zen": "Keep it logically awesome."}'
    assert await fake.deliveries.take("ping", ID, signature_for(SECRET, body), body)
    assert fake.asked == 0
    assert fake.revoked == []


async def test_a_revoked_authorisation_revokes_its_sender_and_asks_for_no_check() -> None:
    fake = Fake()
    assert await fake.deliveries.take(
        "github_app_authorization", ID, signature_for(SECRET, REVOKED), REVOKED
    )
    await fake.deliveries.finish()
    assert fake.revoked == [583231]
    assert fake.asked == 0


async def test_take_answers_before_the_revocation_ends() -> None:
    fake = Fake()
    fake.gate = asyncio.Event()
    assert await fake.deliveries.take(
        "github_app_authorization", ID, signature_for(SECRET, REVOKED), REVOKED
    )
    await asyncio.sleep(0)
    assert fake.revoked == []
    fake.gate.set()
    await fake.deliveries.finish()
    assert fake.revoked == [583231]


async def test_a_revocation_that_fails_is_logged_by_its_class(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = Fake()
    fake.fails = DatabaseError("secret-row-marker")
    with caplog.at_level(logging.INFO):
        assert await fake.deliveries.take(
            "github_app_authorization", ID, signature_for(SECRET, REVOKED), REVOKED
        )
        await fake.deliveries.finish()
    assert "the revocation failed (DatabaseError)" in caplog.text
    failed = [r for r in caplog.records if "the revocation failed" in r.getMessage()]
    assert [r.levelno for r in failed] == [logging.ERROR]
    assert "in _revoking" in caplog.text
    assert "secret-row-marker" not in caplog.text


async def test_a_delivery_is_logged_by_its_event_and_id_and_never_its_body_or_signature(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = Fake()
    body = b'{"action": "added", "marker": "body-marker-7731"}'
    good = signature_for(SECRET, body)
    bad = signature_for("another", body)
    with caplog.at_level(logging.DEBUG):
        assert await fake.deliveries.take("installation", ID, good, body)
        assert not await fake.deliveries.take("installation", "other-id", bad, body)
    assert f"took delivery {ID} (installation)" in caplog.text
    assert "refused delivery other-id (installation): its signature does not match" in caplog.text
    for secret in ("body-marker-7731", good[7:], bad[7:], SECRET):
        assert secret not in caplog.text


async def test_a_delivery_whose_revocation_failed_can_be_delivered_again() -> None:
    fake = Fake()
    fake.fails = DatabaseError("secret-row-marker")
    signature = signature_for(SECRET, REVOKED)
    assert await fake.deliveries.take("github_app_authorization", ID, signature, REVOKED)
    await fake.deliveries.finish()
    assert fake.revoked == []
    fake.fails = None
    assert await fake.deliveries.take("github_app_authorization", ID, signature, REVOKED)
    await fake.deliveries.finish()
    assert fake.revoked == [583231]


async def test_a_revocation_started_while_finish_waits_is_awaited_too() -> None:
    fake = Fake()
    fake.gate = asyncio.Event()
    fake.ticks[7] = 20  # the late one takes longer than the first
    later = b'{"action": "revoked", "sender": {"id": 7}}'
    assert await fake.deliveries.take(
        "github_app_authorization", ID, signature_for(SECRET, REVOKED), REVOKED
    )
    finishing = asyncio.create_task(fake.deliveries.finish())
    await asyncio.sleep(0)
    assert await fake.deliveries.take(
        "github_app_authorization", "another-id", signature_for(SECRET, later), later
    )
    fake.gate.set()
    await asyncio.wait_for(finishing, 5)
    assert fake.revoked == [583231, 7]
