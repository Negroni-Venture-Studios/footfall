"""Footfall's command line.

    footfall run <folder> [--personas ids] [--brief name] [--focus text] [--model spec]
                          [--quick] [--cost-ceiling dollars] [--untracked | --all-files]
                          [--wait]
    footfall status <run>
    footfall results <run> [--json] [--out dir]
    footfall cancel <run>
    footfall runs
    footfall test <folder> [--personas ids] [--brief name] [--focus text] [--model spec]
                           [--out dir] [--cost-ceiling dollars] [--untracked | --all-files]
    footfall orchestrator
    footfall runner
    footfall proxy

`footfall orchestrator` serves runs: it keeps the run database, the queue and the day's
spend, and answers the commands above on its Unix socket. `footfall run` copies a local
folder into a new run's workspace and asks the orchestrator to queue the run, then prints
the run's id and its place in the queue; with `--wait` it waits for the run to end and
prints its table. It copies only the files git tracks, unless `--untracked` adds the
untracked files git does not ignore or `--all-files` copies every file. `--quick` runs the
scripted checks alone. `footfall status`, `footfall results`, `footfall cancel` and
`footfall runs` ask the orchestrator about a run, or the newest fifty. `footfall test` is
`footfall run --wait` with phase 1's table, and the results written to `--out`; its standard
output is phase 1's, with the run's place in the queue on standard error.
`footfall runner` serves the runner, the one process that holds the Docker socket, on its
Unix socket. `footfall proxy` serves the egress proxy and its control socket. The
development compose file, `deploy/dev/compose.yaml`, runs them together.

Settings come from the environment:

| Variable | Default |
|---|---|
| `FOOTFALL_ORCHESTRATOR_SOCKET` | `/run/footfall-orchestrator/orchestrator.sock` |
| `FOOTFALL_RUNNER_SOCKET` | `/run/footfall/runner.sock` |
| `FOOTFALL_PROXY_CONTROL` | `/run/footfall-proxy/proxy.sock` |
| `FOOTFALL_WORKSPACES` | `/var/lib/footfall/workspaces` |
| `FOOTFALL_RUNS` | `/var/lib/footfall-runs` |
| `FOOTFALL_RUNTIME` | `runsc` |
| `FOOTFALL_PROXY_CONTAINER` | `footfall-proxy` |
| `FOOTFALL_ORCHESTRATOR_CONTAINER` | `footfall-orchestrator` |
| `FOOTFALL_DISK_BUDGET_MIB` | `8192` |
| `FOOTFALL_RUN_LIFETIME_MINUTES` | `90` |
| `FOOTFALL_RUN_COST_CEILING_USD` | `12` |
| `FOOTFALL_DATABASE` | `/var/lib/footfall/footfall.sqlite3` |
| `FOOTFALL_RESULTS` | `/var/lib/footfall/results` |
| `FOOTFALL_PROXY_CONNECTIONS_PER_RUN` | `256` |
| `FOOTFALL_MAX_PERSONAS_PER_RUN` | `12` |
| `FOOTFALL_MAX_PERSONAS_AT_ONCE` | `12` |
| `FOOTFALL_MAX_QUEUED_RUNS` | `20` |
| `FOOTFALL_DAILY_SPEND_USD` | `50` |
| `FOOTFALL_RETENTION_DAYS` | `14` |

`FOOTFALL_ORCHESTRATOR_SOCKET` is where the orchestrator answers, mode 0600, so that only its
own user can ask it anything; the commands above find it there. `FOOTFALL_RUNTIME=runc`
starts containers without gVisor, for development on a machine that lacks it, and every
command then prints a warning. `FOOTFALL_DISK_BUDGET_MIB` is the most disk, in MiB, that the
runner lets one run use, counting every copy of its app. `FOOTFALL_RUN_LIFETIME_MINUTES` is
the longest a run may last before the runner stops it, whether or not its caller is still
there. `FOOTFALL_RUN_COST_CEILING_USD`, which `--cost-ceiling` overrides, is the most a run
may spend on model calls, in dollars from 0.01 to 1000: once its personas together reach it,
none starts another turn. The tested repository cannot raise it. `FOOTFALL_DATABASE` is the
run database, which the orchestrator opens and migrates, and `FOOTFALL_RESULTS` the folder
each run's screenshots and exports are written to, which `--out` copies from.
`FOOTFALL_PROXY_CONNECTIONS_PER_RUN` is the most connections one run may hold open through
the egress proxy at once; the proxy refuses the next with a 503, so that one run cannot
starve the others. The orchestrator reads the next five when it starts.
`FOOTFALL_MAX_PERSONAS_PER_RUN` is the most personas one run may have, at most 32, the most
the browsers are sized for, and `FOOTFALL_MAX_PERSONAS_AT_ONCE` the most that may run at
once across every run; a full run takes one of those for each persona and a quick run one.
`FOOTFALL_MAX_QUEUED_RUNS` is the most runs that may wait in the queue.
`FOOTFALL_DAILY_SPEND_USD` is the most every run together may spend on model calls in a UTC
day: once it is reached, every persona stops at its next turn, and a full run fails at its
start, while quick runs still go. `FOOTFALL_RETENTION_DAYS` is how long a run is kept, with
its results, after it ends. `FOOTFALL_RUNS` must belong to root and be writable by root
alone, as must every folder above it, or the runner will not start. The runner sees the
folders above it only as its own container shows them, so on the host, where Docker finds
the folder, each folder above it must be root's alone too.
"""

import argparse
import asyncio
import logging
import os
import re
import signal
import sys
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, TextIO

from django.db import Error as DatabaseError

from footfall.actions import no_legacy_commands
from footfall.manifest import ManifestError
from footfall.orchestrator.client import (
    OrchestratorClient,
    OrchestratorError,
    RunStatus,
    export_results,
    results_text,
    submit_folder,
    table_of,
)
from footfall.orchestrator.run import APP_OUTPUT, PROXY_PORT, RUNC_WARNING, DatabaseOpenError
from footfall.orchestrator.server import run_service
from footfall.orchestrator.settings import LimitsError
from footfall.personas import PersonaError
from footfall.proxy.control import ProxyControlClient, serve_control
from footfall.proxy.policy import Policy
from footfall.proxy.server import ProxyServer
from footfall.runner.client import RunnerClient
from footfall.runner.engine import DockerEngine
from footfall.runner.server import serve
from footfall.runner.service import RunnerService, RunnerSetupError
from footfall.runs.models import RUN_ID_PATTERN
from footfall.spend import MOST_DOLLARS, is_cost_ceiling
from footfall.tester.model import DEFAULT_MODEL, ModelSpecError
from footfall.tester.report import clean_text, strip_invisible
from footfall.workspace import LocalRunError

__all__ = [
    "ALL_FILES_WARNING",
    "RUNC_WARNING",
    "Settings",
    "main",
    "run_orchestrator",
    "run_proxy",
    "run_runner",
]

ALL_FILES_WARNING: Final = (
    "footfall test: warning: --all-files copies every file in the folder into the app's "
    "containers, including files git would ignore, such as a .env with real keys in it."
)
RUNTIMES: Final = ("runsc", "runc")
# The images the runner starts, as `docker build` tags them for development.
RUNTIME_IMAGES: Final = {"python3.13": "footfall-python3.13:dev", "node26": "footfall-node26:dev"}
BROWSERS_IMAGE: Final = "footfall-browsers:dev"
DEFAULT_OUT: Final = Path("footfall-results")
_CONTAINER_NAME: Final = re.compile(r"[a-z0-9][a-z0-9.-]{0,62}")
_MIB: Final = 1024**2
_MOST_MIB: Final = 16 * 1024**2  # 16 TiB, far beyond any disk a run could have
_MOST_MINUTES: Final = 7 * 24 * 60  # a week, far beyond any run's own limits
_MOST_CONNECTIONS: Final = 65_536  # far beyond the proxy's own limit on all runs together
_DOLLARS: Final = re.compile(r"[0-9]{1,4}(\.[0-9]{1,2})?")
_LOG_TAIL_CAP: Final = 20_000
# What each line of the app's output is printed behind: not white space, which the GitHub
# Actions runner trims before it looks for a command, and not a character it can skip.
_QUOTED: Final = "| "
_LINE_CAP: Final = 1_000  # the most characters printed of an error message, or of a problem
_PROBLEMS_CAP: Final = 20_000  # the most characters printed of a manifest's problems
_STOPPED: Final = 130  # the exit code when a command is stopped by a signal
_APP_NAME_CAP: Final = 40  # the most characters of an app's name in the list of runs

_DEFAULTS: Final = {
    # A folder of its own, which only the orchestrator mounts.
    "FOOTFALL_ORCHESTRATOR_SOCKET": "/run/footfall-orchestrator/orchestrator.sock",
    "FOOTFALL_RUNNER_SOCKET": "/run/footfall/runner.sock",
    # A folder of its own, which only the proxy and the runner mount.
    "FOOTFALL_PROXY_CONTROL": "/run/footfall-proxy/proxy.sock",
    "FOOTFALL_WORKSPACES": "/var/lib/footfall/workspaces",
    "FOOTFALL_RUNS": "/var/lib/footfall-runs",
    "FOOTFALL_RUNTIME": "runsc",
    "FOOTFALL_PROXY_CONTAINER": "footfall-proxy",
    "FOOTFALL_ORCHESTRATOR_CONTAINER": "footfall-orchestrator",
    "FOOTFALL_DISK_BUDGET_MIB": "8192",
    # A persona stops by its own limits within about an hour of the run's start, install and
    # seed included (docs/design.md, Limits and spend), so this is margin, not a limit on work.
    "FOOTFALL_RUN_LIFETIME_MINUTES": "90",
    # The design's worst case for a run of the default personas: twelve at $1 each.
    "FOOTFALL_RUN_COST_CEILING_USD": "12",
    "FOOTFALL_PROXY_CONNECTIONS_PER_RUN": "256",
    "FOOTFALL_DATABASE": "/var/lib/footfall/footfall.sqlite3",
    "FOOTFALL_RESULTS": "/var/lib/footfall/results",
}


class SettingsError(ValueError):
    """A setting in the environment that Footfall cannot use."""


def dollars(text: str, name: str) -> float:
    """A cost ceiling in dollars, from 0.01 to `MOST_DOLLARS`, with at most two decimal
    places. Raises SettingsError, naming `name`, for anything else."""
    if not _DOLLARS.fullmatch(text) or not is_cost_ceiling(float(text)):
        raise SettingsError(
            f"{name} must be a number of dollars from 0.01 to {MOST_DOLLARS}, such as 12 or "
            f"7.50, not {text!r}"
        )
    return float(text)


@dataclass(frozen=True)
class Settings:
    """Footfall's settings, from the environment."""

    orchestrator_socket: Path
    runner_socket: Path
    proxy_control: Path
    workspaces: Path
    runs: Path
    runtime: str
    proxy_container: str
    orchestrator_container: str
    disk_budget: int  # bytes
    run_lifetime: int  # seconds
    run_cost_ceiling: float  # dollars, for every model call of a footfall test run
    proxy_connections_per_run: int  # open at once, through the egress proxy
    database: Path
    results: Path

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        def get(name: str) -> str:
            return env.get(name) or _DEFAULTS[name]

        def path(name: str) -> Path:
            value = Path(get(name))
            if not value.is_absolute():
                raise SettingsError(f"{name} must be an absolute path, not {str(value)!r}")
            return value

        def container(name: str) -> str:
            value = get(name)
            if not _CONTAINER_NAME.fullmatch(value):
                raise SettingsError(
                    f"{name} must be a container name of lower-case letters, digits, dots "
                    f"and hyphens, not {value!r}"
                )
            return value

        def whole(name: str, unit: str, most: int) -> int:
            # Set but empty is an error too: a limit is never the default in silence.
            value = env[name] if name in env else _DEFAULTS[name]
            if not value.isascii() or not value.isdigit() or not 1 <= int(value) <= most:
                raise SettingsError(
                    f"{name} must be a whole number of {unit} from 1 to {most}, not {value!r}"
                )
            return int(value)

        runtime = get("FOOTFALL_RUNTIME")
        if runtime not in RUNTIMES:
            raise SettingsError(f"FOOTFALL_RUNTIME must be runsc or runc, not {runtime!r}")
        return cls(
            orchestrator_socket=path("FOOTFALL_ORCHESTRATOR_SOCKET"),
            runner_socket=path("FOOTFALL_RUNNER_SOCKET"),
            proxy_control=path("FOOTFALL_PROXY_CONTROL"),
            workspaces=path("FOOTFALL_WORKSPACES"),
            runs=path("FOOTFALL_RUNS"),
            runtime=runtime,
            proxy_container=container("FOOTFALL_PROXY_CONTAINER"),
            orchestrator_container=container("FOOTFALL_ORCHESTRATOR_CONTAINER"),
            disk_budget=whole("FOOTFALL_DISK_BUDGET_MIB", "MiB", _MOST_MIB) * _MIB,
            run_lifetime=whole("FOOTFALL_RUN_LIFETIME_MINUTES", "minutes", _MOST_MINUTES) * 60,
            # Set but empty is an error too, as for the limits above.
            run_cost_ceiling=dollars(
                env.get(
                    "FOOTFALL_RUN_COST_CEILING_USD", _DEFAULTS["FOOTFALL_RUN_COST_CEILING_USD"]
                ),
                "FOOTFALL_RUN_COST_CEILING_USD",
            ),
            proxy_connections_per_run=whole(
                "FOOTFALL_PROXY_CONNECTIONS_PER_RUN", "connections", _MOST_CONNECTIONS
            ),
            database=path("FOOTFALL_DATABASE"),
            results=path("FOOTFALL_RESULTS"),
        )


# ---------------------------------------------------------------- the services


async def run_runner(settings: Settings) -> None:
    """Remove what an earlier runner left, then serve the runner on its socket until stopped.

    The socket's mode is 0660 and its group is the runner's own, so a runner started as
    "0:10001" can be reached by the orchestrator's user, 10001, and by nobody else.
    """
    service = RunnerService(
        DockerEngine(),
        ProxyControlClient(settings.proxy_control),
        workspaces=settings.workspaces,
        runs=settings.runs,
        images=RUNTIME_IMAGES,
        browsers_image=BROWSERS_IMAGE,
        proxy_container=settings.proxy_container,
        orchestrator_container=settings.orchestrator_container,
        proxy_port=PROXY_PORT,
        runtime=settings.runtime,
        disk_budget=settings.disk_budget,
        lifetime=settings.run_lifetime,
    )
    await asyncio.to_thread(service.sweep)
    group = os.getegid()
    logging.getLogger(__name__).info(
        "the runner is serving %s for group %d", settings.runner_socket, group
    )
    await serve(service, settings.runner_socket, group=group)


async def run_orchestrator(settings: Settings) -> None:
    """Serve runs on the orchestrator's socket until stopped: the run database, the queue,
    the limits and the day's spend, which `footfall.orchestrator.server.run_service` starts in
    their order. Each run's containers are the runner's to start and stop."""
    await run_service(
        socket_path=settings.orchestrator_socket,
        database=settings.database,
        environ=os.environ,
        runner=RunnerClient(settings.runner_socket),
        results=settings.results,
        workspaces=settings.workspaces,
        proxy_container=settings.proxy_container,
    )


async def run_proxy(settings: Settings, *, port: int = PROXY_PORT, allowed_uid: int = 0) -> None:
    """Serve the egress proxy's control socket until stopped.

    The proxy listens on no interface of its own: the runner tells it, over the control
    socket, its address on each run's network, and it listens there on `port` for that run.
    The control socket answers only `allowed_uid`, root, which is the runner's user.
    """
    proxy = ProxyServer(Policy(), port=port, max_per_run=settings.proxy_connections_per_run)
    try:
        await serve_control(proxy, settings.proxy_control, allowed_uid=allowed_uid)
    finally:
        await proxy.close()


def _until_stopped[T](work: Coroutine[Any, Any, T]) -> T:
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


# ---------------------------------------------------------------- runs


def _ids(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _inert_tail(text: str) -> str:
    """The app's last output, cleaned, made inert for a GitHub Actions job's log.

    A command can run in a job, where the runner reads a step's output for workflow
    commands: a line that starts with `::` once leading white space is trimmed, and `##[`
    anywhere in a line, in a comparison that can skip characters that show nothing. The
    output is written by the code under test, so each line is put behind a bar and every
    `##[` is broken, and only Footfall's own writes, such as its masks, are read as commands.

    This comes after the tail is cleaned and its invisible characters are stripped, since
    those steps remove characters, a zero-width space or a carriage return, say, that could
    otherwise stand in front of a `::` and move it to the start of a line.
    """
    return "\n".join(_QUOTED + no_legacy_commands(line) for line in text.splitlines())


def _printable(error: Exception) -> str:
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


def _say(command: str) -> Callable[[str], None]:
    def say(message: str) -> None:
        print(f"footfall {command}: {message}", file=sys.stderr)

    return say


def _refused(command: str, error: Exception) -> int:
    """Say why a command could not go ahead, in one line, with the app's last output after
    it when the error holds some, and return the exit code for it."""
    _say(command)(_printable(error))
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


def _client(settings: Settings) -> OrchestratorClient:
    return OrchestratorClient(settings.orchestrator_socket)


def _no_key(command: str, model: str) -> bool:
    """Whether a run of a real model is asked for with no API key: the orchestrator, which
    shares the command line's environment, would have none to call it with."""
    if model.startswith("fake:") or os.environ.get("ANTHROPIC_API_KEY"):
        return False
    _say(command)("set ANTHROPIC_API_KEY, or try Footfall without one with --model fake:<script>")
    return True


def _progress(command: str) -> Callable[[RunStatus], None]:
    """Say on standard error each state a run waited for moves to, after the first, which the
    run's place in the queue has already said."""
    seen: list[str] = []

    def said(status: RunStatus) -> None:
        if seen:
            _say(command)(f"run {_line(status.run_id)} is {_line(status.state)}")
        seen.append(status.state)

    return said


def _submit(args: argparse.Namespace, settings: Settings, *, wait: bool, out: Path | None) -> int:
    command = args.command
    if args.all_files:
        print(ALL_FILES_WARNING.replace("footfall test:", f"footfall {command}:"), file=sys.stderr)
    try:
        reports = _until_stopped(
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
                queued=_say(command) if command == "test" else None,
                said=_progress(command),
            )
        )
    except _EXPECTED as error:
        return _refused(command, error)
    if out is not None:
        print(f"The results are in {out}.")
    return 1 if any(report.status == "failed" for report in reports or []) else 0


def _test(args: argparse.Namespace, settings: Settings) -> int:
    if _no_key("test", args.model):
        return 2
    return _submit(args, settings, wait=True, out=args.out)


def _run(args: argparse.Namespace, settings: Settings) -> int:
    if not args.quick and _no_key("run", args.model):
        return 2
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


def _status(args: argparse.Namespace, settings: Settings) -> int:
    try:
        status = _until_stopped(_client(settings).status(args.run))
    except OrchestratorError as error:
        return _refused("status", error)
    print(_status_text(status))
    return 0


def _results(args: argparse.Namespace, settings: Settings) -> int:
    async def work() -> tuple[dict[str, Any], str]:
        found = await _client(settings).results(args.run)
        table = "" if args.json else table_of(found)[0]
        if args.out is not None:
            await export_results(found, args.out, settings.results)
        return found, table

    try:
        found, table = _until_stopped(work())
    except _EXPECTED as error:
        return _refused("results", error)
    if args.json:
        print(results_text(found))
    elif args.out is None:
        print(table)
    if args.out is not None:
        print(f"The results are in {args.out}.")
    return 0


def _cancel(args: argparse.Namespace, settings: Settings) -> int:
    try:
        state = _line(_until_stopped(_client(settings).cancel(args.run)))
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


def _runs(args: argparse.Namespace, settings: Settings) -> int:
    try:
        lines = _until_stopped(_client(settings).runs())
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


def _orchestrator(settings: Settings) -> int:
    say = _say("orchestrator")
    try:
        _until_stopped(run_orchestrator(settings))
    except DatabaseOpenError as error:
        # The class alone: the database's message can quote a path.
        cause = type(error.__cause__).__name__
        say(f"could not open the run database, which FOOTFALL_DATABASE names ({cause})")
        return 1
    except DatabaseError as error:
        say(f"the run database, which FOOTFALL_DATABASE names, failed ({type(error).__name__})")
        return 1
    except LimitsError as error:
        say(_printable(error))
        return 2
    except OSError as error:
        say(_printable(error))
        return 1
    return 0


# ---------------------------------------------------------------- the command line


class _InertFormatter(logging.Formatter):
    """Formats a log line with the characters that show nothing stripped and every `##[`
    broken. A line can name a file or a folder of the tested branch's choosing, and in a
    GitHub Actions job the runner reads `##[` anywhere in a line of a step's output as a
    command, so a log line is made as inert as the app's own output."""

    def format(self, record: logging.LogRecord) -> str:
        return no_legacy_commands(strip_invisible(super().format(record)))


def _stderr_handler(stream: TextIO) -> logging.Handler:
    handler = logging.StreamHandler(stream)
    handler.setFormatter(_InertFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    return handler


def _cost_ceiling(text: str) -> float:
    try:
        return dollars(text, "--cost-ceiling")
    except SettingsError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _run_id(text: str) -> str:
    if not RUN_ID_PATTERN.fullmatch(text):
        raise argparse.ArgumentTypeError(
            f"{text[:40]!r} is not a run id, which is r_ and 26 letters and digits, as "
            "footfall run printed it"
        )
    return text


def _run_flags(command: argparse.ArgumentParser) -> None:
    """The flags `footfall run` and `footfall test` share, for the folder and its run."""
    command.add_argument("folder", help="the folder to test, with footfall.toml at its root")
    command.add_argument(
        "--personas",
        type=_ids,
        default=[],
        help="persona ids, separated by commas (default: the manifest's)",
    )
    command.add_argument("--brief", default="default", help="the brief to use (default: default)")
    command.add_argument("--focus", default=None, help="what the testers should pay attention to")
    command.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"the model, or fake:<script> for a scripted one (default: {DEFAULT_MODEL})",
    )
    command.add_argument(
        "--cost-ceiling",
        type=_cost_ceiling,
        default=None,
        metavar="DOLLARS",
        help=(
            "the most the run may spend on model calls, in dollars; once its personas reach "
            "it, none starts another turn (default: FOOTFALL_RUN_COST_CEILING_USD, or 12)"
        ),
    )
    # --all-files already copies every untracked file, so the two together are refused.
    copied = command.add_mutually_exclusive_group()
    copied.add_argument(
        "--untracked",
        action="store_true",
        help=(
            "copy the untracked files git does not ignore as well, each named on standard "
            "error first; the folder's own .gitignore decides which they are"
        ),
    )
    copied.add_argument(
        "--all-files",
        action="store_true",
        help=(
            "copy every file in the folder, ignored ones included; needed outside git, which "
            "otherwise decides what is copied"
        ),
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="footfall", description="Test web apps the way strangers would use them."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser(
        "run",
        help="queue a run of a local folder",
        description=(
            "Copy the app in a local folder for a new run and ask the orchestrator to queue "
            "it, then print the run's id and its place in the queue. Copies only the files "
            "git tracks, unless --untracked or --all-files says otherwise, and refuses a "
            "sparse checkout without --all-files. With --wait, exits as footfall test does."
        ),
    )
    _run_flags(run)
    run.add_argument(
        "--quick",
        action="store_true",
        help="run the scripted checks alone, with no persona and no model call",
    )
    run.add_argument(
        "--wait", action="store_true", help="wait for the run to end and print its table"
    )
    status = commands.add_parser("status", help="say how a run is going")
    status.add_argument("run", type=_run_id, help="the run's id")
    results = commands.add_parser(
        "results",
        help="print a run's results, or write them to a folder",
        description="Print a run's table, its results as JSON, or write them to a folder.",
    )
    results.add_argument("run", type=_run_id, help="the run's id")
    results.add_argument(
        "--json", action="store_true", help="print the results as JSON instead of the table"
    )
    results.add_argument(
        "--out",
        type=Path,
        default=None,
        help="write the results to this folder, in footfall test's layout",
    )
    cancel = commands.add_parser("cancel", help="cancel a queued run, or stop a running one")
    cancel.add_argument("run", type=_run_id, help="the run's id")
    commands.add_parser("runs", help="list the newest fifty runs")
    test = commands.add_parser(
        "test",
        help="test a local folder with AI personas",
        description=(
            "Test the app in a local folder. Copies only the files git tracks, unless "
            "--untracked or --all-files says otherwise, and refuses a sparse checkout "
            "without --all-files. Exits with 0 when every persona ran, "
            "1 when one failed or the run could not go ahead, and 2 for a setting that is "
            "wrong."
        ),
    )
    _run_flags(test)
    test.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"the folder for the results (default: {DEFAULT_OUT})",
    )
    commands.add_parser(
        "orchestrator", help="serve runs: the run database, the queue and their socket"
    )
    commands.add_parser("runner", help="serve the runner, which alone holds the Docker socket")
    commands.add_parser("proxy", help="serve the egress proxy")
    return parser


_COMMANDS: Final[Mapping[str, Callable[[argparse.Namespace, Settings], int]]] = {
    "run": _run,
    "status": _status,
    "results": _results,
    "cancel": _cancel,
    "runs": _runs,
    "test": _test,
}


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return its exit code."""
    if os.environ.get("FOOTFALL_RUNTIME") == "runc":
        print(RUNC_WARNING, file=sys.stderr)
    args = _parser().parse_args(argv)
    try:
        settings = Settings.from_env(os.environ)
    except SettingsError as error:
        print(f"footfall: {error}", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, handlers=[_stderr_handler(sys.stderr)])
    try:
        if args.command in _COMMANDS:
            return _COMMANDS[args.command](args, settings)
        if args.command == "orchestrator":
            return _orchestrator(settings)
        _until_stopped(run_runner(settings) if args.command == "runner" else run_proxy(settings))
    except (KeyboardInterrupt, asyncio.CancelledError):
        return _STOPPED
    except RunnerSetupError as error:
        print(f"footfall runner: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
