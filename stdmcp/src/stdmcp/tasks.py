"""The Tasks extension: a tool call answered with a task that the host keeps.

The host's store reads, answers, and cancels each caller's tasks. A handler starts a task
through the host, then returns ``Started`` with its id. ``stdmcp`` reads the task back from
the store before the client hears of it, so ``tasks/get`` always finds it.
"""

from collections.abc import Hashable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol, get_args

from stdmcp.asking import Answer, Question, Questions
from stdmcp.tools import Result

Status = Literal["working", "input_required", "completed", "failed", "cancelled"]
STATUSES: tuple[str, ...] = get_args(Status)


@dataclass(frozen=True)
class Started:
    """What a handler returns once the host has stored the task it started."""

    task_id: str


def _time(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class TaskState:
    """A task as the host's store reports it.

    A task in ``input_required`` asks 1 to 4 questions. A ``completed`` task holds its
    ``result``, or an ``error`` that the client sees as a tool's error. A ``failed`` task
    holds an ``error`` for a fault of the protocol, and the client sees it as one. The
    Tasks extension keeps ``failed`` for those. ``ttl_ms`` is how long the host keeps the
    task, or None for no limit.
    """

    task_id: str
    status: Status
    created_at: datetime
    updated_at: datetime
    message: str | None = None
    questions: tuple[Question, ...] = ()
    result: Result | None = None
    error: str | None = None
    ttl_ms: int | None = None
    poll_ms: int | None = None

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"a task's status is one of {', '.join(STATUSES)}, not {self.status}")
        for when in (self.created_at, self.updated_at):
            if not isinstance(when, datetime) or when.utcoffset() is None:
                raise ValueError("a task's times need a time zone")
        if self.status == "input_required":
            # Questions checks the count, the keys, and that each is a Question.
            Questions(self.questions)
        elif self.questions:
            raise ValueError(f"a task that is {self.status} asks no questions")
        if self.status == "completed":
            if (self.result is None) == (self.error is None):
                raise ValueError("a completed task holds a result or an error, but not both")
        elif self.status == "failed":
            if self.error is None or self.result is not None:
                raise ValueError("a failed task holds an error and no result")
        elif self.result is not None or self.error is not None:
            raise ValueError(f"a task that is {self.status} holds no result and no error")

    def task(self) -> dict[str, object]:
        """The task's own fields, as a ``task`` result and ``tasks/get`` both carry them."""
        task: dict[str, object] = {"taskId": self.task_id, "status": self.status}
        if self.message is not None:
            task["statusMessage"] = self.message
        task["createdAt"] = _time(self.created_at)
        task["lastUpdatedAt"] = _time(self.updated_at)
        task["ttlMs"] = self.ttl_ms
        if self.poll_ms is not None:
            task["pollIntervalMs"] = self.poll_ms
        return task


class TaskStore(Protocol):
    """The host's tasks. Each method answers only for the caller's own tasks.

    A task that belongs to someone else is not found, as an unknown one is not, so a
    caller cannot learn which ids exist.
    """

    def get(self, caller: Hashable, task_id: str) -> TaskState | None:
        """The task, or None when the caller has no task with this id."""

    def answer(self, caller: Hashable, task_id: str, answers: Mapping[str, Answer]) -> bool:
        """Take answers to the task's questions. False when the caller has no such task."""

    def cancel(self, caller: Hashable, task_id: str) -> bool:
        """Cancel the task. False when the caller has no such task."""
