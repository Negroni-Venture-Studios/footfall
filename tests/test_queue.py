"""The queue's order and limits, recovery after a restart, and the retention sweep."""

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from asgiref.sync import sync_to_async

from footfall.hosts import Hosts
from footfall.orchestrator.queue import Queue, QueueFull, recover, remove_workspace, sweep
from footfall.orchestrator.run import FAILED_FIRST
from footfall.orchestrator.settings import Limits, LimitsError, load_limits
from footfall.runs.models import (
    Charge,
    Finding,
    FindingGroup,
    MonthSpend,
    Run,
    RunPersona,
    Step,
)
from footfall.workspace import hold_workspace

LIMITS = Limits(
    personas_per_run=12,
    personas_at_once=12,
    queued_runs=20,
    day_ceiling_usd=50.0,
    retention_days=14,
)
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
NO_WORKSPACES = Path("/nonexistent-footfall-workspaces")  # recovery finds none to delete


def _id(n: int) -> str:
    return "r_" + "abcdefghijklmnopqrstuvwxyz"[:25] + "abcdefg"[n]


class Gates:
    """A `start` that records the order runs began in and holds each until released."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.ended: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}

    async def start(self, run_id: str) -> None:
        self.started.append(run_id)
        gate = self.gates.setdefault(run_id, asyncio.Event())
        await gate.wait()
        self.ended.append(run_id)

    def release(self, run_id: str) -> None:
        self.gates.setdefault(run_id, asyncio.Event()).set()


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def _serving(queue: Queue) -> asyncio.Task[None]:
    task = asyncio.create_task(queue.serve())
    await _settle()
    return task


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_the_head_run_waits_and_nothing_overtakes_it() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    a, b, c = _id(0), _id(1), _id(2)
    assert [queue.submit(a, 8), queue.submit(b, 6), queue.submit(c, 1)] == [1, 2, 3]
    serving = await _serving(queue)
    # The 8 runs. The 6 does not fit beside it, and the 1, which would, does not overtake it.
    assert gates.started == [a]
    gates.release(a)
    await _settle()
    # The 6 starts, and the 1 starts beside it, as 12 slots hold 6 and 1.
    assert gates.started == [a, b, c]
    gates.release(b)
    gates.release(c)
    await _settle()
    assert gates.ended == [a, b, c]
    await _stop(serving)


async def test_a_run_that_does_not_fit_beside_the_running_ones_keeps_the_others_behind() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    a, b, c = _id(0), _id(1), _id(2)
    queue.submit(a, 8)
    queue.submit(b, 6)
    queue.submit(c, 1)
    serving = await _serving(queue)
    assert gates.started == [a]
    gates.release(c)  # Releasing a run that has not started changes nothing.
    await _settle()
    assert gates.started == [a]
    gates.release(a)
    gates.release(b)
    await _settle()
    assert gates.started == [a, b, c]
    await _stop(serving)


async def test_two_runs_submitted_together_both_run() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    serving = await _serving(queue)
    a, b = _id(0), _id(1)
    queue.submit(a, 5)
    queue.submit(b, 5)
    await _settle()
    assert gates.started == [a, b]
    await _stop(serving)


async def test_a_run_submitted_to_an_idle_queue_starts() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    serving = await _serving(queue)
    queue.submit(_id(0), 1)
    await _settle()
    assert gates.started == [_id(0)]
    await _stop(serving)


async def test_a_run_submitted_while_the_queue_is_held_starts_only_when_the_hold_ends() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    serving = await _serving(queue)
    async with queue.held():
        queue.submit(_id(0), 1)
        await _settle()
        assert gates.started == []
        assert queue.place(_id(0)) == 1
    await _settle()
    assert gates.started == [_id(0)]
    await _stop(serving)


async def test_a_hold_is_released_when_its_body_raises_or_is_cancelled() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    serving = await _serving(queue)
    with pytest.raises(RuntimeError):
        async with queue.held():
            raise RuntimeError("the body failed")
    queue.submit(_id(0), 1)
    await _settle()
    assert gates.started == [_id(0)]

    async def hold() -> None:
        async with queue.held():
            await asyncio.Event().wait()

    task = asyncio.create_task(hold())
    await _settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    queue.submit(_id(1), 1)
    await _settle()
    assert gates.started == [_id(0), _id(1)]
    await _stop(serving)


async def test_two_holds_keep_the_queue_held_until_both_end() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    serving = await _serving(queue)
    async with queue.held():
        async with queue.held():
            queue.submit(_id(0), 1)
        await _settle()
        assert gates.started == []
    await _settle()
    assert gates.started == [_id(0)]
    await _stop(serving)


def test_the_queue_refuses_a_run_past_its_limit() -> None:
    queue = Queue(Limits(12, 12, 2, 50.0, 14), Gates().start)
    queue.submit(_id(0), 1)
    queue.submit(_id(1), 1)
    with pytest.raises(QueueFull, match="2"):
        queue.submit(_id(2), 1)


def test_a_run_with_more_personas_than_a_run_may_have_is_refused() -> None:
    queue = Queue(Limits(5, 12, 20, 50.0, 14), Gates().start)
    with pytest.raises(ValueError, match="5"):
        queue.submit(_id(0), 6)
    assert queue.submit(_id(0), 5) == 1


def test_the_queue_reads_its_limits_at_each_submit() -> None:
    queue = Queue(Limits(12, 12, 1, 50.0, 14), Gates().start)
    queue.submit(_id(0), 1)
    with pytest.raises(QueueFull):
        queue.submit(_id(1), 1)
    queue.limits = Limits(12, 12, 2, 50.0, 14)
    assert queue.submit(_id(1), 1) == 2
    queue.limits = Limits(3, 4, 2, 50.0, 14)
    with pytest.raises(ValueError, match="at most 3 personas"):
        queue.submit(_id(2), 4)


async def test_lowering_personas_at_once_stops_no_running_run() -> None:
    gates = Gates()
    queue = Queue(Limits(4, 4, 20, 50.0, 14), gates.start)
    a, b, c = _id(0), _id(1), _id(2)
    queue.submit(a, 4)
    serving = await _serving(queue)
    assert gates.started == [a]
    queue.limits = Limits(2, 2, 20, 50.0, 14)
    queue.submit(b, 2)
    queue.submit(c, 2)
    await _settle()
    # The run of 4 carries on; the queue starts nothing until it ends.
    assert gates.started == [a]
    assert gates.ended == []
    assert queue.active()
    gates.release(a)
    await _settle()
    assert gates.ended == [a]
    # Two personas may run at once now, so the second queued run waits for the first.
    assert gates.started == [a, b]
    gates.release(b)
    await _settle()
    assert gates.started == [a, b, c]
    await _stop(serving)


def test_a_run_of_no_personas_is_refused() -> None:
    queue = Queue(LIMITS, Gates().start)
    with pytest.raises(ValueError, match="at least 1"):
        queue.submit(_id(0), 0)


async def test_a_cancelled_run_leaves_the_queue_and_the_next_moves_up() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    a, b, c = _id(0), _id(1), _id(2)
    queue.submit(a, 8)
    queue.submit(b, 6)
    queue.submit(c, 1)
    serving = await _serving(queue)
    assert queue.cancel(b) is True
    await _settle()
    assert gates.started == [a, c]  # With the 6 gone the 1 is the head, and fits.
    assert queue.cancel(b) is False
    await _stop(serving)


async def test_place_is_a_waiting_runs_place_and_none_once_it_has_started() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    a, b, c = _id(0), _id(1), _id(2)
    queue.submit(a, 8)
    queue.submit(b, 6)
    queue.submit(c, 1)
    assert [queue.place(a), queue.place(b), queue.place(c)] == [1, 2, 3]
    serving = await _serving(queue)
    # The 8 has started, so the 6 is the head now.
    assert [queue.place(a), queue.place(b), queue.place(c)] == [None, 1, 2]
    queue.cancel(b)
    assert queue.place(c) == 1
    assert queue.place(_id(5)) is None
    await _stop(serving)


async def test_cancel_never_touches_a_run_that_has_started_or_is_unknown() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    queue.submit(_id(0), 1)
    serving = await _serving(queue)
    assert queue.cancel(_id(0)) is False
    assert queue.cancel(_id(5)) is False
    await _settle()
    assert gates.ended == []
    await _stop(serving)


async def test_a_start_that_raises_frees_its_slots_and_the_queue_keeps_serving(
    caplog: pytest.LogCaptureFixture,
) -> None:
    started: list[str] = []

    async def start(run_id: str) -> None:
        started.append(run_id)
        if run_id == _id(0):
            raise RuntimeError("secret-token-in-a-message")

    queue = Queue(Limits(12, 12, 20, 50.0, 14), start)
    queue.submit(_id(0), 12)
    queue.submit(_id(1), 12)
    with caplog.at_level(logging.ERROR):
        serving = await _serving(queue)
    assert started == [_id(0), _id(1)]
    assert "RuntimeError" in caplog.text
    assert "secret-token-in-a-message" not in caplog.text
    assert caplog.records[0].exc_info is None
    await _stop(serving)


async def test_a_run_that_ends_frees_its_slots_for_a_later_submit() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    serving = await _serving(queue)
    queue.submit(_id(0), 12)
    await _settle()
    gates.release(_id(0))
    await _settle()
    queue.submit(_id(1), 12)
    await _settle()
    assert gates.started == [_id(0), _id(1)]
    await _stop(serving)


async def test_stopping_the_queue_stops_the_runs_it_started() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    queue.submit(_id(0), 1)
    serving = await _serving(queue)
    assert gates.started == [_id(0)]
    await _stop(serving)
    await _settle()
    assert gates.ended == []  # The run was cancelled, not allowed to finish.


# ----------------------------------------------------------------- limits


def test_the_limits_default() -> None:
    assert load_limits({}) == Limits(12, 12, 20, 50.0, 14)


def test_the_limits_are_read_from_the_environment() -> None:
    environ = {
        "FOOTFALL_MAX_PERSONAS_PER_RUN": "3",
        "FOOTFALL_MAX_PERSONAS_AT_ONCE": "7",
        "FOOTFALL_MAX_QUEUED_RUNS": "9",
        "FOOTFALL_DAILY_SPEND_USD": "12.5",
        "FOOTFALL_RETENTION_DAYS": "30",
    }
    assert load_limits(environ) == Limits(
        3,
        7,
        9,
        12.5,
        30,
        from_environment=frozenset(
            {
                "personas_per_run",
                "personas_at_once",
                "queued_runs",
                "day_ceiling_usd",
                "retention_days",
            }
        ),
    )


def test_the_run_ceiling_comes_from_the_environment() -> None:
    assert load_limits({}).run_ceiling_usd == Decimal("12")
    found = load_limits({"FOOTFALL_RUN_COST_CEILING_USD": "7.5"}).run_ceiling_usd
    assert found == Decimal("7.50")
    assert str(found) == "7.50"


@pytest.mark.parametrize("value", ["0", "0.001", "1000.01", "1.234", "", "lots", "-2", "nan"])
def test_a_run_ceiling_the_command_line_would_refuse_stops_the_service(value: str) -> None:
    with pytest.raises(LimitsError, match="FOOTFALL_RUN_COST_CEILING_USD"):
        load_limits({"FOOTFALL_RUN_COST_CEILING_USD": value})


def test_limits_say_which_values_the_environment_set() -> None:
    assert load_limits({}).from_environment == frozenset()
    environ = {"FOOTFALL_RETENTION_DAYS": "30", "FOOTFALL_RUN_COST_CEILING_USD": "5"}
    assert load_limits(environ).from_environment == {"retention_days", "run_ceiling_usd"}


def test_days_runs_are_kept_in_the_environment_run_to_a_hundred_years() -> None:
    assert load_limits({"FOOTFALL_RETENTION_DAYS": "36500"}).retention_days == 36500
    with pytest.raises(LimitsError, match=r"FOOTFALL_RETENTION_DAYS.*36500.*'36501'"):
        load_limits({"FOOTFALL_RETENTION_DAYS": "36501"})


def test_a_limit_that_is_not_a_whole_number_stops_the_service() -> None:
    with pytest.raises(ValueError, match=r"FOOTFALL_MAX_PERSONAS_AT_ONCE.*1\.5"):
        load_limits({"FOOTFALL_MAX_PERSONAS_AT_ONCE": "1.5"})


@pytest.mark.parametrize("value", ["0", "-3", "", " 4", "four", "٣", "1e2", "9" * 5000])
@pytest.mark.parametrize(
    "name",
    [
        "FOOTFALL_MAX_PERSONAS_PER_RUN",
        "FOOTFALL_MAX_PERSONAS_AT_ONCE",
        "FOOTFALL_MAX_QUEUED_RUNS",
        "FOOTFALL_RETENTION_DAYS",
    ],
)
def test_a_count_below_one_or_not_a_number_is_refused(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=name):
        load_limits({name: value})


@pytest.mark.parametrize("value", ["0", "0.0", "-5", "", "nan", "inf", "1e3", "ten", "9" * 400])
def test_a_day_ceiling_that_is_not_a_finite_positive_number_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match="FOOTFALL_DAILY_SPEND_USD"):
        load_limits({"FOOTFALL_DAILY_SPEND_USD": value})


def test_a_persona_limit_above_the_number_that_may_run_at_once_is_refused() -> None:
    with pytest.raises(
        ValueError, match=r"FOOTFALL_MAX_PERSONAS_PER_RUN.*FOOTFALL_MAX_PERSONAS_AT_ONCE"
    ):
        load_limits({"FOOTFALL_MAX_PERSONAS_PER_RUN": "13"})


def test_a_run_needing_more_slots_than_may_run_at_once_is_refused() -> None:
    queue = Queue(Limits(12, 4, 20, 50.0, 14), Gates().start)
    with pytest.raises(ValueError, match="4"):
        queue.submit(_id(0), 5)


async def test_a_run_awaiting_approval_never_starts() -> None:
    gates = Gates()
    queue = Queue(LIMITS, gates.start)
    held, waiting = _id(0), _id(1)
    queue.await_approval(held, 2)
    queue.submit(waiting, 3)
    serving = await _serving(queue)
    assert gates.started == [waiting]
    await _stop(serving)


def test_a_run_awaiting_approval_counts_towards_the_limit() -> None:
    queue = Queue(Limits(12, 12, 2, 50.0, 14), Gates().start)
    queue.submit(_id(0), 1)
    queue.await_approval(_id(1), 1)
    with pytest.raises(QueueFull, match="the queue already holds 2 runs"):
        queue.submit(_id(2), 1)
    with pytest.raises(QueueFull, match="the queue already holds 2 runs"):
        queue.await_approval(_id(2), 1)


def test_a_run_awaiting_approval_is_refused_the_slots_a_run_could_never_have() -> None:
    queue = Queue(Limits(4, 3, 20, 50.0, 14), Gates().start)
    with pytest.raises(ValueError, match="at most 3 personas may run at once"):
        queue.await_approval(_id(0), 4)
    with pytest.raises(ValueError, match="at least 1 slot"):
        queue.await_approval(_id(0), 0)


def test_take_awaiting_gives_the_slots_once() -> None:
    queue = Queue(LIMITS, Gates().start)
    queue.await_approval(_id(0), 3)
    assert queue.take_awaiting(_id(0)) == 3
    assert queue.take_awaiting(_id(0)) is None
    assert queue.take_awaiting(_id(1)) is None


def test_requeue_puts_the_run_at_the_back_past_the_limit() -> None:
    queue = Queue(Limits(12, 12, 2, 50.0, 14), Gates().start)
    queue.await_approval(_id(0), 1)
    queue.submit(_id(1), 1)
    assert queue.take_awaiting(_id(0)) == 1
    queue.submit(_id(2), 1)  # the count the taken run freed goes to a run made meanwhile
    assert queue.requeue(_id(0), 1) == 3
    assert queue.place(_id(0)) == 3


def test_cancel_takes_a_run_awaiting_approval() -> None:
    queue = Queue(LIMITS, Gates().start)
    queue.await_approval(_id(0), 2)
    assert queue.cancel(_id(0)) is True
    assert queue.take_awaiting(_id(0)) is None
    assert queue.cancel(_id(0)) is False


def test_a_run_awaiting_approval_has_no_place() -> None:
    queue = Queue(LIMITS, Gates().start)
    queue.await_approval(_id(0), 2)
    assert queue.place(_id(0)) is None


# ----------------------------------------------------------------- recovery


class FakeRunner:
    def __init__(self, fail_for: set[str] | None = None) -> None:
        self.stopped: list[str] = []
        self.fail_for = fail_for or set()

    async def stop(self, run_id: str) -> None:
        self.stopped.append(run_id)
        if run_id in self.fail_for:
            raise ConnectionError("a path /secret/place")

    # The rest of the protocol is never used by recover.
    async def prepare(self, *args: object) -> str | None:
        raise AssertionError

    async def start_app(self, *args: object) -> str:
        raise AssertionError

    async def start_browsers(self, *args: object) -> str:
        raise AssertionError

    async def logs(self, *args: object) -> str:
        raise AssertionError

    async def hosts(self, *args: object) -> Hosts | None:
        raise AssertionError


class _RecordingQueue(Queue):
    """A queue that notes each submit it accepts."""

    def __init__(
        self,
        limits: Limits,
        start: Callable[[str], Awaitable[None]],
        submitted: list[tuple[str, int]],
    ) -> None:
        super().__init__(limits, start)
        self._submitted = submitted
        self.order: list[tuple[str, str]] = []

    def submit(self, run_id: str, slots: int) -> int:
        place = super().submit(run_id, slots)
        self._submitted.append((run_id, slots))
        self.order.append(("submitted", run_id))
        return place

    def await_approval(self, run_id: str, slots: int) -> None:
        super().await_approval(run_id, slots)
        self.order.append(("held", run_id))


class Recorder:
    def __init__(self, limits: Limits = LIMITS) -> None:
        self.submitted: list[tuple[str, int]] = []
        self.queue = _RecordingQueue(limits, self._start, self.submitted)

    async def _start(self, run_id: str) -> None:
        raise AssertionError


def _row(n: int, state: str, mode: str = "full", personas: int = 2, **fields: object) -> Run:
    return Run.objects.create(
        id=_id(n),
        state=state,
        mode=mode,
        app_name="shop",
        source="/work/shop",
        brief="Buy a mug.",
        model="a-model",
        persona_ids=[f"p{i}" for i in range(personas)],
        cost_ceiling_usd=3,
        **fields,
    )


async def test_runs_left_running_are_failed_and_stopped_and_queued_runs_keep_their_places(
    async_database: Path,
) -> None:
    await sync_to_async(_row)(0, "running")
    await sync_to_async(_row)(1, "queued", personas=3)
    runner = FakeRunner()
    recorder = Recorder()
    await recover(recorder.queue, runner, NO_WORKSPACES)
    failed = await Run.objects.aget(id=_id(0))
    assert failed.state == "failed"
    assert failed.reason == "the orchestrator restarted"
    assert failed.finished_at is not None
    assert failed.hosts is None  # recover reads no hosts: the page says it has no record
    assert runner.stopped == [_id(0)]
    assert recorder.submitted == [(_id(1), 3)]
    assert (await Run.objects.aget(id=_id(1))).state == "queued"


async def test_every_stage_of_a_run_in_progress_is_failed_and_stopped(
    async_database: Path,
) -> None:
    for n, state in enumerate(["preparing", "checking", "running", "merging"]):
        await sync_to_async(_row)(n, state)
    await sync_to_async(_row)(4, "finished")
    runner = FakeRunner()
    await recover(Recorder().queue, runner, NO_WORKSPACES)
    assert sorted(runner.stopped) == sorted(_id(n) for n in range(4))
    assert (await Run.objects.aget(id=_id(4))).state == "finished"
    assert await Run.objects.filter(state="failed").acount() == 4


async def test_queued_runs_are_submitted_in_the_order_they_were_made_with_their_slots(
    async_database: Path,
) -> None:
    early = NOW - timedelta(hours=3)
    for n, (mode, personas, hours) in enumerate([("full", 4, 1), ("quick", 4, 2), ("full", 2, 3)]):
        await sync_to_async(_row)(n, "queued", mode, personas)
        await Run.objects.filter(id=_id(n)).aupdate(created_at=early + timedelta(hours=3 - hours))
    recorder = Recorder()
    await recover(recorder.queue, FakeRunner(), NO_WORKSPACES)
    # Made in the order 2, 1, 0; a quick run takes one slot whatever its personas.
    assert recorder.submitted == [(_id(2), 2), (_id(1), 1), (_id(0), 4)]


async def test_a_queued_run_that_no_longer_fits_is_failed_and_the_rest_are_submitted(
    async_database: Path,
) -> None:
    await sync_to_async(_row)(0, "queued", personas=6)  # Over the lowered limit of 5.
    await sync_to_async(_row)(1, "queued", personas=2)
    await Run.objects.filter(id=_id(0)).aupdate(created_at=NOW - timedelta(hours=2))
    await Run.objects.filter(id=_id(1)).aupdate(created_at=NOW - timedelta(hours=1))
    recorder = Recorder(Limits(5, 12, 20, 50.0, 14))
    await recover(recorder.queue, FakeRunner(), NO_WORKSPACES)
    refused = await Run.objects.aget(id=_id(0))
    assert refused.state == "failed"
    assert "5" in refused.reason
    assert refused.finished_at is not None
    assert recorder.submitted == [(_id(1), 2)]


REASON = "Personas running at once is now 2, fewer than this run's 4 personas."


async def test_lowering_personas_at_once_below_a_queued_run_fails_it_and_starts_the_next(
    async_database: Path,
) -> None:
    await sync_to_async(_row)(0, "queued", personas=4)
    await sync_to_async(_row)(1, "queued", personas=2)
    gates = Gates()
    queue = Queue(Limits(4, 4, 20, 50.0, 14), gates.start)
    queue.submit(_id(0), 4)
    queue.submit(_id(1), 2)
    queue.limits = Limits(2, 2, 20, 50.0, 14)
    serving = await _serving(queue)
    for _ in range(20):
        await asyncio.sleep(0.01)
    failed = await Run.objects.aget(id=_id(0))
    assert (failed.state, failed.reason) == ("failed", REASON)
    assert failed.finished_at is not None
    assert gates.started == [_id(1)]
    assert queue.place(_id(0)) is None
    assert (await Run.objects.aget(id=_id(1))).state == "queued"  # `start` is the fake's
    await _stop(serving)


async def test_a_run_already_running_is_left_when_personas_at_once_is_lowered(
    async_database: Path,
) -> None:
    await sync_to_async(_row)(0, "queued", personas=4)
    gates = Gates()
    queue = Queue(Limits(4, 4, 20, 50.0, 14), gates.start)
    queue.submit(_id(0), 4)
    serving = await _serving(queue)
    queue.limits = Limits(2, 2, 20, 50.0, 14)
    await _settle()
    assert gates.started == [_id(0)]
    assert (await Run.objects.aget(id=_id(0))).state == "queued"  # untouched by the queue
    await _stop(serving)


async def test_a_queued_run_too_big_for_personas_at_once_is_failed_after_a_restart_too(
    async_database: Path,
) -> None:
    await sync_to_async(_row)(0, "queued", personas=4)
    await sync_to_async(_row)(1, "queued", personas=2)
    await Run.objects.filter(id=_id(0)).aupdate(created_at=NOW - timedelta(hours=2))
    await Run.objects.filter(id=_id(1)).aupdate(created_at=NOW - timedelta(hours=1))
    recorder = Recorder(Limits(2, 2, 20, 50.0, 14))
    await recover(recorder.queue, FakeRunner(), NO_WORKSPACES)
    failed = await Run.objects.aget(id=_id(0))
    assert (failed.state, failed.reason) == ("failed", REASON)
    assert recorder.submitted == [(_id(1), 2)]


async def test_a_queued_run_past_the_queue_limit_is_failed(async_database: Path) -> None:
    for n in range(3):
        await sync_to_async(_row)(n, "queued", personas=1)
        await Run.objects.filter(id=_id(n)).aupdate(created_at=NOW - timedelta(hours=3 - n))
    recorder = Recorder(Limits(12, 12, 2, 50.0, 14))
    await recover(recorder.queue, FakeRunner(), NO_WORKSPACES)
    assert recorder.submitted == [(_id(0), 1), (_id(1), 1)]
    last = await Run.objects.aget(id=_id(2))
    assert last.state == "failed"
    assert "2" in last.reason


async def test_a_failure_to_stop_one_run_does_not_stop_recovery_of_the_others(
    async_database: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await sync_to_async(_row)(0, "running")
    await sync_to_async(_row)(1, "checking")
    await sync_to_async(_row)(2, "queued", personas=1)
    runner = FakeRunner(fail_for={_id(0)})
    recorder = Recorder()
    with caplog.at_level(logging.WARNING):
        await recover(recorder.queue, runner, NO_WORKSPACES)
    assert sorted(runner.stopped) == [_id(0), _id(1)]
    assert recorder.submitted == [(_id(2), 1)]
    assert "ConnectionError" in caplog.text
    assert "/secret/place" not in caplog.text
    assert await Run.objects.filter(state="failed").acount() == 2


def _persona(n: int, persona: str, status: str) -> None:
    RunPersona.objects.create(run_id=_id(n), persona=persona, device="Pixel 7", status=status)


async def _statuses(n: int) -> dict[str, tuple[str, str]]:
    rows = RunPersona.objects.filter(run_id=_id(n))
    return {row.persona: (row.status, row.reason) async for row in rows}


def _workspace(root: Path, name: str) -> Path:
    folder = root / name
    (folder / "app").mkdir(parents=True)
    (folder / "app" / ".env").write_text("KEY=kept-by-mistake")
    return folder


async def test_the_personas_of_a_run_left_in_progress_end_failed(async_database: Path) -> None:
    await sync_to_async(_row)(0, "running", personas=3)
    for persona, status in (("p0", "finished"), ("p1", "running"), ("p2", "waiting")):
        await sync_to_async(_persona)(0, persona, status)
    await recover(Recorder().queue, FakeRunner(), NO_WORKSPACES)
    assert await _statuses(0) == {
        "p0": ("finished", ""),
        "p1": ("failed", FAILED_FIRST),
        "p2": ("failed", FAILED_FIRST),
    }


async def test_the_personas_of_a_queued_run_that_is_refused_end_failed(
    async_database: Path,
) -> None:
    await sync_to_async(_row)(0, "queued", personas=6)  # Over the lowered limit of 5.
    for n in range(6):
        await sync_to_async(_persona)(0, f"p{n}", "waiting")
    await recover(Recorder(Limits(5, 12, 20, 50.0, 14)).queue, FakeRunner(), NO_WORKSPACES)
    assert set((await _statuses(0)).values()) == {("failed", FAILED_FIRST)}


async def test_recovery_deletes_every_workspace_but_those_of_the_runs_it_queues(
    async_database: Path, tmp_path: Path
) -> None:
    root = tmp_path / "workspaces"
    await sync_to_async(_row)(0, "running")
    await sync_to_async(_row)(1, "queued", personas=1)
    await sync_to_async(_row)(2, "queued", personas=6)  # Over the lowered limit of 5.
    await sync_to_async(_row)(3, "finished")
    for n in range(4):
        _workspace(root, _id(n))
    _workspace(root, _id(4))  # copied by a command that was killed before it sent `start`
    other = _workspace(root, "not-a-run")
    await recover(Recorder(Limits(5, 12, 20, 50.0, 14)).queue, FakeRunner(), root)
    assert sorted(path.name for path in root.iterdir()) == sorted([_id(1), "not-a-run"])
    assert (root / _id(1) / "app" / ".env").is_file()
    assert (other / "app" / ".env").is_file()


async def test_recovery_leaves_a_workspace_a_command_line_holds(
    async_database: Path, tmp_path: Path
) -> None:
    # A command line holds its workspace from before its copy starts until the orchestrator
    # answers, and its run is not queued until then.
    root = tmp_path / "workspaces"
    held = hold_workspace(root / _id(4))
    (root / _id(4) / "copied").write_text("the first file of a copy")
    try:
        await recover(Recorder().queue, FakeRunner(), root)
        assert (root / _id(4) / "copied").is_file()
    finally:
        os.close(held)
    await recover(Recorder().queue, FakeRunner(), root)
    assert not (root / _id(4)).exists()


async def test_recovery_follows_no_link_named_as_a_run(
    async_database: Path, tmp_path: Path
) -> None:
    root = tmp_path / "workspaces"
    root.mkdir()
    outside = _workspace(tmp_path, "outside")
    (root / _id(0)).symlink_to(outside, target_is_directory=True)
    await recover(Recorder().queue, FakeRunner(), root)
    assert (outside / "app" / ".env").is_file()


async def test_recovery_with_no_workspaces_folder_still_queues_the_runs(
    async_database: Path, tmp_path: Path
) -> None:
    await sync_to_async(_row)(0, "queued", personas=1)
    recorder = Recorder()
    await recover(recorder.queue, FakeRunner(), tmp_path / "missing")
    assert recorder.submitted == [(_id(0), 1)]


# ----------------------------------------------------------------- the sweep


def _results(base: Path, n: int) -> Path:
    folder = base / _id(n)
    folder.mkdir(parents=True)
    (folder / "report.json").write_text("{}")
    return folder


async def test_the_sweep_deletes_old_runs_and_their_folders_and_keeps_new_ones(
    async_database: Path, tmp_path: Path
) -> None:
    results = tmp_path / "results"
    await sync_to_async(_row)(0, "finished", finished_at=NOW - timedelta(days=15))
    await sync_to_async(_row)(1, "finished", finished_at=NOW - timedelta(days=13))
    old, new = _results(results, 0), _results(results, 1)
    assert await sweep(14, results, NOW) == 1
    assert not await Run.objects.filter(id=_id(0)).aexists()
    assert await Run.objects.filter(id=_id(1)).aexists()
    assert not old.exists()
    assert new.exists()


async def test_the_sweep_takes_failed_and_cancelled_runs_but_never_one_in_progress_or_undated(
    async_database: Path, tmp_path: Path
) -> None:
    long_ago = NOW - timedelta(days=90)
    await sync_to_async(_row)(0, "failed", finished_at=long_ago)
    await sync_to_async(_row)(1, "cancelled", finished_at=long_ago)
    await sync_to_async(_row)(2, "running", finished_at=long_ago)
    await sync_to_async(_row)(3, "queued", finished_at=long_ago)
    await sync_to_async(_row)(4, "finished")  # No finished_at.
    assert await sweep(14, tmp_path / "results", NOW) == 2
    assert sorted([r.id async for r in Run.objects.all()]) == [_id(2), _id(3), _id(4)]


async def test_the_sweep_cuts_off_at_exactly_the_retention_period(
    async_database: Path, tmp_path: Path
) -> None:
    await sync_to_async(_row)(0, "finished", finished_at=NOW - timedelta(days=14, seconds=1))
    await sync_to_async(_row)(1, "finished", finished_at=NOW - timedelta(days=14))
    assert await sweep(14, tmp_path, NOW) == 1
    assert [r.id async for r in Run.objects.all()] == [_id(1)]


async def test_a_cutoff_before_the_calendar_begins_keeps_every_run(
    async_database: Path, tmp_path: Path
) -> None:
    await sync_to_async(_row)(0, "finished", finished_at=NOW - timedelta(days=9000))
    assert await sweep(999999999, tmp_path / "results", NOW) == 0
    assert [r.id async for r in Run.objects.all()] == [_id(0)]


def _children(run: Run) -> None:
    persona = RunPersona.objects.create(run=run, persona="low-vision", device="phone")
    Step.objects.create(
        persona=persona,
        number=1,
        tool="click",
        input={},
        path_before="/",
        path_after="/",
        screenshot_before="a.png",
    )
    group = FindingGroup.objects.create(run=run, title="t", kind="bug", severity="high")
    Finding.objects.create(
        run=run,
        source="s",
        device="phone",
        title="t",
        severity="high",
        page="/",
        group=group,
        order=1,
    )
    Charge.objects.create(
        run=run,
        spender="s",
        model="m",
        usd=1,
        input_tokens=1,
        output_tokens=1,
        cache_read_tokens=0,
        cache_write_tokens=0,
        at=NOW,
    )


CHILD_MODELS = (RunPersona, Step, FindingGroup, Finding, Charge)


async def test_the_sweep_takes_everything_below_a_run_and_a_missing_folder_is_fine(
    async_database: Path, tmp_path: Path
) -> None:
    old = await sync_to_async(_row)(0, "finished", finished_at=NOW - timedelta(days=20))
    new = await sync_to_async(_row)(1, "finished", finished_at=NOW - timedelta(days=2))
    await sync_to_async(_children)(old)
    await sync_to_async(_children)(new)
    assert await sweep(14, tmp_path / "never-made", NOW) == 1
    for model in CHILD_MODELS:
        assert await model.objects.acount() == 1, model
    assert await RunPersona.objects.filter(run_id=_id(1)).aexists()
    assert await Charge.objects.filter(run_id=_id(1)).aexists()


async def test_the_sweep_never_follows_a_link_out_of_the_results_folder(
    async_database: Path, tmp_path: Path
) -> None:
    results = tmp_path / "results"
    results.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (results / _id(0)).symlink_to(outside)
    await sync_to_async(_row)(0, "finished", finished_at=NOW - timedelta(days=20))
    assert await sweep(14, results, NOW) == 1
    assert (outside / "keep.txt").read_text() == "keep"
    assert (results / _id(0)).is_symlink()


async def test_the_sweep_leaves_a_folder_whose_name_is_not_a_run_id(
    async_database: Path, tmp_path: Path
) -> None:
    results = tmp_path / "results"
    results.mkdir()
    (results / "notes").mkdir()
    await sync_to_async(_row)(0, "finished", finished_at=NOW - timedelta(days=20))
    await Run.objects.filter(id=_id(0)).aupdate(id="..")
    assert await sweep(14, results, NOW) == 1
    assert (results / "notes").is_dir()
    assert results.is_dir()


async def test_a_results_folder_that_cannot_be_deleted_keeps_its_run_for_the_next_sweep(
    async_database: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import shutil

    results = tmp_path / "results"
    _results(results, 0)
    await sync_to_async(_row)(0, "finished", finished_at=NOW - timedelta(days=20))
    await sync_to_async(_row)(1, "finished", finished_at=NOW - timedelta(days=20))

    def refuse(path: object, *args: object, **kwargs: object) -> None:
        raise PermissionError("/secret/place")

    monkeypatch.setattr(shutil, "rmtree", refuse)
    with caplog.at_level(logging.WARNING):
        assert await sweep(14, results, NOW) == 1
    assert await Run.objects.filter(id=_id(0)).aexists()
    assert not await Run.objects.filter(id=_id(1)).aexists()
    assert "PermissionError" in caplog.text
    assert "/secret/place" not in caplog.text


def _charge(run: Run, usd: str, at: datetime) -> None:
    Charge.objects.create(
        run=run,
        spender="s",
        model="m",
        usd=Decimal(usd),
        input_tokens=1,
        output_tokens=1,
        cache_read_tokens=0,
        cache_write_tokens=0,
        at=at,
    )


def _totals() -> dict[tuple[int, date], Decimal]:
    return {(t.person, t.month): t.usd for t in MonthSpend.objects.all()}


async def test_the_sweep_adds_a_deleted_runs_charges_to_its_persons_total_for_each_month(
    async_database: Path, tmp_path: Path
) -> None:
    october, november = date(2026, 10, 1), date(2026, 11, 1)
    await MonthSpend.objects.acreate(person=7, month=november, usd=Decimal("4"))
    old = await sync_to_async(_row)(
        0, "finished", finished_at=NOW - timedelta(days=15), started_by=7
    )
    await sync_to_async(_charge)(old, "1.25", datetime(2026, 10, 31, 23, 59, 59, tzinfo=UTC))
    await sync_to_async(_charge)(old, "0.5", datetime(2026, 11, 1, 0, 0, tzinfo=UTC))
    await sync_to_async(_charge)(old, "2", datetime(2026, 11, 14, 8, 0, tzinfo=UTC))
    kept = await sync_to_async(_row)(
        1, "finished", finished_at=NOW - timedelta(days=13), started_by=8
    )
    await sync_to_async(_charge)(kept, "9", datetime(2026, 11, 16, 8, 0, tzinfo=UTC))
    nobody = await sync_to_async(_row)(2, "finished", finished_at=NOW - timedelta(days=15))
    await sync_to_async(_charge)(nobody, "11", datetime(2026, 11, 14, 8, 0, tzinfo=UTC))
    assert await sweep(14, tmp_path / "results", NOW) == 2
    # Each charge in its own month, added to what the month already held. The kept run's
    # charges stay on it, and a run from the command line has nobody to keep them for.
    assert await sync_to_async(_totals)() == {
        (7, october): Decimal("1.25"),
        (7, november): Decimal("6.5"),
    }
    assert await Charge.objects.acount() == 1


async def test_two_runs_one_person_started_add_to_the_same_months_total_in_one_sweep(
    async_database: Path, tmp_path: Path
) -> None:
    for n, usd in ((0, "0.75"), (1, "1.5")):
        run = await sync_to_async(_row)(
            n, "finished", finished_at=NOW - timedelta(days=20), started_by=7
        )
        await sync_to_async(_charge)(run, usd, datetime(2026, 11, 3 + n, 8, 0, tzinfo=UTC))
    assert await sweep(14, tmp_path / "results", NOW) == 2
    assert await sync_to_async(_totals)() == {(7, date(2026, 11, 1)): Decimal("2.25")}


async def test_a_run_the_sweep_cannot_delete_adds_nothing_to_the_totals(
    async_database: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from django.db.models.query import QuerySet

    old = await sync_to_async(_row)(
        0, "finished", finished_at=NOW - timedelta(days=20), started_by=7
    )
    await sync_to_async(_charge)(old, "1.25", datetime(2026, 11, 2, 8, 0, tzinfo=UTC))

    def refuse(self: QuerySet[Run], *args: object, **kwargs: object) -> None:
        raise OSError("the disk is full")

    monkeypatch.setattr(QuerySet, "delete", refuse)
    with pytest.raises(OSError, match="the disk is full"):
        await sweep(14, tmp_path / "results", NOW)
    assert await sync_to_async(_totals)() == {}
    assert await Run.objects.filter(id=_id(0)).aexists()


async def test_a_run_whose_results_cannot_be_deleted_adds_nothing_to_the_totals(
    async_database: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    results = tmp_path / "results"
    _results(results, 0)
    old = await sync_to_async(_row)(
        0, "finished", finished_at=NOW - timedelta(days=20), started_by=7
    )
    await sync_to_async(_charge)(old, "1.25", datetime(2026, 11, 2, 8, 0, tzinfo=UTC))

    def refuse(path: object, *args: object, **kwargs: object) -> None:
        raise PermissionError("no")

    monkeypatch.setattr(shutil, "rmtree", refuse)
    assert await sweep(14, results, NOW) == 0
    assert await sync_to_async(_totals)() == {}


async def test_this_months_spend_is_the_same_after_the_sweep_deletes_its_runs(
    async_database: Path, tmp_path: Path
) -> None:
    from footfall.orchestrator.server import spent_this_month

    now = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    early = await sync_to_async(_row)(
        0, "finished", finished_at=now - timedelta(days=3), started_by=7
    )
    await sync_to_async(_charge)(early, "3.5", datetime(2026, 11, 17, 8, 0, tzinfo=UTC))
    late = await sync_to_async(_row)(
        1, "finished", finished_at=now - timedelta(hours=2), started_by=7
    )
    await sync_to_async(_charge)(late, "0.75", datetime(2026, 11, 20, 6, 0, tzinfo=UTC))
    before = await sync_to_async(spent_this_month)(7, now)
    assert before == Decimal("4.25")
    assert await sweep(1, tmp_path / "results", now) == 1
    assert await sync_to_async(spent_this_month)(7, now) == before


def test_a_persona_limit_the_browsers_cannot_size_is_refused_and_the_most_they_can_is_not() -> None:
    both = {"FOOTFALL_MAX_PERSONAS_AT_ONCE": "40"}  # above the browsers' most, so not the cause
    assert load_limits({**both, "FOOTFALL_MAX_PERSONAS_PER_RUN": "32"}).personas_per_run == 32
    with pytest.raises(ValueError, match=r"FOOTFALL_MAX_PERSONAS_PER_RUN.*32.*'33'"):
        load_limits({**both, "FOOTFALL_MAX_PERSONAS_PER_RUN": "33"})


def _forged_row(run_id: str) -> Run:
    return Run.objects.create(
        id=run_id,
        state="queued",
        mode="full",
        app_name="shop",
        source="/work/shop",
        brief="Buy a mug.",
        model="a-model",
        persona_ids=["p0"],
        cost_ceiling_usd=3,
    )


async def test_a_queued_row_with_a_climbing_id_is_failed_and_touches_no_sibling_folder(
    async_database: Path, tmp_path: Path
) -> None:
    root = tmp_path / "workspaces"
    root.mkdir()
    sibling = _workspace(tmp_path, "results")
    await sync_to_async(_forged_row)("../results")
    recorder = Recorder()
    await recover(recorder.queue, FakeRunner(), root)
    row = await Run.objects.aget(id="../results")
    assert row.state == "failed"
    assert recorder.queue.place("../results") is None
    assert (sibling / "app" / ".env").is_file()


async def test_a_queued_row_with_an_absolute_id_is_failed_the_same_way(
    async_database: Path, tmp_path: Path
) -> None:
    root = tmp_path / "workspaces"
    root.mkdir()
    victim = _workspace(tmp_path, "victim")
    await sync_to_async(_forged_row)(str(victim))
    recorder = Recorder()
    await recover(recorder.queue, FakeRunner(), root)
    row = await Run.objects.aget(id=str(victim))
    assert row.state == "failed"
    assert recorder.queue.place(str(victim)) is None
    assert (victim / "app" / ".env").is_file()


def test_remove_workspace_refuses_a_name_that_is_not_a_run_id(tmp_path: Path) -> None:
    root = tmp_path / "workspaces"
    root.mkdir()
    sibling = _workspace(tmp_path, "results")
    assert remove_workspace(root, "../results") is False
    assert remove_workspace(root, str(sibling)) is False
    assert remove_workspace(root, "not-a-run") is False
    assert (sibling / "app" / ".env").is_file()


def test_remove_workspace_removes_a_real_run_folder_and_no_link(tmp_path: Path) -> None:
    root = tmp_path / "workspaces"
    folder = _workspace(root, _id(0))
    outside = _workspace(tmp_path, "outside")
    (root / _id(1)).symlink_to(outside, target_is_directory=True)
    assert remove_workspace(root, _id(0)) is True
    assert remove_workspace(root, _id(1)) is False
    assert not folder.exists()
    assert (outside / "app" / ".env").is_file()


async def test_recover_holds_runs_awaiting_approval_again_in_the_order_they_were_made(
    async_database: Path,
) -> None:
    kinds = ("queued", "awaiting_approval", "queued")
    for n, state in enumerate(kinds):
        await sync_to_async(_row)(n, state, personas=2)
        await Run.objects.filter(id=_id(n)).aupdate(created_at=NOW - timedelta(hours=3 - n))
    recorder = Recorder()
    await recover(recorder.queue, FakeRunner(), NO_WORKSPACES)
    assert recorder.queue.order == [
        ("submitted", _id(0)),
        ("held", _id(1)),
        ("submitted", _id(2)),
    ]
    assert recorder.queue.place(_id(1)) is None
    assert recorder.queue.take_awaiting(_id(1)) == 2


async def test_a_run_awaiting_approval_still_counts_towards_the_limit_after_a_restart(
    async_database: Path,
) -> None:
    for n, state in enumerate(("awaiting_approval", "queued", "queued")):
        await sync_to_async(_row)(n, state, personas=1)
        await Run.objects.filter(id=_id(n)).aupdate(created_at=NOW - timedelta(hours=3 - n))
    recorder = Recorder(Limits(12, 12, 2, 50.0, 14))
    await recover(recorder.queue, FakeRunner(), NO_WORKSPACES)
    assert recorder.queue.order == [("held", _id(0)), ("submitted", _id(1))]
    last = await Run.objects.aget(id=_id(2))
    assert (last.state, last.reason) == ("failed", "the queue already holds 2 runs")
    assert (await Run.objects.aget(id=_id(0))).state == "awaiting_approval"


async def test_a_run_awaiting_approval_too_big_for_personas_at_once_is_failed_after_a_restart(
    async_database: Path,
) -> None:
    await sync_to_async(_row)(0, "awaiting_approval", personas=4)
    recorder = Recorder(Limits(2, 2, 20, 50.0, 14))
    await recover(recorder.queue, FakeRunner(), NO_WORKSPACES)
    failed = await Run.objects.aget(id=_id(0))
    assert (failed.state, failed.reason) == ("failed", REASON)
