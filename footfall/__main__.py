"""Footfall's command line.

    footfall run <folder> [--personas ids] [--brief name] [--focus text] [--model spec]
                          [--quick] [--cost-ceiling dollars] [--untracked | --all-files]
                          [--wait]
    footfall status <run>
    footfall results <run> [--json] [--out dir]
    footfall cancel <run>
    footfall runs
    footfall setup-code
    footfall doctor
    footfall test <folder> [--personas ids] [--brief name] [--focus text] [--model spec]
                           [--out dir] [--cost-ceiling dollars] [--untracked | --all-files]
    footfall orchestrator
    footfall runner
    footfall proxy
    footfall web

`footfall orchestrator` serves runs: it keeps the run database, the queue and the day's
spend, and answers the commands above on its Unix socket. `footfall run` copies a local
folder into a new run's workspace and asks the orchestrator to queue the run, then prints
the run's id and its place in the queue; with `--wait` it waits for the run to end and
prints its table. It copies only the files git tracks, unless `--untracked` adds the
untracked files git does not ignore or `--all-files` copies every file. `--quick` runs the
scripted checks alone. `footfall status`, `footfall results`, `footfall cancel` and
`footfall runs` ask the orchestrator about a run, or the newest fifty. `footfall setup-code`
prints a new one-time setup code for the first-run page, and keeps only its hash, in the web
process's own database; it runs in the web container, and fails until `footfall web` has made
that database.
`footfall doctor` runs the sandbox's checks, through a check run that starts like any other, and
prints a line for each; it exits 1 when one fails, and is refused while a run is under way.
`footfall test` is `footfall run --wait` with phase 1's table, and the results written to
`--out`; its standard output is phase 1's, with the run's place in the queue on standard error.
`footfall runner` serves the runner, the one process that holds the Docker socket, on its
Unix socket. `footfall proxy` serves the egress proxy and its control socket. `footfall web`
serves the web process under Uvicorn on port 8000, for Caddy; it will not start without
`FOOTFALL_DOMAIN` and a `FOOTFALL_SECRET_KEY` of at least 50 characters, at least five of them
distinct, which only it reads and never prints. It makes and migrates its own database before
it serves. The development compose file, `deploy/dev/compose.yaml`, runs the others together.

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
| `FOOTFALL_KEYS` | `/var/lib/footfall/data/keys` |
| `FOOTFALL_DATABASE` | `/var/lib/footfall/footfall.sqlite3` |
| `FOOTFALL_RESULTS` | `/var/lib/footfall/results` |
| `FOOTFALL_WEB_DATABASE` | `/var/lib/footfall/web/footfall-web.sqlite3` |
| `FOOTFALL_PROXY_CONNECTIONS_PER_RUN` | `256` |
| `FOOTFALL_MAX_PERSONAS_PER_RUN` | `12` |
| `FOOTFALL_MAX_PERSONAS_AT_ONCE` | `12` |
| `FOOTFALL_MAX_QUEUED_RUNS` | `20` |
| `FOOTFALL_DAILY_SPEND_USD` | `50` |
| `FOOTFALL_RETENTION_DAYS` | `14` |
| `FOOTFALL_BROWSERS_IMAGE` | `footfall-browsers:dev` |
| `FOOTFALL_PYTHON_IMAGE` | `footfall-python3.13:dev` |
| `FOOTFALL_NODE_IMAGE` | `footfall-node26:dev` |
| `FOOTFALL_DOMAIN` | none |
| `FOOTFALL_SERVER_ADDRESSES` | none |

`FOOTFALL_ORCHESTRATOR_SOCKET` is where the orchestrator answers, mode 0600, so that only
its own user can ask it anything; the commands above find it there. An orchestrator that is
in group 10003, which the web process is in too, shares the socket with it as mode 0660.
`FOOTFALL_RUNTIME=runc` starts containers without gVisor, for development on a machine that
lacks it, and every command then prints a warning. `FOOTFALL_DISK_BUDGET_MIB` is the most
disk, in MiB, that the runner lets one run use, counting every copy of its app.
`FOOTFALL_RUN_LIFETIME_MINUTES` is the longest a run may last before the runner stops it,
whether or not its caller is still there. `FOOTFALL_RUN_COST_CEILING_USD`, which
`--cost-ceiling` overrides, is the most a run may spend on model calls, in dollars from 0.01
to 1000: once its personas together reach it, none starts another turn. The tested
repository cannot raise it. `FOOTFALL_DATABASE` is the run database, which only the
orchestrator opens and migrates, `FOOTFALL_KEYS` the folder of the GitHub App's private key,
client secret and webhook secret, which only the orchestrator reads, and `FOOTFALL_RESULTS` the
folder each run's screenshots and exports are written to, which `--out` copies from.
`FOOTFALL_WEB_DATABASE` is the web process's own database, which only it opens, and which
`footfall setup-code` writes a code's hash to.
Each database file has mode 0600 and must be a regular file of the user that opens it.
`FOOTFALL_PROXY_CONNECTIONS_PER_RUN` is the most connections one run may hold open through the
egress proxy at once; the proxy refuses the next with a 503, so that one run cannot starve the
others. The orchestrator reads the next five when it starts. `FOOTFALL_MAX_PERSONAS_PER_RUN` is
the most personas one run may have, at most 32, the most the browsers are sized for, and
`FOOTFALL_MAX_PERSONAS_AT_ONCE` the most that may run at once across every run; a full run takes
one of those for each persona and a quick run one. `FOOTFALL_MAX_QUEUED_RUNS` is the most runs
that may wait in the queue. `FOOTFALL_DAILY_SPEND_USD` is the most every run together may spend
on model calls in a UTC day: once it is reached, every persona stops at its next turn, and a
full run fails at its start, while quick runs still go. `FOOTFALL_RETENTION_DAYS` is how long a
run is kept, with its results, after it ends. `FOOTFALL_RUNS` must belong to root and be
writable by root alone, as must every folder above it, or the runner will not start. The runner
sees the folders above it only as its own container shows them, so on the host, where Docker
finds the folder, each folder above it must be root's alone too. `FOOTFALL_BROWSERS_IMAGE`,
`FOOTFALL_PYTHON_IMAGE` and `FOOTFALL_NODE_IMAGE` name the images the runner starts for a run's
browsers and for an app on Python or on Node. Each is a Docker image reference: lower-case path
components, a repository name of at most 255 characters, an optional `:tag`, an optional
`@sha256:` digest, and no registry port. The runner will not start on a value that is not one.
`FOOTFALL_DOMAIN` is the domain your server answers on, and it must resolve to the server
itself. `FOOTFALL_SERVER_ADDRESSES` is a comma-separated list of your server's own IP addresses.
The egress proxy refuses a host that resolves to an address in `FOOTFALL_SERVER_ADDRESSES` or to
any address that `FOOTFALL_DOMAIN` resolved to when the proxy started. It will not start if the
domain does not resolve."""

import argparse
import asyncio
import logging
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, TextIO

from django.db import Error as DatabaseError
from django.db import connections

import footfall.hosts
from footfall import db
from footfall.actions import no_legacy_commands
from footfall.commands import (
    ALL_FILES_WARNING,
    COMMANDS,
    ids,
    printable,
    say,
    until_stopped,
)
from footfall.hosts import HostError, IPAddress, own_addresses, parse_addresses, validate_host_name
from footfall.orchestrator.run import PROXY_PORT, RUNC_WARNING, DatabaseOpenError
from footfall.orchestrator.server import run_service
from footfall.orchestrator.settings import LimitsError
from footfall.peers import ORCHESTRATOR_SOCKET_DEFAULT, ORCHESTRATOR_UID, shared_group
from footfall.proxy.control import ProxyControlClient, serve_control
from footfall.proxy.policy import Policy
from footfall.proxy.server import ProxyServer
from footfall.runner.client import RunnerClient
from footfall.runner.engine import DockerEngine
from footfall.runner.server import serve
from footfall.runner.service import RunnerService, RunnerSetupError
from footfall.runs.models import RUN_ID_PATTERN
from footfall.settings import WEB_DATABASE_DEFAULT
from footfall.spend import MOST_DOLLARS, is_cost_ceiling
from footfall.tester.model import DEFAULT_MODEL
from footfall.tester.report import strip_invisible

__all__ = [
    "ALL_FILES_WARNING",
    "RUNC_WARNING",
    "Settings",
    "main",
    "run_orchestrator",
    "run_proxy",
    "run_runner",
]

RUNTIMES: Final = ("runsc", "runc")
# The images the runner starts, as `docker build` tags them for development.
RUNTIME_IMAGES: Final = {"python3.13": "footfall-python3.13:dev", "node26": "footfall-node26:dev"}
BROWSERS_IMAGE: Final = "footfall-browsers:dev"
DEFAULT_OUT: Final = Path("footfall-results")
# Docker's reference grammar, without a registry port: path components, a tag, a digest.
_IMAGE_COMPONENT: Final = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
_IMAGE: Final = re.compile(
    rf"{_IMAGE_COMPONENT}(?:/{_IMAGE_COMPONENT})*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(?:@sha256:[0-9a-f]{64})?"
)
_MOST_REPOSITORY: Final = 255  # Docker's limit on a repository name, before any tag or digest
_CONTAINER_NAME: Final = re.compile(r"[a-z0-9][a-z0-9.-]{0,62}")
_MIB: Final = 1024**2
_MOST_MIB: Final = 16 * 1024**2  # 16 TiB, far beyond any disk a run could have
_MOST_MINUTES: Final = 7 * 24 * 60  # a week, far beyond any run's own limits
_MOST_CONNECTIONS: Final = 65_536  # far beyond the proxy's own limit on all runs together
_DOLLARS: Final = re.compile(r"[0-9]{1,4}(\.[0-9]{1,2})?")
_STOPPED: Final = 130  # the exit code when a command is stopped by a signal

_DEFAULTS: Final = {
    "FOOTFALL_ORCHESTRATOR_SOCKET": ORCHESTRATOR_SOCKET_DEFAULT,
    "FOOTFALL_RUNNER_SOCKET": "/run/footfall/runner.sock",
    # A folder of its own, which only the proxy and the runner mount.
    "FOOTFALL_PROXY_CONTROL": "/run/footfall-proxy/proxy.sock",
    "FOOTFALL_WORKSPACES": "/var/lib/footfall/workspaces",
    "FOOTFALL_RUNS": "/var/lib/footfall-runs",
    "FOOTFALL_RUNTIME": "runsc",
    "FOOTFALL_PROXY_CONTAINER": "footfall-proxy",
    "FOOTFALL_ORCHESTRATOR_CONTAINER": "footfall-orchestrator",
    "FOOTFALL_BROWSERS_IMAGE": BROWSERS_IMAGE,
    "FOOTFALL_PYTHON_IMAGE": RUNTIME_IMAGES["python3.13"],
    "FOOTFALL_NODE_IMAGE": RUNTIME_IMAGES["node26"],
    "FOOTFALL_DISK_BUDGET_MIB": "8192",
    # A persona stops by its own limits within about an hour of the run's start, install and
    # seed included (docs/design.md, Limits and spend), so this is margin, not a limit on work.
    "FOOTFALL_RUN_LIFETIME_MINUTES": "90",
    # The design's worst case for a run of the default personas: twelve at $1 each.
    "FOOTFALL_RUN_COST_CEILING_USD": "12",
    "FOOTFALL_PROXY_CONNECTIONS_PER_RUN": "256",
    "FOOTFALL_DATABASE": "/var/lib/footfall/footfall.sqlite3",
    "FOOTFALL_RESULTS": "/var/lib/footfall/results",
    # The GitHub App's private key, client secret and webhook secret, which only the
    # orchestrator reads.
    "FOOTFALL_KEYS": "/var/lib/footfall/data/keys",
    # A folder of its own, which only the web process mounts.
    "FOOTFALL_WEB_DATABASE": WEB_DATABASE_DEFAULT,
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
    web_database: Path
    keys: Path
    browsers_image: str = BROWSERS_IMAGE
    python_image: str = RUNTIME_IMAGES["python3.13"]
    node_image: str = RUNTIME_IMAGES["node26"]
    domain: str | None = None
    server_addresses: frozenset[IPAddress] = frozenset()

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

        def image(name: str) -> str:
            # Set but empty is an error too: what the runner starts is never a guess.
            value = env[name] if name in env else _DEFAULTS[name]
            if (
                not _IMAGE.fullmatch(value)
                or len(value.split("@")[0].split(":")[0]) > _MOST_REPOSITORY
            ):
                raise SettingsError(
                    f"{name} must be a Docker image reference such as "
                    f"ghcr.io/owner/name:tag, not {value!r}"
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

        def domain() -> str | None:
            value = env.get("FOOTFALL_DOMAIN")
            if not value:
                return None
            try:
                return validate_host_name(value)
            except HostError:
                raise SettingsError(
                    f"FOOTFALL_DOMAIN must be a domain name, not {value!r}"
                ) from None

        def addresses() -> frozenset[IPAddress]:
            value = env.get("FOOTFALL_SERVER_ADDRESSES", "")
            try:
                return parse_addresses(value)
            except HostError as error:
                raise SettingsError(
                    f"FOOTFALL_SERVER_ADDRESSES must be IP addresses separated by commas, "
                    f"not {value!r}: {error}"
                ) from None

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
            web_database=path("FOOTFALL_WEB_DATABASE"),
            keys=path("FOOTFALL_KEYS"),
            browsers_image=image("FOOTFALL_BROWSERS_IMAGE"),
            python_image=image("FOOTFALL_PYTHON_IMAGE"),
            node_image=image("FOOTFALL_NODE_IMAGE"),
            domain=domain(),
            server_addresses=addresses(),
        )


# ---------------------------------------------------------------- the services


async def run_runner(settings: Settings) -> None:
    """Remove what an earlier runner left, then serve the runner on its socket until stopped.

    The socket's mode is 0660 and its group is the runner's own, so a runner started as
    "0:10001" can be reached by the orchestrator's user, 10001, and by nobody else. The runner
    answers that user alone.
    """
    service = RunnerService(
        DockerEngine(),
        ProxyControlClient(settings.proxy_control),
        workspaces=settings.workspaces,
        runs=settings.runs,
        images={"python3.13": settings.python_image, "node26": settings.node_image},
        browsers_image=settings.browsers_image,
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
        "the runner is serving %s for group %d and answers only user %d",
        settings.runner_socket,
        group,
        ORCHESTRATOR_UID,
    )
    await serve(service, settings.runner_socket, group=group, allowed_uid=ORCHESTRATOR_UID)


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
        keys=settings.keys,
        socket_group=shared_group(),
    )


async def run_proxy(settings: Settings, *, port: int = PROXY_PORT, allowed_uid: int = 0) -> None:
    """Serve the egress proxy's control socket until stopped.

    The proxy listens on no interface of its own: the runner tells it, over the control
    socket, its address on each run's network, and it listens there on `port` for that run.
    The control socket answers only `allowed_uid`, root, which is the runner's user.
    """
    own = await own_addresses(
        settings.domain, settings.server_addresses, resolver=footfall.hosts.system_resolver
    )
    logging.getLogger(__name__).info("the proxy refuses %d addresses as the server's own", len(own))
    proxy = ProxyServer(
        Policy(), port=port, max_per_run=settings.proxy_connections_per_run, own=own
    )
    try:
        await serve_control(proxy, settings.proxy_control, allowed_uid=allowed_uid)
    finally:
        await proxy.close()


def _proxy(settings: Settings) -> int:
    try:
        until_stopped(run_proxy(settings))
    except HostError as error:
        print(f"footfall proxy: {error}", file=sys.stderr)
        return 2
    return 0


MIN_SECRET_KEY_LENGTH = 50
MIN_SECRET_KEY_DISTINCT = 5


def _web(settings: Settings) -> int:
    """Make and migrate the web process's own database, delete the sessions past their end,
    then serve the web process. The secret key is read here and checked, never printed."""
    if settings.domain is None:
        print(
            "footfall web: FOOTFALL_DOMAIN must be set to the domain Caddy serves", file=sys.stderr
        )
        return 2
    key = os.environ.get("FOOTFALL_SECRET_KEY", "")
    if len(key) < MIN_SECRET_KEY_LENGTH or len(set(key)) < MIN_SECRET_KEY_DISTINCT:
        # Django's own rule for a deployment's key.
        # The numbers are written out, and a test keeps them equal to the constants.
        print(
            "footfall web: FOOTFALL_SECRET_KEY must be set, to at least 50 characters "
            "with at least 5 different ones",
            file=sys.stderr,
        )
        return 2
    try:
        db.setup(settings.web_database, "web")
        from footfall.web.sessions import end_expired_sessions  # needs Django set up

        end_expired_sessions()
    except DatabaseError as error:
        # The class alone: the database's message can quote a path.
        print(
            "footfall web: could not make the web database, which FOOTFALL_WEB_DATABASE names "
            f"({type(error).__name__})",
            file=sys.stderr,
        )
        return 1
    finally:
        # The server's event loop runs in this thread, where Django closes no connection. The
        # requests open their own, in a thread of their own.
        connections.close_all()
    # Imported here so that no other command loads Uvicorn.
    import uvicorn

    from footfall.web.server import log_paths_only, web_config

    log_paths_only()  # before Uvicorn logs a request, whose query can hold a code
    asyncio.run(uvicorn.Server(web_config()).serve())
    return 0


def _orchestrator(settings: Settings) -> int:
    tell = say("orchestrator")
    try:
        until_stopped(run_orchestrator(settings))
    except DatabaseOpenError as error:
        # The class alone: the database's message can quote a path.
        cause = type(error.__cause__).__name__
        tell(f"could not open the run database, which FOOTFALL_DATABASE names ({cause})")
        return 1
    except DatabaseError as error:
        tell(f"the run database, which FOOTFALL_DATABASE names, failed ({type(error).__name__})")
        return 1
    except LimitsError as error:
        tell(printable(error))
        return 2
    except OSError as error:
        tell(printable(error))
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
        type=ids,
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
    commands.add_parser("setup-code", help="print a one-time setup code for the first-run page")
    commands.add_parser("doctor", help="check the sandbox, with a test run of a small probe app")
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
    commands.add_parser("web", help="serve the web process, which Caddy passes requests to")
    return parser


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
        if args.command in COMMANDS:
            return COMMANDS[args.command](args, settings)
        if args.command == "orchestrator":
            return _orchestrator(settings)
        if args.command == "proxy":
            return _proxy(settings)
        if args.command == "web":
            return _web(settings)
        until_stopped(run_runner(settings))
    except (KeyboardInterrupt, asyncio.CancelledError):
        return _STOPPED
    except RunnerSetupError as error:
        print(f"footfall runner: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
