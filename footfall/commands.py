"""The commands that ask the orchestrator for runs, and the way they print what it says:
`footfall run`, `footfall test`, `footfall status`, `footfall results`, `footfall cancel` and
`footfall runs`. Also `footfall doctor`, which asks the orchestrator for the sandbox's checks,
and `footfall setup-code`, which asks it nothing: it runs in the web container and writes to
the web process's own database.

Everything a run's row or the app under test wrote is cleaned before it is printed: control
and invisible characters stripped, each text cut to a line, every `##[` broken. The settings
come from `footfall.__main__`, which parses the command line and picks the command.
"""

import argparse
import asyncio
import signal
import sys
from collections.abc import Callable, Coroutine, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Protocol

from django.db import Error as DatabaseError

from footfall import db
from footfall.actions import no_legacy_commands
from footfall.manifest import ManifestError
from footfall.orchestrator.client import (
    OrchestratorClient,
    OrchestratorError,
    RunStatus,
    export_results,
    results_table,
    results_text,
    submit_folder,
)
from footfall.orchestrator.run import APP_OUTPUT
from footfall.personas import PersonaError
from footfall.setup_code import issue
from footfall.tester.model import ModelSpecError
from footfall.tester.report import clean_text, strip_invisible
from footfall.web.app import app_addresses
from footfall.workspace import LocalRunError

__all__ = [
    "ALL_FILES_WARNING",
    "COMMANDS",
    "RunSettings",
    "ids",
    "printable",
    "say",
    "until_stopped",
]

ALL_FILES_WARNING: Final = (
    "footfall test: warning: --all-files copies every file in the folder into the app's "
    "containers, including files git would ignore, such as a .env with real keys in it."
)
_LOG_TAIL_CAP: Final = 20_000
# What each line of the app's output is printed behind: not white space, which the GitHub
# Actions runner trims before it looks for a command, and not a character it can skip.
_QUOTED: Final = "| "
_LINE_CAP: Final = 1_000  # the most characters printed of an error message, or of a problem
_PROBLEMS_CAP: Final = 20_000  # the most characters printed of a manifest's problems
_APP_NAME_CAP: Final = 40  # the most characters of an app's name in the list of runs


class RunSettings(Protocol):
    """The settings these commands read; `footfall.__main__.Settings` has them."""

    @property
    def orchestrator_socket(self) -> Path: ...

    @property
    def workspaces(self) -> Path: ...

    @property
    def results(self) -> Path: ...

    @property
    def run_cost_ceiling(self) -> float: ...

    @property
    def web_database(self) -> Path: ...

    @property
    def domain(self) -> str | None: ...


def until_stopped[T](work: Coroutine[Any, Any, T]) -> T:
    """Run `work`, cancelling it on SIGTERM or SIGHUP as asyncio already does on Ctrl-C, so
    that its cleanup, such as stopping a run, still happens when it is stopped or its terminal
    goes."""

    async def guarded() -> T:
        task = asyncio.current_task()
        assert task is not None  # noqa: S101  # always inside asyncio.run
        loop = asyncio.get_running_loop()
        for stop in (signal.SIGTERM, signal.SIGHUP):
            loop.add_signal_handler(stop, task.cancel)
        return await work

    return asyncio.run(guarded())


def ids(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _inert_tail(text: str) -> str:
    """The app's last output, cleaned, made inert for a GitHub Actions job's log.

    A command can run in a job, where the runner reads a step's output for workflow
    commands: a line that starts with `::` once leading white space is trimmed, and `##[`
    anywhere in a line, in a comparison that can skip characters that show nothing. The
    output is written by the code under test, so each line is put behind a bar and every
    `##[` is broken, and only Footfall's own writes are read as commands.

    This comes after the tail is cleaned and its invisible characters are stripped, since
    those steps remove characters, a zero-width space or a carriage return, say, that could
    otherwise stand in front of a `::` and move it to the start of a line.
    """
    return "\n".join(_QUOTED + no_legacy_commands(line) for line in text.splitlines())


def printable(error: Exception) -> str:
    """An error's message, made safe to print on standard error.

    A message can quote what the tested repository wrote, such as a key in its manifest, or
    a name from its folder. So it is cleaned of control and invisible characters, made one
    line, cut short and has every `##[` broken, so that it can neither write to the terminal
    nor forge a line of Footfall's own output or a command for a GitHub Actions job. A
    ManifestError keeps one line for each problem, each cleaned the same way.
    """
    if isinstance(error, ManifestError):
        problems = [clean_text(p, _LINE_CAP, single_line=True) for p in error.problems]
        text = clean_text(str(ManifestError(problems)), _PROBLEMS_CAP)
    else:
        text = clean_text(str(error), _LINE_CAP, single_line=True)
    return no_legacy_commands(strip_invisible(text))


def _line(text: str, cap: int = _LINE_CAP) -> str:
    """Text from a run's row, such as a reason or an app's name, as one line made safe to
    print, as an error's message is."""
    return no_legacy_commands(strip_invisible(clean_text(text, cap, single_line=True)))


def _tail_of(text: str) -> str:
    return _inert_tail(strip_invisible(clean_text(text, _LOG_TAIL_CAP)))


def say(command: str) -> Callable[[str], None]:
    def say(message: str) -> None:
        print(f"footfall {command}: {message}", file=sys.stderr)

    return say


def _refused(command: str, error: Exception) -> int:
    """Say why a command could not go ahead, in one line, with the app's last output after
    it when the error holds some, and return the exit code for it."""
    say(command)(printable(error))
    tail = getattr(error, "log_tail", "")
    if isinstance(tail, str) and tail:
        print(f"{APP_OUTPUT}\n{_tail_of(tail)}", file=sys.stderr)
    return 1


# What a command that asks the orchestrator for something can expect to go wrong, each said in
# a line of its own rather than with a traceback.
_EXPECTED: Final = (
    LocalRunError,
    OrchestratorError,
    ManifestError,
    PersonaError,
    ModelSpecError,
    OSError,
)


def _client(settings: RunSettings) -> OrchestratorClient:
    return OrchestratorClient(settings.orchestrator_socket)


def _progress(command: str) -> Callable[[RunStatus], None]:
    """Say on standard error each state a run waited for moves to, after the first, which the
    run's place in the queue has already said."""
    seen: list[str] = []

    def said(status: RunStatus) -> None:
        if seen:
            say(command)(f"run {_line(status.run_id)} is {_line(status.state)}")
        seen.append(status.state)

    return said


def _submit(
    args: argparse.Namespace, settings: RunSettings, *, wait: bool, out: Path | None
) -> int:
    command = args.command
    if args.all_files:
        print(ALL_FILES_WARNING.replace("footfall test:", f"footfall {command}:"), file=sys.stderr)
    try:
        reports = until_stopped(
            submit_folder(
                _client(settings),
                Path(args.folder),
                persona_ids=args.personas,
                brief_name=args.brief,
                focus=args.focus,
                model_spec=args.model,
                cost_ceiling_usd=(
                    settings.run_cost_ceiling if args.cost_ceiling is None else args.cost_ceiling
                ),
                workspaces=settings.workspaces,
                results=settings.results,
                quick=getattr(args, "quick", False),
                all_files=args.all_files,
                untracked=args.untracked,
                wait=wait,
                out=out,
                # `footfall test` keeps phase 1's standard output, so its place goes beside
                # its other progress; `footfall run` prints it as its answer.
                queued=say(command) if command == "test" else None,
                said=_progress(command),
                checks=say(command) if command == "test" else None,
            )
        )
    except _EXPECTED as error:
        return _refused(command, error)
    if out is not None:
        print(f"The results are in {out}.")
    return 1 if any(report.status == "failed" for report in reports or []) else 0


def _test(args: argparse.Namespace, settings: RunSettings) -> int:
    return _submit(args, settings, wait=True, out=args.out)


def _run(args: argparse.Namespace, settings: RunSettings) -> int:
    return _submit(args, settings, wait=args.wait, out=None)


def _columns(rows: Sequence[Sequence[str]]) -> str:
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in rows
    )


def _status_text(status: RunStatus) -> str:
    state = _line(status.state)
    if status.place is not None:
        state += f", at place {status.place} in the queue"
    rows = [
        ("run", _line(status.run_id)),
        ("state", state),
        ("mode", _line(status.mode)),
        ("spent", f"${status.cost_usd:.2f}"),
        ("merge", _line(status.merge_status)),
    ]
    message, _, tail = status.reason.partition(f"\n\n{APP_OUTPUT}\n")
    if message:
        rows.append(("reason", _line(message)))
    lines = [_columns(rows)]
    if tail:
        lines.append(f"{APP_OUTPUT}\n{_tail_of(tail)}")
    if status.personas:
        personas = [("persona", "status", "reason")]
        personas += [(_line(p.persona), _line(p.status), _line(p.reason)) for p in status.personas]
        lines.append(_columns(personas))
    return "\n\n".join(lines)


def _status(args: argparse.Namespace, settings: RunSettings) -> int:
    try:
        status = until_stopped(_client(settings).status(args.run))
    except OrchestratorError as error:
        return _refused("status", error)
    print(_status_text(status))
    return 0


def _results(args: argparse.Namespace, settings: RunSettings) -> int:
    async def work() -> tuple[dict[str, Any], str]:
        found = await _client(settings).results(args.run)
        # Only the table needs a finished run: --json shows any run, --out one that is over.
        shown = args.json or args.out is not None
        table = "" if shown else results_table(found, args.run)[0]
        if args.out is not None:
            await export_results(found, args.out, settings.results)
        return found, table

    try:
        found, table = until_stopped(work())
    except _EXPECTED as error:
        return _refused("results", error)
    if args.json:
        print(results_text(found))
    elif args.out is None:
        print(table)
    if args.out is not None:
        print(f"The results are in {args.out}.")
    return 0


def _cancel(args: argparse.Namespace, settings: RunSettings) -> int:
    try:
        state = _line(until_stopped(_client(settings).cancel(args.run)))
    except OrchestratorError as error:
        return _refused("cancel", error)
    if state == "cancelled":
        print(f"Run {args.run} is cancelled.")
    elif state in ("finished", "failed"):
        print(f"Run {args.run} had already {state}, so there was nothing to cancel.")
    else:
        print(f"Run {args.run} is stopping; footfall status {args.run} says when it has.")
    return 0


def _moment(text: str | None) -> str:
    """A time a run's row holds, in UTC to the minute."""
    if text is None:
        return ""
    try:
        return datetime.fromisoformat(text).astimezone(UTC).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return _line(text)


def _runs(args: argparse.Namespace, settings: RunSettings) -> int:
    try:
        lines = until_stopped(_client(settings).runs())
    except OrchestratorError as error:
        return _refused("runs", error)
    if not lines:
        print("There are no runs yet.")
        return 0
    rows = [("run", "state", "mode", "app", "created", "finished")]
    rows += [
        (
            _line(line.run_id),
            _line(line.state),
            _line(line.mode),
            _line(line.app_name, _APP_NAME_CAP),
            _moment(line.created_at),
            _moment(line.finished_at),
        )
        for line in lines
    ]
    print(_columns(rows))
    return 0


# The exit status of `setup-code` when the GitHub App exists and there is no code to give.
APP_EXISTS: Final = 3


def _setup_code(args: argparse.Namespace, settings: RunSettings) -> int:
    """Issue a code into the web database, which `footfall web` makes and migrates when it
    starts. The file is opened read-write and never made or migrated here, so until the web
    process has done both this fails, and `footfall setup` asks again.

    The orchestrator is asked first. Once the GitHub App exists, installed or not, the code has
    no use, so none is issued, the web database is left alone, and this prints where to change
    the App's addresses and exits with status 3, which `footfall setup` takes as an answer."""
    try:
        app = until_stopped(_client(settings).github())
    except OrchestratorError as error:
        return _refused("setup-code", error)
    if app.created:
        print(
            "The GitHub App exists, so there is no setup code. If the domain has changed, "
            f"change the App's addresses on GitHub at {_line(app.settings_url or '')}"
        )
        if settings.domain is not None:
            print(f"The App's addresses on {_line(settings.domain)} are:")
            for label, address in app_addresses(settings.domain):
                print(f"  {label}: {_line(address)}")
        return APP_EXISTS
    try:
        db.use(settings.web_database)
        code = issue(datetime.now(UTC))
    except DatabaseError as error:
        # The class alone: the database's message can quote a path.
        say("setup-code")(
            "the web database, which FOOTFALL_WEB_DATABASE names, is not ready yet "
            f"({type(error).__name__}). footfall web makes it when it starts."
        )
        return 1
    print(code)
    return 0


def _doctor(args: argparse.Namespace, settings: RunSettings) -> int:
    try:
        checks = until_stopped(_client(settings).doctor())
    except OrchestratorError as error:
        return _refused("doctor", error)
    for check in checks:
        label = "ok   " if check.passed else "FAIL "
        detail = _line(check.detail)
        print(f"{label} {_line(check.name)}" + (f": {detail}" if detail else ""))
    return 0 if all(check.passed for check in checks) else 1


COMMANDS: Final[Mapping[str, Callable[[argparse.Namespace, RunSettings], int]]] = {
    "run": _run,
    "status": _status,
    "results": _results,
    "cancel": _cancel,
    "runs": _runs,
    "setup-code": _setup_code,
    "doctor": _doctor,
    "test": _test,
}
