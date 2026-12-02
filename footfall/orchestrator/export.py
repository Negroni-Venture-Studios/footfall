"""What `footfall test` writes to `--out`, in phase 1's layout, and the table it prints.

The run writes its results in its own folder, `results / run_id`. Here that folder is copied
into the operator's results folder: summary.json, each persona's report.json, trace.jsonl and
screenshots, and the scripted checks' screenshots in `checks/<persona>/`. Every result is
written by name in a folder held open, never by path, and no link on the way there that lies
inside the checkout under test is followed.
"""

import contextlib
import os
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, cast

from footfall.checks import CHECKS_COPY
from footfall.runs.models import Finding as FindingRow
from footfall.runs.models import Run, RunPersona
from footfall.tester.folder import FOLDER_MODE, Folder
from footfall.tester.report import (
    OBSERVATIONS,
    Finding,
    GoalReached,
    PersonaReport,
    Severity,
    Status,
)
from footfall.workspace import NOT_A_FOLDER, SEARCH, Identity, OutputError, shown

__all__ = [
    "Results",
    "export_run",
    "format_table",
    "open_results",
    "prepare_results",
    "reports_from",
    "reports_of",
]


def format_table(reports: Sequence[PersonaReport]) -> str:
    """The run's results as a table: one line for each persona, then the total, then a line
    saying that the testers' text in the results is observations."""
    rows = [("persona", "status", "findings", "actions", "cost")]
    for report in reports:
        rows.append(
            (
                report.persona,
                report.status,
                str(len(report.findings)),
                str(report.actions),
                f"${report.cost_usd:.2f}",
            )
        )
    rows.append(
        (
            "total",
            "",
            str(sum(len(r.findings) for r in reports)),
            str(sum(r.actions for r in reports)),
            f"${sum(r.cost_usd for r in reports):.2f}",
        )
    )
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    lines = [
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in rows
    ]
    return "\n".join([*lines, "", OBSERVATIONS])


_MOST_LEVELS: Final = 4096  # folders above one that are believed, before giving up


def lies_in(fd: int, top: Identity) -> bool:
    """Whether the open folder `fd` is the folder `top` identifies or lies inside it, as the
    file system has it, whatever names led there. Each folder above is opened only to search
    it. Raises OutputError when one cannot be opened."""
    current = os.dup(fd)
    try:
        for _ in range(_MOST_LEVELS):
            info = os.fstat(current)
            if (info.st_dev, info.st_ino) == top:
                return True
            try:
                parent = os.open("..", SEARCH | os.O_DIRECTORY, dir_fd=current)
            except OSError as error:
                why = error.strerror or type(error).__name__
                raise OutputError(
                    f"cannot tell whether the results would lie inside the tested checkout: a "
                    f"folder above them cannot be opened ({why})"
                ) from None
            os.close(current)
            current = parent
            above = os.fstat(current)
            if (above.st_dev, above.st_ino) == (info.st_dev, info.st_ino):
                return False  # the root, which is its own parent
        return True  # deeper than any real folder: treated as inside, where nothing is followed
    finally:
        os.close(current)


def open_results(out: Path, tested: Path | None) -> Folder:
    """Open the results folder `out`, one part at a time from the root, or from the working
    folder when `out` is relative, making each part that is missing, mode 0o700.

    `tested` is the checkout under test, all of which is the tested branch's, so in any
    folder that lies inside it a part that is a link is refused with OutputError, whatever
    path led there. Anywhere else a link is the operator's own, as /var and /tmp are on a
    Mac, or a home folder can be, and is followed. With no checkout, because the tested
    folder is gone, every link above `out` is the operator's. `out` itself is never followed
    when it is a link, wherever it is.
    """
    top: Identity | None = None
    if tested is not None:
        try:
            info = tested.stat()
        except OSError as error:
            raise OutputError(f"cannot read {shown(tested)} ({error.strerror})") from None
        top = (info.st_dev, info.st_ino)
    first = 1 if out.is_absolute() else 0
    parts = out.parts[first:]
    # Every folder above the results is opened only to go through it, which needs search
    # permission alone; the results folder itself is opened to be read.
    current = os.open(out.anchor or ".", SEARCH | os.O_DIRECTORY)
    try:
        for index, part in enumerate(parts, start=1):
            where = Path(*out.parts[: first + index])
            if part != "..":
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, FOLDER_MODE, dir_fd=current)
            above_out = index < len(parts)
            inside = top is not None and lies_in(current, top)
            follow = above_out and (part == ".." or not inside)
            access = SEARCH if above_out else os.O_RDONLY
            flags = access | os.O_DIRECTORY | (0 if follow else os.O_NOFOLLOW)
            try:
                inner = os.open(part, flags, dir_fd=current)
            except OSError as error:
                if error.errno in NOT_A_FOLDER:
                    raise OutputError(
                        f"{shown(where)} is a link or a file, and Footfall writes no results "
                        "through a link; choose another results folder with --out"
                    ) from None
                why = error.strerror or type(error).__name__
                raise OutputError(f"cannot open {shown(where)} ({why})") from None
            os.close(current)
            current = inner
    except BaseException:
        os.close(current)
        raise
    return Folder(current, out)


@dataclass
class Results:
    """The results folder and each persona's folder in it, all held open, so that nothing is
    written by path once they are made."""

    out: Folder
    personas: dict[str, Folder]
    # The checks' folder, and a folder in it for each persona, once `export_run` made them.
    checks: Folder | None = None
    checked: dict[str, Folder] = field(default_factory=dict)

    def tidy(self) -> None:
        """Remove the persona folders, and the checks' folders, that a failed run left empty,
        so that they block no later run. A folder holding files stays."""
        for name in self.personas:
            with contextlib.suppress(OSError):
                self.out.remove(name)  # only an empty folder
        if self.checks is not None:
            for name in self.checked:
                with contextlib.suppress(OSError):
                    self.checks.remove(name)
            with contextlib.suppress(OSError):
                self.out.remove(CHECKS_COPY)

    def close(self) -> None:
        for folder in (*self.personas.values(), *self.checked.values()):
            folder.close()
        if self.checks is not None:
            self.checks.close()
        self.out.close()


def prepare_results(out: Path, personas: Sequence[str], tested: Path | None) -> Results:
    """Open the results folder, making it if it is missing, make a folder in it for each
    persona, by its id, refusing to overwrite what an earlier run left there, and return
    them all, open.

    The results folder may lie inside `tested`, the checkout under test, whose branch
    decides what is there. `open_results` says which links on the way there it refuses;
    in the results folder, OutputError refuses a link, even one to nothing, where
    summary.json or a persona's folder would go. From then on every result is written by
    name in a folder held open, never by path, so a link put in place of one later moves
    nothing.
    """
    folder = open_results(out, tested)
    made: dict[str, Folder] = {}
    try:
        names = [*personas, CHECKS_COPY, "summary.json"]
        for name in names:
            if folder.kind(name) == stat.S_IFLNK:
                raise OutputError(
                    f"{out / name} is a link, and Footfall writes no results through one; "
                    "choose another results folder with --out"
                )
        taken = [name for name in names if folder.kind(name) is not None]
        if taken:
            raise OutputError(
                f"{out / taken[0]} already exists; choose another results folder with --out, "
                "or move the old results away"
            )
        for persona in personas:
            made[persona] = folder.make(persona)
    except BaseException:
        Results(folder, made).close()
        raise
    return Results(folder, made)


def _copy(path: Path, folder: Folder, name: str) -> None:
    """Copy the file at `path` to the new file `name` in `folder`, if there is one."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return
    folder.write(name, data)


def export_run(source: Path, results: Results) -> None:
    """Copy what the run wrote in its own folder, `source`, into the results folder in phase
    1's layout: summary.json, and each persona's report.json, trace.jsonl and screenshots, and
    the scripted checks' screenshots, in `checks/<persona>/`, where the run has them.
    What the run did not write, such as the report of a persona that never ran, is left out.
    The run's own folder is Footfall's, so it is read by path; every result is written by
    name in a folder held open."""
    _copy(source / "summary.json", results.out, "summary.json")
    for persona, folder in results.personas.items():
        for name in ("report.json", "trace.jsonl"):
            _copy(source / persona / name, folder, name)
        shots = source / persona / "screenshots"
        if shots.is_dir():
            copied = folder.make("screenshots")
            try:
                for shot in sorted(shots.iterdir()):
                    _copy(shot, copied, shot.name)
            finally:
                copied.close()
    checks = source / CHECKS_COPY
    if checks.is_dir():
        results.checks = results.out.make(CHECKS_COPY)
        for persona_folder in sorted(p for p in checks.iterdir() if p.is_dir()):
            copied = results.checked[persona_folder.name] = results.checks.make(persona_folder.name)
            for shot in sorted(persona_folder.iterdir()):
                _copy(shot, copied, shot.name)


def reports_of(run_id: str) -> list[PersonaReport]:
    """Each persona's report as its row and its findings' rows keep them, in the run's order."""
    run = Run.objects.get(id=run_id)
    records = {record.persona: record for record in RunPersona.objects.filter(run=run)}
    found: dict[str, list[Finding]] = {}
    for row in FindingRow.objects.filter(run=run).order_by("order", "pk"):
        found.setdefault(row.source, []).append(
            Finding(
                title=row.title,
                severity=cast(Severity, row.severity),
                page=row.page,
                steps=tuple(row.steps),
                expected=row.expected,
                actual=row.actual,
                screenshots=tuple(row.screenshots),
                source=row.source,
                device=row.device,
            )
        )
    return [
        PersonaReport(
            persona=record.persona,
            device=record.device,
            status=cast(Status, record.status),
            reason=record.reason,
            score=record.score,
            goal_reached=cast(GoalReached | None, record.goal_reached),
            summary=record.summary,
            findings=found.get(record.persona, []),
            actions=record.actions,
            cost_usd=float(record.cost_usd),
            seconds=record.seconds,
        )
        for persona in run.persona_ids
        if (record := records.get(persona)) is not None
    ]


def _finding(data: Mapping[str, Any]) -> Finding:
    return Finding(
        title=str(data["title"]),
        severity=cast(Severity, data["severity"]),
        page=str(data["page"]),
        steps=tuple(str(step) for step in data["steps"]),
        expected=str(data["expected"]),
        actual=str(data["actual"]),
        screenshots=tuple(str(shot) for shot in data["screenshots"]),
        source=str(data["source"]),
        device=str(data["device"]),
    )


def reports_from(results: Mapping[str, Any]) -> list[PersonaReport]:
    """Each persona's report as `results_of` gives the run, in the run's order, as
    `reports_of` makes them from its rows: the persona's findings are those it made, which
    leaves the scripted checks' out. Raises KeyError, TypeError or ValueError for results
    shaped otherwise."""
    found: dict[str, list[Finding]] = {}
    for data in results["findings"]:
        finding = _finding(data)
        found.setdefault(finding.source, []).append(finding)
    records = {str(record["persona"]): record for record in results["personas"]}
    reports = []
    for persona in results["run"]["personas"]:
        record = records.get(str(persona))
        if record is None:
            continue
        reports.append(
            PersonaReport(
                persona=str(record["persona"]),
                device=str(record["device"]),
                status=cast(Status, record["status"]),
                reason=str(record["reason"]),
                score=record["score"],
                goal_reached=cast(GoalReached | None, record["goal_reached"]),
                summary=str(record["summary"]),
                findings=found.get(str(record["persona"]), []),
                actions=int(record["actions"]),
                cost_usd=float(record["cost_usd"]),
                seconds=float(record["seconds"]),
            )
        )
    return reports
