"""A run as a task, for clients that wait on `start_run`'s task in place of polling.

A task's id is its run's id. A caller sees the tasks of the runs its token reaches, and a run
outside that is no task, as an unknown one is not. The store asks the orchestrator, through
`footfall.web.endpoint.ask`, for the run's page and the days Footfall keeps a run. A fault of
the orchestrator reaches the view, which answers 503. A refusal is a task that is not there.
"""

from collections.abc import Callable, Hashable, Mapping
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Final

from footfall.orchestrator.client import OrchestratorError, OrchestratorRefused, RunPage
from footfall.runs.models import RUN_ID_PATTERN
from footfall.tester.report import OBSERVATIONS, clean_text
from footfall.web import orchestrator
from footfall.web.tools import REASON_MOST, Caller, status_of
from stdmcp import Answer, Result, TaskState
from stdmcp.tasks import Status

__all__ = ["POLL_MS", "RunTasks"]

POLL_MS: Final = 15_000
REMEMBERED: Final = 60.0  # seconds a run just started is remembered
_WORKING: Final = ("queued", "preparing", "checking", "running", "merging")
_DAY_MS: Final = 24 * 60 * 60 * 1000


def _later(*times: str | None) -> datetime:
    """The latest of the times that are given, which are ISO text with an offset."""
    return max(datetime.fromisoformat(one) for one in times if one is not None)


def _message(page: RunPage) -> str:
    run = page.run
    if run.state == "queued":
        return f"Waiting in the queue at place {run.place}." if run.place else "Waiting to start."
    if page.testers:
        return f"{page.done} of {len(page.testers)} testers done."
    return f"The run is {run.state}."


def _state(page: RunPage, days: int) -> TaskState:
    run = page.run

    def task(
        status: Status,
        *,
        message: str | None = None,
        result: Result | None = None,
        error: str | None = None,
    ) -> TaskState:
        return TaskState(
            run.id,
            status,
            _later(run.created_at),
            _later(run.created_at, run.started_at, run.finished_at),
            message=message,
            result=result,
            error=error,
            ttl_ms=days * _DAY_MS,
            poll_ms=POLL_MS,
        )

    if run.state in _WORKING:
        return task("working", message=_message(page))
    if run.state == "finished":
        return task("completed", result=Result(status_of(page)))
    if run.state == "failed":
        reason = clean_text(run.reason, REASON_MOST)
        return task("completed", error=f"The run failed: {reason}\n\n{OBSERVATIONS}")
    return task("cancelled")


async def _read(caller: Caller, run_id: str) -> tuple[RunPage, int]:
    client = orchestrator.connect()
    page = await client.run_page(caller.person, run_id, within=caller.within)
    return page, await client.kept_days(caller.person)


async def _stop(caller: Caller, run_id: str) -> None:
    await orchestrator.connect().stop(caller.person, run_id, within=caller.within)


def _ask(function: Callable[..., Any], /, *args: Any) -> Any:
    # Imported here because the endpoint imports this module.
    from footfall.web.endpoint import ask

    return ask(function, *args)


class RunTasks:
    """The task store of `stdmcp`, over the orchestrator's runs.

    `stdmcp` reads a task back at once when `start_run` returns it. A run that was started
    through this store is remembered for `REMEMBERED` seconds, by caller and run id, so that
    a fault of the orchestrator at that moment does not hide a run that exists. `clock` is
    monotonic seconds, and tests give their own."""

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._started: dict[tuple[Hashable, str], tuple[float, int, datetime]] = {}

    def remember(self, caller: Hashable, run_id: str, place: int) -> None:
        """Note that the caller has just started the run, which waits at `place`."""
        now = self._clock()
        self._started = {key: value for key, value in self._started.items() if value[0] > now}
        self._started[(caller, run_id)] = (now + REMEMBERED, place, datetime.now(UTC))

    def _just_started(self, caller: Hashable, task_id: str) -> TaskState | None:
        found = self._started.get((caller, task_id))
        if found is None or found[0] <= self._clock():
            return None
        _, place, at = found
        return TaskState(
            task_id,
            "working",
            at,
            at,
            message=f"Waiting in the queue at place {place}." if place else "Waiting to start.",
            poll_ms=POLL_MS,
        )

    def get(self, caller: Hashable, task_id: str) -> TaskState | None:
        if not isinstance(caller, Caller) or not RUN_ID_PATTERN.fullmatch(task_id):
            return None
        try:
            page, days = _ask(_read, caller, task_id)
        except OrchestratorRefused:
            return None
        except (OrchestratorError, TimeoutError):
            if (held := self._just_started(caller, task_id)) is not None:
                return held
            raise
        return _state(page, days)

    def answer(self, caller: Hashable, task_id: str, answers: Mapping[str, Answer]) -> bool:
        """No task asks a question yet, so there is nothing to answer."""
        return False

    def cancel(self, caller: Hashable, task_id: str) -> bool:
        """Stop the run, when the token may start runs and reaches it."""
        if not isinstance(caller, Caller) or caller.scope != "runs":
            return False
        if not RUN_ID_PATTERN.fullmatch(task_id):
            return False
        try:
            _ask(_stop, caller, task_id)
        except OrchestratorRefused:
            return False
        return True
