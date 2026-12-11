"""A run as a task, for clients that wait on `start_run`'s task in place of polling.

A task's id is its run's id. A caller sees the tasks of the runs its token reaches, and a run
outside that is no task, as an unknown one is not. The store asks the orchestrator, through
`footfall.web.endpoint.ask`, for the run's page and the days Footfall keeps a run. A fault of
the orchestrator reaches the view, which answers 503. A refusal is a task that is not there.
"""

from collections.abc import Hashable, Mapping
from datetime import datetime
from typing import Final

from footfall.orchestrator.client import OrchestratorRefused, RunPage
from footfall.runs.models import RUN_ID_PATTERN
from footfall.tester.report import OBSERVATIONS, clean_text
from footfall.web import orchestrator
from footfall.web.endpoint import ask
from footfall.web.tools import REASON_MOST, Caller, status_of
from stdmcp import Answer, Result, TaskState
from stdmcp.tasks import Status

__all__ = ["POLL_MS", "RunTasks"]

POLL_MS: Final = 15_000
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
    page = await client.run_page(caller.person, run_id, caller.within)
    return page, await client.kept_days(caller.person)


async def _stop(caller: Caller, run_id: str) -> None:
    await orchestrator.connect().stop(caller.person, run_id, caller.within)


class RunTasks:
    """The task store of `stdmcp`, over the orchestrator's runs."""

    def get(self, caller: Hashable, task_id: str) -> TaskState | None:
        if not isinstance(caller, Caller) or not RUN_ID_PATTERN.fullmatch(task_id):
            return None
        try:
            page, days = ask(_read, caller, task_id)
        except OrchestratorRefused:
            return None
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
            ask(_stop, caller, task_id)
        except OrchestratorRefused:
            return False
        return True
