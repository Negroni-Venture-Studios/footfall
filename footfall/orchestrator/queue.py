"""The queue of runs, what it does after a restart, and the sweep of old runs.

A run waits in the queue until the head of it fits: the personas running at once, summed over
the runs now going, may not pass the limit. Only the head is ever started, so a large run is
never starved by small ones that would fit beside what is running. A full run takes a slot for
each persona and a quick run takes one.

A run awaiting approval is held aside. It never starts, but it counts with the waiting runs
towards the queue's limit. Approving, dropping, stopping, and the lapse each take it with one
synchronous call, so that of several at once exactly one has it.

The queue holds no state the database does not. A restart loses it, and `recover` rebuilds it
from the rows, failing the runs that were under way, which nothing is left to carry on. It
deletes every workspace but those of the runs it queues again and those a command line holds
while it copies a folder.
"""

import asyncio
import contextlib
import fcntl
import logging
import os
import shutil
import stat
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Final

from asgiref.sync import sync_to_async
from django.db import transaction
from django.db.models import F
from django.utils import timezone

# Importing footfall.db configures Django, which the models need before they are imported.
from footfall import db  # noqa: F401
from footfall.orchestrator.records import end_persona_rows
from footfall.orchestrator.run import FAILED_FIRST, Runner
from footfall.orchestrator.settings import Limits
from footfall.runs.models import RUN_ID_PATTERN, Charge, MonthSpend, Run

__all__ = ["RESTARTED", "Queue", "QueueFull", "recover", "remove_workspace", "sweep"]

LOG = logging.getLogger(__name__)

BAD_ID: Final = "the run's id is not one Footfall makes"

_IN_PROGRESS: Final = (
    Run.State.PREPARING,
    Run.State.CHECKING,
    Run.State.RUNNING,
    Run.State.MERGING,
)
RESTARTED: Final = "the orchestrator restarted"


class QueueFull(Exception):
    """The queue holds as many runs as it may."""


class Queue:
    """Runs in the order they were submitted, started by `serve` as their slots come free."""

    def __init__(
        self,
        limits: Limits,
        start: Callable[[str], Awaitable[None]],
        refuse: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> None:
        self._limits = limits
        self._start = start
        self._refuse = refuse or _mark_failed
        self._waiting: deque[tuple[str, int]] = deque()
        self._awaiting: dict[str, int] = {}  # held for approval, with their slots
        self._used = 0  # slots the running runs hold
        self._changed = asyncio.Event()
        self._holds = 0

    @property
    def limits(self) -> Limits:
        """The limits, read at each submit and each start. Setting them wakes the scheduler,
        so that waiting runs are reconsidered at once."""
        return self._limits

    @limits.setter
    def limits(self, limits: Limits) -> None:
        self._limits = limits
        self._changed.set()

    def _admit(self, slots: int) -> None:
        """Refuse a run that cannot be queued: `ValueError` when `slots` is below 1, above the
        personas a run may have, or above the personas that may run at once, which would never
        start; `QueueFull` when the waiting runs and those awaiting approval fill the queue."""
        if slots < 1:
            raise ValueError(f"a run needs at least 1 slot, not {slots}")
        if slots > self.limits.personas_per_run:
            raise ValueError(
                f"a run may have at most {self.limits.personas_per_run} personas, not {slots}"
            )
        if slots > self.limits.personas_at_once:
            raise ValueError(
                f"at most {self.limits.personas_at_once} personas may run at once, "
                f"so a run of {slots} could never start"
            )
        if len(self._waiting) + len(self._awaiting) >= self.limits.queued_runs:
            raise QueueFull(f"the queue already holds {self.limits.queued_runs} runs")

    def submit(self, run_id: str, slots: int) -> int:
        """Add a run that needs `slots` and return its place, from 1. Raises `QueueFull` when
        the queue is full, and `ValueError` when `slots` is below 1, above the personas a run
        may have, or above the personas that may run at once, which would never start."""
        self._admit(slots)
        self._waiting.append((run_id, slots))
        self._changed.set()
        return len(self._waiting)

    def await_approval(self, run_id: str, slots: int) -> None:
        """Hold a run aside until `take_awaiting` takes it. It is refused as `submit` refuses
        it, and counts towards the queue's limit, but never starts."""
        self._admit(slots)
        self._awaiting[run_id] = slots

    def take_awaiting(self, run_id: str) -> int | None:
        """Take a run held for approval and return its slots, once. Of several calls at the
        same moment, one has the run and the rest get None."""
        return self._awaiting.pop(run_id, None)

    def hold_again(self, run_id: str, slots: int) -> None:
        """Hold a run taken by `take_awaiting` aside again, without checks, because its row
        could not be updated and it must stay answerable."""
        self._awaiting[run_id] = slots

    def requeue(self, run_id: str, slots: int) -> int:
        """Put a run taken from approval at the back of the queue, without checking the limit
        again, because it was counted while it waited, and return its place."""
        self._waiting.append((run_id, slots))
        self._changed.set()
        return len(self._waiting)

    @contextlib.asynccontextmanager
    async def held(self) -> AsyncIterator[None]:
        """Start no run while the hold lasts, however many slots are free. Runs submitted
        meanwhile wait, and start when the last hold ends, however it ends. Entering the hold
        awaits nothing, so a caller that checks the runs under way just before entering
        it cannot be overtaken by a start."""
        self._holds += 1
        try:
            yield
        finally:
            self._holds -= 1
            self._changed.set()

    def active(self) -> bool:
        """Whether a run the queue has started has not yet ended."""
        return self._used > 0

    def place(self, run_id: str) -> int | None:
        """The run's place in the queue, from 1, or None when it is not waiting."""
        for place, (waiting, _) in enumerate(self._waiting, start=1):
            if waiting == run_id:
                return place
        return None

    def cancel(self, run_id: str) -> bool:
        """Take a run out of the queue, or from awaiting approval; true if it was still there.
        A run that has started, or that is unknown, is left alone and gives false."""
        if self._awaiting.pop(run_id, None) is not None:
            return True
        for entry in self._waiting:
            if entry[0] == run_id:
                self._waiting.remove(entry)
                self._changed.set()
                return True
        return False

    async def serve(self) -> None:
        """Start the head run whenever its slots are free, until cancelled. The slots come
        back when the run's `start` returns, however it ends. If `serve` is cancelled, the runs
        it started are cancelled with it."""
        running: set[asyncio.Task[None]] = set()
        try:
            while True:
                self._changed.clear()
                while not self._holds and self._waiting:
                    run_id, slots = self._waiting[0]
                    most = self.limits.personas_at_once
                    if slots > most:
                        # Lowered since it was queued: it could never start, and would hold
                        # up every run behind it. A run already running is never touched.
                        self._waiting.popleft()
                        await self._give_up(run_id, too_many(most, slots))
                        continue
                    if slots > most - self._used:
                        break
                    self._waiting.popleft()
                    self._used += slots
                    task = asyncio.create_task(self._run(run_id, slots))
                    running.add(task)
                    task.add_done_callback(running.discard)
                await self._changed.wait()
        finally:
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)

    async def _give_up(self, run_id: str, why: str) -> None:
        """Fail a run that can never start. The caller has already taken it off the queue. If
        failing it raises, the error is only logged. Putting the run back at the head would hold
        up every run behind it for as long as the error lasted. It stays queued in the database
        until the next start, when `recover` deals with it as with any other queued run."""
        try:
            await self._refuse(run_id, why)
        except Exception as error:  # noqa: BLE001  # any kind, logged by class only
            LOG.error("could not fail a run that can never start (%s)", type(error).__name__)

    async def _run(self, run_id: str, slots: int) -> None:
        try:
            await self._start(run_id)
        except Exception as error:  # noqa: BLE001  # any kind, logged by class only
            # `start` records its own failures. If one escapes, the queue carries on, and
            # its message, which may quote anything, stays out of the log.
            LOG.error("a run's start raised %s", type(error).__name__)
        finally:
            self._used -= slots
            self._changed.set()


def _slots(run: Run) -> int:
    return max(1, len(run.persona_ids)) if run.mode == Run.Mode.FULL else 1


def _fail_in_progress() -> list[str]:
    with transaction.atomic():
        found = list(
            Run.objects.filter(state__in=_IN_PROGRESS)
            .order_by("created_at")
            .values_list("id", flat=True)
        )
        Run.objects.filter(id__in=found).update(
            state=Run.State.FAILED, reason=RESTARTED, finished_at=timezone.now()
        )
        for run_id in found:
            end_persona_rows(run_id, FAILED_FIRST)
    return found


def _queued() -> list[tuple[str, int, bool]]:
    """The queued runs and those awaiting approval, in the order they were made, each with its
    slots and whether it awaits approval. A row whose id is not one `new_run_id` makes is
    failed here and never returned: the id names a folder."""
    rows = Run.objects.filter(state__in=(Run.State.QUEUED, Run.State.AWAITING_APPROVAL)).order_by(
        "created_at", "id"
    )
    queued: list[tuple[str, int, bool]] = []
    for run in rows:
        if RUN_ID_PATTERN.fullmatch(run.id):
            queued.append((run.id, _slots(run), run.state == Run.State.AWAITING_APPROVAL))
        else:
            LOG.error("a queued row has an id that is not a run id; it was failed")
            fail_queued(run.id, BAD_ID)
    return queued


def too_many(most: int, slots: int) -> str:
    """Why a queued run fails when personas running at once falls below its personas."""
    return f"Personas running at once is now {most}, fewer than this run's {slots} personas."


async def _mark_failed(run_id: str, why: str) -> None:
    await sync_to_async(fail_queued)(run_id, why)


def fail_queued(run_id: str, why: str) -> None:
    with transaction.atomic():
        Run.objects.filter(
            id=run_id, state__in=(Run.State.QUEUED, Run.State.AWAITING_APPROVAL)
        ).update(state=Run.State.FAILED, reason=why, finished_at=timezone.now())
        end_persona_rows(run_id, FAILED_FIRST)


def remove_workspace(workspaces: Path, run_id: str) -> bool:
    """Delete a run's workspace, `workspaces / run_id`, and return whether it was deleted. The
    name must be one `new_run_id` makes, and the workspace a real folder directly under
    `workspaces`. Any other name is refused, and a link in its place is never followed."""
    if not RUN_ID_PATTERN.fullmatch(run_id):
        LOG.error("refused to delete a workspace whose name is not a run id")
        return False
    workspace = workspaces / run_id
    try:
        info = workspace.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        return False
    shutil.rmtree(workspace, ignore_errors=True)
    return True


def _remove_workspaces(workspaces: Path, kept: set[str]) -> None:
    """Delete each workspace in `workspaces` that is named as a run is and not in `kept`."""
    try:
        found = list(workspaces.iterdir())
    except FileNotFoundError:
        return
    except OSError as error:
        LOG.warning("could not read the workspaces folder: %s", type(error).__name__)
        return
    for workspace in found:
        if RUN_ID_PATTERN.fullmatch(workspace.name) and workspace.name not in kept:
            _remove_unless_held(workspaces, workspace.name)


def _remove_unless_held(workspaces: Path, run_id: str) -> None:
    """Delete a workspace the start-up sweep found, unless a command line holds it. A command
    line holds its workspace from before its copy starts until the orchestrator answers, and
    the run is not queued until then. The sweep holds the lock while it deletes the folder, so
    that no copy starts in it meanwhile."""
    try:
        folder = os.open(workspaces / run_id, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return  # gone, or a link or a file, which remove_workspace never deletes
    try:
        try:
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOG.info("left the workspace of a copy that is under way")
            return
        remove_workspace(workspaces, run_id)
    finally:
        os.close(folder)


async def recover(queue: Queue, runner: Runner, workspaces: Path) -> None:
    """Called once at start. Fail every run left in progress, with each of its personas that
    had not ended, ask the runner to stop each, and submit the queued runs again, and hold those
    awaiting approval again, in the order they were made. A queued run the limits no longer take
    is failed, with the refusal as its reason. A run the runner cannot stop is logged by the
    error's class, and the others are still dealt with. Then delete every workspace in
    `workspaces` but those of the runs submitted or held again and those a command line holds
    while it copies. That takes the copies of the runs failed here, and a copy whose command
    was killed before it started its run.

    A run failed here keeps no record of its hosts. The code under test chose every name, so a
    name may hold the run's throwaway password. The password lived only in the orchestrator
    that stopped, so nothing here can remove it from the names."""
    for run_id in await sync_to_async(_fail_in_progress)():
        try:
            await runner.stop(run_id)
        except Exception as error:  # noqa: BLE001  # any kind, logged by class only
            LOG.warning(
                "could not stop a run left over from before the restart: %s", type(error).__name__
            )
    kept: set[str] = set()
    for run_id, slots, awaiting in await sync_to_async(_queued)():
        if slots > queue.limits.personas_at_once:
            await sync_to_async(fail_queued)(run_id, too_many(queue.limits.personas_at_once, slots))
            continue
        try:
            if awaiting:
                queue.await_approval(run_id, slots)
            else:
                queue.submit(run_id, slots)
        except (QueueFull, ValueError) as refusal:
            await sync_to_async(fail_queued)(run_id, str(refusal))
        else:
            kept.add(run_id)
    await asyncio.to_thread(_remove_workspaces, workspaces, kept)


def _sweep(retention_days: int, results: Path, now: datetime) -> int:
    try:
        cutoff = now - timedelta(days=retention_days)
    except OverflowError:
        return 0  # Further back than any date: nothing is old enough to delete.
    old = Run.objects.filter(state__in=Run.OVER, finished_at__lt=cutoff)
    deleted = 0
    for run_id, person in list(old.values_list("id", "started_by")):
        folder = results / run_id
        # Only a real folder directly under `results`, named as a run is: never a link, which
        # could lead anywhere, and never a name that could climb out.
        if RUN_ID_PATTERN.fullmatch(run_id) and folder.is_dir() and not folder.is_symlink():
            try:
                shutil.rmtree(folder)
            except OSError as error:
                LOG.warning("could not delete a run's results: %s", type(error).__name__)
                continue  # Its row stays, so that the next sweep tries again.
        with transaction.atomic():
            if person is not None:
                _keep_spend(run_id, person)
            Run.objects.filter(id=run_id).delete()
        deleted += 1
    return deleted


def _keep_spend(run_id: str, person: int) -> None:
    """Add the run's charges to the person's total for each charge's month, before the delete
    takes the charges. A run from the command line has no person and keeps nothing."""
    months: dict[date, Decimal] = {}
    for at, usd in Charge.objects.filter(run_id=run_id).values_list("at", "usd"):
        month = at.astimezone(UTC).date().replace(day=1)
        months[month] = months.get(month, Decimal(0)) + usd
    # Only the sweep writes these rows, so nothing comes between making a row and adding to it.
    # SQLite adds in floating point. Django rounds the total to six places when it reads it.
    for month, usd in months.items():
        MonthSpend.objects.get_or_create(person=person, month=month)
        MonthSpend.objects.filter(person=person, month=month).update(usd=F("usd") + usd)


async def sweep(retention_days: int, results: Path, now: datetime) -> int:
    """Delete the finished, failed and cancelled runs that ended more than `retention_days`
    before `now`, each with its results folder, and return how many. A run with no finish time
    is kept. A folder already gone does no harm; one that cannot be deleted keeps its run. The
    charges of each run deleted go into the monthly totals of the person who started it."""
    return await sync_to_async(_sweep)(retention_days, results, now)
