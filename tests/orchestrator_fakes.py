"""An orchestrator served in the test's own process, and a stand-in for `execute`.

`serving` serves an `Orchestrator` on a socket in a short temporary folder, since a Unix
socket's path has a small limit, and its queue too unless the test says not to.
`ServedInThread` does the same in a thread of its own, for a test that calls `main`, which
runs its own event loop.
"""

import asyncio
import contextlib
import http.server
import shutil
import tempfile
import threading
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from asgiref.sync import sync_to_async
from django.db import connections
from django.utils import timezone

from footfall.accounts import Accounts
from footfall.hosts import Hosts, Resolver
from footfall.orchestrator.checks import Deliveries
from footfall.orchestrator.client import OrchestratorClient
from footfall.orchestrator.client_documents import Exchange
from footfall.orchestrator.doctor import Check
from footfall.orchestrator.run import CANCELLED
from footfall.orchestrator.server import Orchestrator, serve
from footfall.orchestrator.settings import Limits
from footfall.runs.models import Run
from footfall.spend import DaySpend
from tests.folders import two_pages

LIMITS = Limits(
    personas_per_run=12,
    personas_at_once=12,
    queued_runs=20,
    day_ceiling_usd=50.0,
    retention_days=14,
)
SCRIPTS = Path(__file__).parent / "fixtures" / "scripts"
FINISHES = f"fake:{SCRIPTS / 'finishes.json'}"


def run_id(n: int) -> str:
    """A run id that no other test's can coincide with."""
    return "r_" + "orchestratortestsabcdefg"[:24] + "234567"[n % 6] + "abcdefghij"[n // 6]


def workspace_for(workspaces: Path, run: str, tmp_path: Path) -> Path:
    """A workspace for `run` holding the two-page app, as the command line copies it."""
    source = two_pages(tmp_path / f"source-{run}")
    workspace = workspaces / run
    workspace.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, workspace)
    return workspace


def start_fields(run: str, **changes: Any) -> dict[str, Any]:
    """A `start` request's fields that the orchestrator takes, with `changes` made."""
    fields: dict[str, Any] = {
        "run_id": run,
        "source": "/checkouts/two-pages",
        "mode": "full",
        "personas": ["low-vision", "skims"],
        "brief": "default",
        "focus": "the second page",
        "model": FINISHES,
        "cost_ceiling_usd": 7.5,
    }
    fields.update(changes)
    return fields


async def set_state(run: str, state: str, reason: str = "") -> None:
    await Run.objects.filter(id=run).aupdate(state=state, reason=reason)


class FakeExecute:
    """Stands in for `execute`. Each run it is given is marked running, then waits until the
    test releases it, when it is marked finished after `write` has saved its rows, or until it
    is cancelled, when it is marked cancelled, as `execute` records them."""

    def __init__(
        self,
        write: Callable[[str], Awaitable[None]] | None = None,
        fail: BaseException | None = None,
    ) -> None:
        self.started: list[str] = []
        self.events: dict[str, asyncio.Event] = {}
        self.ended: list[str] = []
        self.stopped: list[str] = []  # cancelled themselves, as when the service stops
        self.release = asyncio.Event()
        self.write = write
        self.fail = fail

    async def __call__(self, run: str, cancelled: asyncio.Event) -> None:
        self.started.append(run)
        self.events[run] = cancelled
        await Run.objects.filter(id=run).aupdate(state="running", started_at=timezone.now())
        if self.fail is not None:
            raise self.fail
        waits = [asyncio.create_task(cancelled.wait()), asyncio.create_task(self.release.wait())]
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            self.stopped.append(run)
            raise
        finally:
            for wait in waits:
                wait.cancel()
            await asyncio.gather(*waits, return_exceptions=True)
        if cancelled.is_set():
            state, reason = "cancelled", CANCELLED
        else:
            if self.write is not None:
                await self.write(run)
            state, reason = "finished", ""
        await Run.objects.filter(id=run).aupdate(
            state=state, reason=reason, finished_at=timezone.now()
        )
        self.ended.append(run)


@dataclass
class Live:
    orchestrator: Orchestrator
    client: OrchestratorClient
    socket: Path


async def wait_for_socket(path: Path, task: asyncio.Task[Any]) -> None:
    for _ in range(500):
        if path.exists() or task.done():
            break
        await asyncio.sleep(0.01)
    if task.done():
        task.result()


async def _resolves_nothing(host: str, port: int) -> list[str]:
    raise OSError("tests resolve no names")


@contextlib.asynccontextmanager
async def serving(
    workspaces: Path,
    execute: Callable[[str, asyncio.Event], Awaitable[None]],
    *,
    limits: Limits = LIMITS,
    serve_queue: bool = True,
    socket: Path | None = None,
    callers: Mapping[int, frozenset[str]] | None = None,
    has_key: Callable[[], bool] = lambda: True,
    doctor: Callable[[], Awaitable[list[Check]]] | None = None,
    accounts: Accounts | None = None,
    deliveries: Deliveries | None = None,
    day: DaySpend | None = None,
    keys: Path | None = None,
    clock: Callable[[], datetime] | None = None,
    environ: Mapping[str, str] | None = None,
    disk_budget: int | None = None,
    disk_free: Callable[[Path], int] | None = None,
    results: Path | None = None,
    monotonic: Callable[[], float] | None = None,
    resolver: Resolver | None = None,
    exchange: Exchange | None = None,
) -> AsyncIterator[Live]:
    """An orchestrator on a socket of its own, at `socket` or in a temporary folder, its queue
    served unless `serve_queue` is false, so that every run it takes stays queued. `callers` is
    who may ask for what; the default is the server's own. `has_key` says whether the
    orchestrator has an API key; the default has one. `results` is the folder of the runs'
    results that it reads screenshots from."""
    options: dict[str, Any] = {} if doctor is None else {"doctor": doctor}
    options["accounts"] = accounts
    options["deliveries"] = deliveries
    options["day"] = day
    options["keys"] = keys
    options["clock"] = clock
    # No environment unless a test gives one, so that no key of the laptop's reaches a test.
    options["environ"] = {} if environ is None else environ
    if disk_budget is not None:
        options["disk_budget"] = disk_budget
    # Plenty of disk unless a test says otherwise, so that no test depends on the host's.
    options["disk_free"] = (lambda _: 1 << 60) if disk_free is None else disk_free
    if results is not None:
        options["results"] = results
    if monotonic is not None:
        options["monotonic"] = monotonic
    # No name resolves unless a test gives a resolver, so that no test reaches the internet.
    options["resolver"] = _resolves_nothing if resolver is None else resolver
    if exchange is not None:
        options["exchange"] = exchange
    orchestrator = Orchestrator(
        limits, workspaces=workspaces, execute=execute, has_key=has_key, **options
    )
    with tempfile.TemporaryDirectory(prefix="ff") as directory:
        path = socket or Path(directory) / "o.sock"
        tasks = [asyncio.create_task(serve(orchestrator, path, callers=callers))]
        if serve_queue:
            tasks.append(asyncio.create_task(orchestrator.queue.serve()))
        try:
            await wait_for_socket(path, tasks[0])
            yield Live(orchestrator, OrchestratorClient(path), path)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class ServedInThread:
    """An orchestrator served on its own event loop in a thread of its own, for a test that
    calls `main`, which runs an event loop of its own in the test's thread. The async ORM's
    connection is closed before and after, so that it opens the test's own database."""

    def __init__(
        self,
        workspaces: Path,
        execute: Callable[[str, asyncio.Event], Awaitable[None]],
        *,
        limits: Limits = LIMITS,
        has_key: Callable[[], bool] = lambda: True,
        accounts: Accounts | None = None,
    ) -> None:
        self.workspaces = workspaces
        self.execute = execute
        self.limits = limits
        self.has_key = has_key
        self.accounts = accounts
        self.directory = Path(tempfile.mkdtemp(prefix="ff"))
        self.socket = self.directory / "o.sock"
        self.orchestrator: Orchestrator | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        await sync_to_async(connections.close_all)()
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        try:
            async with serving(
                self.workspaces,
                self.execute,
                limits=self.limits,
                socket=self.socket,
                has_key=self.has_key,
                accounts=self.accounts,
            ) as live:
                self.orchestrator = live.orchestrator
                self._ready.set()
                await self._stop.wait()
        finally:
            self._ready.set()
            await sync_to_async(connections.close_all)()

    def call(self, work: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
        """Run `work` on the orchestrator's loop and return what it returns."""
        assert self._loop is not None
        return asyncio.run_coroutine_threadsafe(work(), self._loop).result(timeout=30)

    def soon(self, work: Callable[[], object]) -> None:
        """Call `work` on the orchestrator's loop, as an event's `set` must be."""
        assert self._loop is not None
        self._loop.call_soon_threadsafe(work)

    def __enter__(self) -> "ServedInThread":
        self._thread.start()
        self._ready.wait(timeout=30)
        assert self.orchestrator is not None, "the orchestrator did not start"
        return self

    def __exit__(self, *exc: object) -> None:
        if self._loop is not None and self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout=30)
        shutil.rmtree(self.directory, ignore_errors=True)


@contextlib.contextmanager
def served_in_thread(
    workspaces: Path,
    execute: Callable[[str, asyncio.Event], Awaitable[None]],
    *,
    limits: Limits = LIMITS,
    has_key: Callable[[], bool] = lambda: True,
    accounts: Accounts | None = None,
) -> Iterator[ServedInThread]:
    with ServedInThread(
        workspaces, execute, limits=limits, has_key=has_key, accounts=accounts
    ) as served:
        yield served


class RecordingRunner:
    """A runner that records each call's arguments and answers with a fake address and endpoint.

    `runtime` is what `prepare` returns. `fail` maps a call's name to the error it raises, after
    it is recorded. `address` is what `start_app` gives, which a test points at a loopback
    server. `workspace_files` is what the workspace held when `prepare` was called.
    `hosts_answer` is what `hosts` gives: by default an empty record.
    """

    def __init__(self, address: str = "127.0.0.1:9", runtime: str | None = "runsc") -> None:
        self.address = address
        self.runtime = runtime
        self.hosts_answer: Hosts | None = Hosts(reached=[], refused=[], more_refused=0)
        self.fail: dict[str, Exception] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.workspace_files: dict[str, int] = {}

    def _record(self, name: str, **arguments: Any) -> None:
        self.calls.append((name, arguments))
        if name in self.fail:
            raise self.fail[name]

    def called(self, name: str) -> list[dict[str, Any]]:
        return [arguments for call, arguments in self.calls if call == name]

    async def prepare(
        self,
        run_id: str,
        workspace: Path,
        runtime: str,
        install: str | None,
        seed: str | None,
        egress: Sequence[str],
        env: Mapping[str, str],
    ) -> str | None:
        self.workspace_files = {p.name: p.stat().st_mode & 0o777 for p in workspace.iterdir()}
        self._record(
            "prepare",
            run_id=run_id,
            workspace=workspace,
            runtime=runtime,
            install=install,
            seed=seed,
            egress=list(egress),
            env=dict(env),
        )
        return self.runtime

    async def start_app(
        self, run_id: str, copy: str, start: str, port: int, egress: Sequence[str]
    ) -> str:
        self._record(
            "start_app", run_id=run_id, copy=copy, start=start, port=port, egress=list(egress)
        )
        return self.address

    async def start_browsers(self, run_id: str, assets: Sequence[str], personas: int) -> str:
        self._record("start_browsers", run_id=run_id, assets=list(assets), personas=personas)
        return "ws://127.0.0.1:9/secret"

    async def logs(self, run_id: str, copy: str) -> str:
        self._record("logs", run_id=run_id, copy=copy)
        return ""

    async def stop(self, run_id: str) -> None:
        self._record("stop", run_id=run_id)

    async def hosts(self, run_id: str) -> Hosts | None:
        self._record("hosts", run_id=run_id)
        return self.hosts_answer


@contextlib.contextmanager
def json_server(body: Callable[[], bytes]) -> Iterator[str]:
    """A server on 127.0.0.1 that answers every GET with `body()`, as 200 JSON. Yields its
    "host:port"."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            data = body()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
