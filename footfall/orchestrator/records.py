"""The run's rows: saving what a run produces in the run database, and reading it back.

A run's trace and spend are synchronous, so the rows they produce are handed to a `Saver`,
which saves them in order in the async ORM's own thread. Every text saved was redacted of the
run's password first, by `scrubbed` and `redacted`. `results_of` reads a run back as one
dictionary of plain JSON, labelled as observations; both the orchestrator's socket and
`footfall results` use it.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from asgiref.sync import sync_to_async
from django.db import transaction

from footfall.merge import SPENDER as MERGE_SPENDER
from footfall.runs.models import Charge, FindingGroup, Run, RunPersona
from footfall.runs.models import Finding as FindingRow
from footfall.runs.models import Step as StepRow
from footfall.spend import ModelCharge
from footfall.tester.folder import Folder
from footfall.tester.report import OBSERVATIONS, Finding
from footfall.tester.tools import Redactor
from footfall.tester.trace import Step, Trace

__all__ = [
    "Group",
    "SaveError",
    "Saver",
    "SavingTrace",
    "end_persona_rows",
    "end_personas",
    "redacted",
    "results_of",
    "save_charge",
    "save_findings",
    "save_groups",
    "save_step",
    "scrubbed",
    "when",
]

LOG = logging.getLogger(__name__)


class SaveError(Exception):
    """A row of the run could not be saved in the run database."""


class Saver:
    """Saves the rows that synchronous code hands over: each step as a persona's trace writes
    it, and each charge as the run's spend records it. One task saves them, in order, through
    the async ORM's own thread, so the event loop never waits on the database.

    A row that cannot be saved is never dropped in silence. Once one has failed, `put` raises
    SaveError, which fails the persona whose step or charge it is handed, and `drain` raises
    it too, which fails the run.
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[Callable[[], object]] = asyncio.Queue()
        self._failed: Exception | None = None
        self._task = asyncio.create_task(self._save())

    def put(self, save: Callable[[], object]) -> None:
        self.check()
        self._queue.put_nowait(save)

    async def drain(self) -> None:
        """Wait until every row handed over is saved. Raises SaveError if one was not."""
        await self._queue.join()
        self.check()

    async def close(self) -> None:
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task

    def check(self) -> None:
        if self._failed is not None:
            why = type(self._failed).__name__
            raise SaveError(f"a row of the run could not be saved ({why})")

    async def _save(self) -> None:
        while True:
            save = await self._queue.get()
            try:
                if self._failed is None:
                    await sync_to_async(save)()
            except Exception as error:  # noqa: BLE001  # raised again by put and drain
                # The class alone: a database's message can quote the row.
                LOG.error("a row of the run could not be saved (%s)", type(error).__name__)
                self._failed = error
            finally:
                self._queue.task_done()


class SavingTrace(Trace):
    """A persona's trace that hands each step, as it writes it, to be saved as a row."""

    def __init__(self, path: Path, folder: Folder, saved: Callable[[Step], None]) -> None:
        super().__init__(path, folder)
        self._saved = saved

    def append(self, step: Step) -> None:
        super().append(step)
        self._saved(step)


def save_step(persona: int, fields: dict[str, Any]) -> None:
    StepRow.objects.create(persona_id=persona, **fields)


def save_charge(charge: ModelCharge) -> None:
    usage = charge.usage
    Charge.objects.create(
        run_id=charge.run_id,
        spender=charge.spender,
        model=charge.model,
        usd=Decimal(f"{charge.usd:.6f}"),
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_input_tokens,
        cache_write_tokens=usage.cache_creation_input_tokens,
        at=charge.at,
    )


def save_findings(run_id: str, findings: Sequence[Finding], first: int) -> list[int]:
    """Save the findings, numbered in order from `first`, and return their rows' ids."""
    with transaction.atomic():
        return [
            FindingRow.objects.create(
                run_id=run_id,
                source=finding.source,
                device=finding.device,
                title=finding.title,
                severity=finding.severity,
                page=finding.page,
                steps=list(finding.steps),
                expected=finding.expected,
                actual=finding.actual,
                screenshots=list(finding.screenshots),
                order=first + index,
            ).pk
            for index, finding in enumerate(findings)
        ]


@dataclass(frozen=True)
class Group:
    title: str
    kind: str
    severity: str
    findings: list[int]  # the ids of the findings' rows


def save_groups(run_id: str, groups: Sequence[Group]) -> None:
    with transaction.atomic():
        for group in groups:
            row = FindingGroup.objects.create(
                run_id=run_id, title=group.title, kind=group.kind, severity=group.severity
            )
            FindingRow.objects.filter(run_id=run_id, pk__in=group.findings).update(group=row)


def scrubbed(value: Any, redactor: Redactor) -> Any:
    """`value` with every secret replaced, through lists and objects, keys included."""
    if isinstance(value, str):
        return redactor(value)
    if isinstance(value, list):
        return [scrubbed(item, redactor) for item in value]
    if isinstance(value, dict):
        return {scrubbed(k, redactor): scrubbed(v, redactor) for k, v in value.items()}
    return value


def redacted(finding: Finding, redactor: Redactor) -> Finding:
    return replace(
        finding,
        title=redactor(finding.title),
        page=redactor(finding.page),
        steps=tuple(redactor(step) for step in finding.steps),
        expected=redactor(finding.expected),
        actual=redactor(finding.actual),
        source=redactor(finding.source),
        device=redactor(finding.device),
    )


def end_persona_rows(run_id: str, why: str) -> None:
    """Fail each persona of the run that had not ended when the run did."""
    RunPersona.objects.filter(
        run_id=run_id, status__in=[RunPersona.Status.WAITING, RunPersona.Status.RUNNING]
    ).update(status=RunPersona.Status.FAILED, reason=why)


async def end_personas(row: Run, why: str) -> None:
    """`end_persona_rows`, for the row of a run in async code."""
    await sync_to_async(end_persona_rows)(row.pk, why)


def when(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


def results_of(run_id: str) -> dict[str, Any]:
    """The run, its personas, its groups and its findings, as one dictionary of plain JSON
    values, which begins with the note that the testers' text in it is observations.

    Every text in it was cleaned, cut to its caps and redacted before it was saved. A
    finding names each of its screenshots by its path in the run's folder of results. This
    reads the database, so async code calls it through `sync_to_async`. Raises
    Run.DoesNotExist when there is no such run.
    """
    with transaction.atomic():  # one snapshot, whatever the run saves meanwhile
        run = Run.objects.get(id=run_id)
        charges = list(Charge.objects.filter(run=run))
        spent = sum((charge.usd for charge in charges), Decimal(0))
        merging = sum((c.usd for c in charges if c.spender == MERGE_SPENDER), Decimal(0))
        findings = list(FindingRow.objects.filter(run=run).order_by("order", "pk"))
        members: dict[int, list[int]] = {}
        for finding in findings:
            if finding.group_id is not None:
                members.setdefault(finding.group_id, []).append(finding.pk)
        return {
            "note": OBSERVATIONS,
            "run": {
                "id": run.id,
                "state": run.state,
                "mode": run.mode,
                "app": run.app_name,
                "source": run.source,
                "brief": run.brief,
                "focus": run.focus,
                "model": run.model,
                "personas": list(run.persona_ids),
                "cost_ceiling_usd": float(run.cost_ceiling_usd),
                "cost_usd": float(spent),
                "merge_cost_usd": float(merging),
                "reason": run.reason,
                "summary": run.summary,
                "merge_status": run.merge_status,
                "created_at": when(run.created_at),
                "started_at": when(run.started_at),
                "finished_at": when(run.finished_at),
            },
            "personas": [
                {
                    "persona": persona.persona,
                    "device": persona.device,
                    "status": persona.status,
                    "reason": persona.reason,
                    "score": persona.score,
                    "goal_reached": persona.goal_reached,
                    "summary": persona.summary,
                    "actions": persona.actions,
                    "cost_usd": float(persona.cost_usd),
                    "seconds": persona.seconds,
                }
                for persona in RunPersona.objects.filter(run=run).order_by("pk")
            ],
            "groups": [
                {
                    "id": group.pk,
                    "title": group.title,
                    "kind": group.kind,
                    "severity": group.severity,
                    "findings": members.get(group.pk, []),
                }
                for group in FindingGroup.objects.filter(run=run).order_by("pk")
            ],
            "findings": [
                {
                    "id": finding.pk,
                    "source": finding.source,
                    "device": finding.device,
                    "title": finding.title,
                    "severity": finding.severity,
                    "page": finding.page,
                    "steps": list(finding.steps),
                    "expected": finding.expected,
                    "actual": finding.actual,
                    "screenshots": list(finding.screenshots),
                    "group": finding.group_id,
                    "order": finding.order,
                }
                for finding in findings
            ],
        }
