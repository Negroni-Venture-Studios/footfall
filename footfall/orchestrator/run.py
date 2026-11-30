"""A run, from its row in the run database to its results, and `footfall test`, which makes one.

The orchestrator holds the Anthropic key and drives the browsers; the runner, over its socket,
holds Docker. Nothing here starts a container or opens the Docker socket (AGENTS.md rule 1).
`execute` reads a run's row and its workspace, the copy of the folder under test that
`footfall.workspace` made, and asks the runner to prepare the app, to start one copy of it for
the scripted checks and, in a full run, one for each persona, then one browser container, and
to stop it all at the end, whatever happened in between. The row says which stage the run is
in as it goes: preparing, checking, running, merging, and then finished, failed or cancelled.
A quick run goes from checking to finished.

When the manifest has a `[login]` section, the run makes a throwaway username and password.
The password reaches a container only through the seed step's environment (AGENTS.md rule 3).
Footfall signs in each browser context of the scripted checks, and each persona when the
brief starts signed in. Either way the tester is given the account in its first message, and
every executor redacts the password from the trace and the report wherever it appears whole,
once characters that show nothing are taken out, and whatever whitespace stands where it has
whitespace. Otherwise the match is exact: the password typed in two parts, or written in
another case, reversed, encoded or with other characters between its own, is not found, and
stays. Every text saved in the run database is redacted the same way once more first. No log
line and no printed table holds the tester's text at all. A screenshot can still show the
password, if the app displays what was typed in plain text. Hiding it better, in text as in
screenshots, is left to issue #7.

The scripted checks run first, in one browser context for each persona in turn, against a copy
of the app of their own. Each persona then runs in its own browser context, and a persona that
fails, whatever the reason, ends alone: its context is closed and the others carry on. Each
one's report is written as it ends, and the run's summary once all have and the merge has
grouped their findings.
"""

import asyncio
import contextlib
import functools
import json
import logging
import os
import secrets
import shutil
import stat
import sys
import time
import traceback
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, Protocol, TextIO, cast
from urllib.parse import quote as url_quote

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone
from playwright.async_api import Browser, BrowserContext, async_playwright
from playwright.async_api import Error as PlaywrightError

# Importing footfall.db configures Django, which the models need before they are imported.
from footfall import db
from footfall.actions import MaskError, mask
from footfall.browsers import (
    BrowserConnectError,
    SignInError,
    connect_run_server,
    open_context,
    sign_in,
)
from footfall.checks import CHECKS_COPY
from footfall.checks.scripted import PAGE_TIMEOUT, check_pages, merge_identical
from footfall.manifest import (
    Brief,
    Manifest,
    ManifestError,
    load_brief,
    load_manifest,
    require_listed,
)
from footfall.merge import AnthropicMergeClient, FakeMergeClient, MergeClient, Merged, merge
from footfall.personas import Device, Persona, PersonaError, load_devices, load_personas, select
from footfall.runner.service import RunnerError
from footfall.runs.models import Charge, FindingGroup, Run, RunPersona, new_run_id
from footfall.runs.models import Finding as FindingRow
from footfall.runs.models import Step as StepRow
from footfall.spend import DaySpend, ModelCharge, RunSpend, is_amount
from footfall.tester import loop as tester_loop
from footfall.tester.folder import FOLDER_MODE, Folder
from footfall.tester.guard import Guard
from footfall.tester.loop import Budget, run_persona
from footfall.tester.model import ModelSpecError, make_client, model_from_spec
from footfall.tester.report import (
    CAPS,
    OBSERVATIONS,
    PAGE_CAP,
    Finding,
    GoalReached,
    PersonaReport,
    Severity,
    Status,
    clean_text,
    strip_invisible,
)
from footfall.tester.tools import REDACTED, Executor, Redactor
from footfall.tester.trace import Step, Trace
from footfall.workspace import (
    NOT_A_FOLDER,
    SEARCH,
    Identity,
    LocalRunError,
    OutputError,
    copy_folder,
    list_files,
    name_untracked,
    refuse_a_link_into,
    shown,
    worktree_top,
)

__all__ = [
    "APP_OUTPUT",
    "CANCELLED",
    "DEFAULT_PROXY_CONTAINER",
    "DEFAULT_WORKSPACES",
    "FAILED_FIRST",
    "PROXY_PORT",
    "RESULTS",
    "RUNC_WARNING",
    "NotReadyError",
    "Runner",
    "SaveError",
    "execute",
    "format_table",
    "new_run_id",
    "results_of",
    "test_folder",
    "wait_ready",
]

LOG = logging.getLogger(__name__)

# Each run's screenshots and exports are in RESULTS / run_id.
RESULTS: Final = Path(os.environ.get("FOOTFALL_RESULTS") or "/var/lib/footfall/results")
DEFAULT_DATABASE: Final = Path("/var/lib/footfall/footfall.sqlite3")
DEFAULT_WORKSPACES: Final = Path("/var/lib/footfall/workspaces")
DEFAULT_PROXY_CONTAINER: Final = "footfall-proxy"
PROXY_PORT: Final = 3128
READY_POLL: Final = 0.25  # seconds between two tries of the ready path
READY_TRY: Final = 2.0  # seconds one try may take
GOTO_TIMEOUT_MS: Final = 30_000
LOG_TAIL_CAP: Final = 20_000
# Playwright's client keeps no timer for the timeouts it passes to the browser, so every wait
# on the run's browser container is bounded here too. Read when used, so that a test can
# shorten them.
CLOSE_TIMEOUT = 10.0  # seconds for a persona's context to close, after which it is abandoned
# The most a run may spend on model calls unless the operator says otherwise: the design's
# worst case for the default personas, twelve at the default ceiling of $1 each.
RUN_COST_CEILING_USD: Final = 12.0
# Seconds a persona may take beyond what its model calls may: setting up its context and
# signing in, which take at most about two and a quarter minutes by their own timeouts, and
# the browser's part of the turns that run past the time limit, about a minute each.
BROWSER_ALLOWANCE = 600.0
# What a run's reason puts between why it failed and the app's last output.
APP_OUTPUT: Final = "The app's last output:"
CANCELLED: Final = "the run was cancelled"
# The reason of a persona that had not ended when its run failed.
FAILED_FIRST: Final = "the run failed before this persona ended"

type ConnectBrowser = Callable[[str, str], Awaitable[Browser]]


RUNC_WARNING: Final = (
    "footfall: warning: FOOTFALL_RUNTIME=runc starts containers without gVisor, so code "
    "under test runs on the host's own kernel. Use it for development only, never on a server."
)


class Runner(Protocol):
    """What a run needs from the runner; `RunnerClient` is the real one. `prepare` returns the
    runtime the run's containers start under, as the runner says, or None."""

    async def prepare(
        self,
        run_id: str,
        workspace: Path,
        runtime: str,
        install: str | None,
        seed: str | None,
        egress: Sequence[str],
        env: Mapping[str, str],
    ) -> str | None: ...

    async def start_app(
        self, run_id: str, copy: str, start: str, port: int, egress: Sequence[str]
    ) -> str: ...

    async def start_browsers(self, run_id: str, assets: Sequence[str]) -> str: ...

    async def logs(self, run_id: str, copy: str) -> str: ...

    async def stop(self, run_id: str) -> None: ...


class NotReadyError(LocalRunError):
    """An app copy did not answer its ready path in time."""


class SaveError(Exception):
    """A row of the run could not be saved in the run database."""


async def _answers(host: str, port: int, request: bytes) -> bool:
    """Whether one GET of the ready path gets a 2xx or 3xx answer within `READY_TRY`."""
    try:
        async with asyncio.timeout(READY_TRY):
            reader, writer = await asyncio.open_connection(host, port)
            try:
                writer.write(request)
                await writer.drain()
                status_line = await reader.readline()
            finally:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()
    except (OSError, TimeoutError, ValueError):
        return False  # ValueError: a line longer than the reader's limit
    parts = status_line.split()
    return len(parts) >= 2 and parts[0].startswith(b"HTTP/") and parts[1][:1] in (b"2", b"3")


async def wait_ready(address: str, path: str, timeout: float) -> None:
    """Poll `http://<address><path>` until it answers with a 2xx or 3xx status.

    `address` is the "host:port" the runner gave. Raises TimeoutError after `timeout`
    seconds. Redirects are not followed: an answer is enough to show the app is up.
    """
    host, _, port = address.rpartition(":")
    target = url_quote(path, safe="/?&=%:@!$'()*+,;~-._")
    request = (
        f"GET {target} HTTP/1.1\r\nHost: {address}\r\nUser-Agent: footfall\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    async with asyncio.timeout(timeout):
        while not await _answers(host, int(port), request):
            await asyncio.sleep(READY_POLL)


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


def _failed(
    persona: Persona, device: Device, reason: str, started: float, cost_usd: float
) -> PersonaReport:
    return PersonaReport(
        persona=persona.id,
        device=device.name,
        status="failed",
        reason=reason,
        score=None,
        goal_reached=None,
        summary="",
        findings=[],
        actions=0,
        cost_usd=cost_usd,
        seconds=time.monotonic() - started,
    )


def _write_json(folder: Folder, name: str, data: object, password: str | None) -> None:
    """Write `data` as JSON to the new file `name` in `folder`, with the password taken out
    once more in case anything held it. The file is made exclusively, which never follows a
    link, even one to nothing: a name already there, link or not, raises FileExistsError. It
    is the operator's alone, mode 0o600."""
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if password:
        text = text.replace(password, REDACTED)
    folder.write(name, text.encode("utf-8"))


# ---------------------------------------------------------------- saving rows


class _Saver:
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


class _SavingTrace(Trace):
    """A persona's trace that hands each step, as it writes it, to be saved as a row."""

    def __init__(self, path: Path, folder: Folder, saved: Callable[[Step], None]) -> None:
        super().__init__(path, folder)
        self._saved = saved

    def append(self, step: Step) -> None:
        super().append(step)
        self._saved(step)


def _save_step(persona: int, fields: dict[str, Any]) -> None:
    StepRow.objects.create(persona_id=persona, **fields)


def _save_charge(charge: ModelCharge) -> None:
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


def _save_findings(run_id: str, findings: Sequence[Finding], first: int) -> list[int]:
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
class _Group:
    title: str
    kind: str
    severity: str
    findings: list[int]  # the ids of the findings' rows


def _save_groups(run_id: str, groups: Sequence[_Group]) -> None:
    with transaction.atomic():
        for group in groups:
            row = FindingGroup.objects.create(
                run_id=run_id, title=group.title, kind=group.kind, severity=group.severity
            )
            FindingRow.objects.filter(run_id=run_id, pk__in=group.findings).update(group=row)


def _scrubbed(value: Any, redactor: Redactor) -> Any:
    """`value` with every secret replaced, through lists and objects, keys included."""
    if isinstance(value, str):
        return redactor(value)
    if isinstance(value, list):
        return [_scrubbed(item, redactor) for item in value]
    if isinstance(value, dict):
        return {_scrubbed(k, redactor): _scrubbed(v, redactor) for k, v in value.items()}
    return value


def _redacted(finding: Finding, redactor: Redactor) -> Finding:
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


async def _end_personas(row: Run, why: str) -> None:
    """Fail each persona of the run that had not ended when the run did."""
    await RunPersona.objects.filter(
        run=row, status__in=[RunPersona.Status.WAITING, RunPersona.Status.RUNNING]
    ).aupdate(status=RunPersona.Status.FAILED, reason=why)


# ---------------------------------------------------------------- one run


@dataclass(frozen=True)
class _App:
    """What a run tests: the manifest and the brief in its workspace, its personas and their
    devices, and the throwaway account when the app has its own sign-in."""

    manifest: Manifest
    brief: Brief
    devices: Mapping[str, Device]
    personas: list[Persona]
    account: tuple[str, str] | None


def _load(row: Run, workspace: Path) -> _App:
    manifest = load_manifest(workspace)
    brief = load_brief(workspace, manifest, row.brief)
    devices = load_devices()
    personas = select(load_personas(devices), list(row.persona_ids))
    account = None
    if manifest.login is not None:
        account = ("tester-" + secrets.token_urlsafe(6), secrets.token_urlsafe(24))
        mask(account[1])  # in a GitHub Actions job, before anything can print it
    return _App(manifest, brief, devices, personas, account)


def _run_folder(results: Path, run_id: str) -> Folder:
    """Make the run's own folder, `results / run_id`, for its owner alone, and open it. A
    name already there, a link included, raises FileExistsError."""
    results.mkdir(mode=FOLDER_MODE, parents=True, exist_ok=True)
    top = Folder.at(results)
    try:
        return top.make(run_id)
    finally:
        top.close()


class _Run:
    """One run's state, so that each stage, and each persona's part, can be written once."""

    def __init__(
        self,
        row: Run,
        app: _App,
        *,
        saver: _Saver,
        runner: Runner,
        day: DaySpend,
        connect: ConnectBrowser | None,
        merger: MergeClient | None,
        results: Path,
        workspace: Path,
        budget: Budget,
        proxy_url: str,
    ) -> None:
        self.row = row
        self.run_id = row.id
        self.quick = row.mode == Run.Mode.QUICK
        self.manifest = app.manifest
        self.brief = app.brief
        self.devices = app.devices
        self.personas = app.personas
        self.account = app.account
        self.password = app.account[1] if app.account else None
        self.redact = frozenset({self.password}) if self.password else frozenset[str]()
        self.redactor = Redactor(self.redact)
        self.saver = saver
        self.runner = runner
        self.connect = connect
        self.merger = merger
        self.workspace = workspace
        self.budget = budget
        self.proxy_url = proxy_url
        self.spend = RunSpend(
            float(row.cost_ceiling_usd), run_id=row.id, day=day, record=self._charged
        )
        self.descriptors: Mapping[str, Any] = {}
        self.records: dict[str, RunPersona] = {}
        # Each finding saved: its place in the run's order, the finding, and its row's id.
        self.found: list[tuple[int, Finding, int]] = []
        self.next_order = 0
        self.folder = _run_folder(results, row.id)

    def close(self) -> None:
        self.folder.close()

    def limit(self) -> float:
        """The most seconds one persona may take, from setting up its context to its report:
        the time limit, as far past it as the loop lets model calls run, and
        `BROWSER_ALLOWANCE`. With the default budget it is 3,060 s."""
        budget = self.budget
        return (
            budget.max_seconds
            + tester_loop.MIN_TURN
            + budget.grace_turns * tester_loop.TURN_FLOOR
            + BROWSER_ALLOWANCE
        )

    def checks_limit(self) -> float:
        """The most seconds the scripted checks on one persona's device may take: each page
        may take `PAGE_TIMEOUT` to load, to be measured and to be photographed, and setting up
        the context and signing in take `BROWSER_ALLOWANCE`."""
        return len(self.manifest.test.pages) * 3 * PAGE_TIMEOUT + BROWSER_ALLOWANCE

    def touch(self, device: Device) -> bool:
        return bool(self.descriptors[device.playwright].get("has_touch"))

    async def go(self, cancelled: asyncio.Event) -> tuple[Run.State, str]:
        """Run every stage, unless `cancelled` is set first, and return the state the run
        ends in and why. Raises only when it is itself cancelled."""
        work = asyncio.create_task(self.stages())
        stop = asyncio.create_task(cancelled.wait())
        try:
            await asyncio.wait({work, stop}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            # The stages end before anything else happens: none of them is still running
            # when the runner is asked to stop the run.
            for task in (work, stop):
                task.cancel()
            await asyncio.gather(work, stop, return_exceptions=True)
        if not work.cancelled() and work.exception() is None:
            return Run.State.FINISHED, ""
        # A stage stopped part way can end in an error of its own, not the cancellation.
        error = None if work.cancelled() else work.exception()
        if error is None or cancelled.is_set():
            return Run.State.CANCELLED, CANCELLED
        if not isinstance(error, Exception):
            raise error  # KeyboardInterrupt or SystemExit: recorded and raised by `execute`
        _log_failure(self.run_id, error)
        return Run.State.FAILED, _reason(error, self.password)

    async def stage(self, state: str) -> None:
        # A run that has lost a row fails here, before its next stage and what that costs.
        await self.saver.drain()
        self.row.state = state
        await self.row.asave(update_fields=["state"])

    async def stages(self) -> None:
        """Prepare the app, start its copies and the browsers, and run the scripted checks,
        then, in a full run, every persona and the merge. Write the summary at the end."""
        async with contextlib.AsyncExitStack() as stack:
            playwright = await stack.enter_async_context(async_playwright())
            self.descriptors = playwright.devices
            missing = [
                d.playwright for d in self.devices.values() if d.playwright not in self.descriptors
            ]
            if missing:
                raise PersonaError(f"Playwright has no device called {missing[0]!r}")
            connect = self.connect or functools.partial(connect_run_server, playwright)
            addresses = await self.prepare()
            browsers: dict[str, Browser] = {}
            stack.push_async_callback(_close_browsers, browsers)
            endpoint = await self.runner.start_browsers(self.run_id, self.manifest.browser.assets)
            for engine in sorted({self.devices[p.device].engine for p in self.personas}):
                browsers[engine] = await connect(engine, endpoint)

            await self.stage(Run.State.CHECKING)
            await self.save_findings(await self.checks(browsers, addresses[CHECKS_COPY]))
            reports: list[PersonaReport] = []
            if not self.quick:
                await self.stage(Run.State.RUNNING)
                reports = await self.run_personas(browsers, addresses)
                await self.stage(Run.State.MERGING)
                await self.merging()
            _write_json(self.folder, "summary.json", self.summary(reports), self.password)

    async def prepare(self) -> dict[str, str]:
        """Prepare the app, start its copies, and wait until each answers. Returns each copy's
        address, by its name."""
        app = self.manifest.app
        env: dict[str, str] = {}
        if self.account is not None:
            env = {"FOOTFALL_USERNAME": self.account[0], "FOOTFALL_PASSWORD": self.account[1]}
        LOG.info("preparing run %s", self.run_id)
        runtime = await self.runner.prepare(
            self.run_id, self.workspace, app.runtime, app.install, app.seed, app.egress, env
        )
        # The runner knows whether its containers start without gVisor, whatever this process's
        # own setting says; the command line has already warned when that says runc too.
        if runtime == "runc" and os.environ.get("FOOTFALL_RUNTIME") != "runc":
            print(RUNC_WARNING, file=sys.stderr)
        # A copy for each persona and one for the scripted checks, all started before any is
        # waited for.
        copies = [*([] if self.quick else [p.id for p in self.personas]), CHECKS_COPY]
        addresses: dict[str, str] = {}
        for copy in copies:
            addresses[copy] = await self.runner.start_app(
                self.run_id, copy, app.start, app.port, app.egress
            )
        # The first copy that is not ready ends the wait for the others.
        waits = [asyncio.create_task(_ready(self, c, a)) for c, a in addresses.items()]
        try:
            await asyncio.gather(*waits)
        finally:
            for wait in waits:
                wait.cancel()
            await asyncio.gather(*waits, return_exceptions=True)
        return addresses

    async def checks(self, browsers: Mapping[str, Browser], address: str) -> list[Finding]:
        """The scripted checks on each persona's device in turn, against the copy at
        `address`, as one list with identical findings merged. Each finding names its
        screenshots by their paths in the run's folder: each persona's go in a folder of
        their own, since two personas can share a device and its screenshots' names."""
        origin = f"http://{address}"
        found: list[Finding] = []
        folder = self.folder.make(CHECKS_COPY)
        try:
            for persona in self.personas:
                shots = folder.make(persona.id)
                try:
                    device = self.devices[persona.device]
                    findings = await self.check(persona, browsers[device.engine], origin, shots)
                finally:
                    shots.close()
                where = f"{CHECKS_COPY}/{persona.id}"
                found += [
                    replace(f, screenshots=tuple(f"{where}/{shot}.jpg" for shot in f.screenshots))
                    for f in findings
                ]
        finally:
            folder.close()
        return merge_identical(found)

    async def check(
        self, persona: Persona, browser: Browser, origin: str, shots: Folder
    ) -> list[Finding]:
        """The scripted checks on one persona's device, in a context of their own, signed in
        first when the app has its own sign-in. They must end within `checks_limit()`
        seconds, or the run fails."""
        device = self.devices[persona.device]
        context = None
        limit = self.checks_limit()
        deadline = asyncio.timeout(limit)
        try:
            async with deadline:
                context = await open_context(
                    browser, persona, device, self.descriptors, origin, self.proxy_url
                )
                guard = Guard(
                    origin, frozenset(self.manifest.browser.assets), redact=Redactor(self.redact)
                )
                await guard.install(context)
                login = self.manifest.login
                if login is not None and self.account is not None:
                    page = await context.new_page()  # the first page, which the checks use
                    try:
                        await sign_in(page, login, *self.account, origin)
                    except SignInError as error:
                        # A broken sign-in form is what a persona should report, so it is a
                        # finding here, the rest of these checks are skipped, and the run
                        # goes on. The persona meets the same failure itself.
                        return [self.sign_in_failed(device, login.page, error)]
                return await check_pages(
                    context,
                    origin=origin,
                    pages=self.manifest.test.pages,
                    device=device,
                    touch=self.touch(device),
                    screenshots=shots,
                )
        except TimeoutError:
            if deadline.expired():
                raise LocalRunError(
                    f"the scripted checks on {device.name} ran past their hard limit of "
                    f"{limit:g} s, so Footfall stopped the run"
                ) from None
            raise
        finally:
            if context is not None:
                await _close(context, browser)

    def sign_in_failed(self, device: Device, page: str, error: SignInError) -> Finding:
        """The scripted finding for a context whose sign-in failed, with its cleaned reason."""
        name = clean_text(device.name, CAPS["title"], single_line=True)
        return Finding(
            title="Signing in failed",
            severity="blocker",
            page=clean_text(page, PAGE_CAP, single_line=True),
            steps=(clean_text(f"Sign in on {device.name}", CAPS["step"], single_line=True),),
            expected="The run's account signs in",
            actual=clean_text(_clean_tail(str(error), self.password), CAPS["actual"]),
            screenshots=(),
            source="scripted",
            device=name,
        )

    async def run_personas(
        self, browsers: Mapping[str, Browser], addresses: Mapping[str, str]
    ) -> list[PersonaReport]:
        for persona in self.personas:
            self.records[persona.id], _ = await RunPersona.objects.aget_or_create(
                run=self.row,
                persona=persona.id,
                defaults={"device": self.devices[persona.device].name},
            )
        LOG.info("running %d personas", len(self.personas))
        # Every persona ends before anything is raised, so that none is still running when
        # its browser closes and the run stops.
        ended = await asyncio.gather(
            *(
                self.persona(p, browsers[self.devices[p.device].engine], addresses[p.id])
                for p in self.personas
            ),
            return_exceptions=True,
        )
        reports: list[PersonaReport] = []
        for outcome in ended:
            if isinstance(outcome, BaseException):
                raise outcome
            reports.append(outcome)
        return reports

    async def persona(self, persona: Persona, browser: Browser, address: str) -> PersonaReport:
        """Set up and run one persona, write its report, and save it in its row. Never raises
        but to be cancelled, or when its folder cannot be made or its row saved.

        The persona as a whole, set-up and sign-in included, must end within `limit()`
        seconds, or it is stopped and failed, so that a browser container that stops
        answering cannot hold it, and the run, open without end.
        """
        device = self.devices[persona.device]
        record = self.records[persona.id]
        record.status = RunPersona.Status.RUNNING
        await record.asave(update_fields=["status"])
        started = time.monotonic()
        folder = self.folder.make(persona.id)
        try:
            app_origin = f"http://{address}"
            context = None
            screenshots: Folder | None = None
            limit = self.limit()
            deadline = asyncio.timeout(limit)
            try:
                async with deadline:
                    context = await open_context(
                        browser, persona, device, self.descriptors, app_origin, self.proxy_url
                    )
                    guard = Guard(
                        app_origin,
                        frozenset(self.manifest.browser.assets),
                        redact=Redactor(self.redact),
                    )
                    await guard.install(context)
                    page = await context.new_page()
                    await page.goto(app_origin + "/", timeout=GOTO_TIMEOUT_MS)
                    login = self.manifest.login
                    if self.brief.start == "signed-in" and login is not None and self.account:
                        await sign_in(page, login, *self.account, app_origin)
                    screenshots = folder.make("screenshots")
                    executor = Executor(
                        page,
                        guard,
                        _SavingTrace(
                            folder.path / "trace.jsonl",
                            folder,
                            functools.partial(self.step_taken, record.pk),
                        ),
                        screenshots,
                        touch=self.touch(device),
                        redact=self.redact,
                    )
                    report = await run_persona(
                        persona=persona,
                        device=device,
                        executor=executor,
                        model=model_from_spec(self.row.model),
                        brief=self.brief,
                        focus=self.row.focus,
                        app_name=self.manifest.name,
                        budget=self.budget,
                        account=self.account,
                        spend=self.spend,
                    )
            except SignInError as error:
                report = self._failed(persona, device, str(error), started)
            except TimeoutError:
                reason = "TimeoutError"
                if deadline.expired():
                    reason = (
                        f"the persona ran past its hard limit of {limit:g} s, so Footfall "
                        "stopped it; its actions are not counted, and its cost leaves out the "
                        "model call it stopped"
                    )
                report = self._failed(persona, device, reason, started)
            except Exception as error:  # noqa: BLE001  # any failure ends this persona, not the run
                # The class alone: a message may quote the page, or what was typed into it.
                report = self._failed(persona, device, type(error).__name__, started)
            finally:
                if context is not None:
                    await _close(context, browser)
                if screenshots is not None:
                    screenshots.close()
            try:
                _write_json(folder, "report.json", report.to_json(), self.password)
            except OSError as error:
                # The report is still saved, and goes in the summary and the table.
                path = folder.path / "report.json"
                LOG.error("could not write %s: %s", path, error.strerror or type(error).__name__)
        finally:
            folder.close()
        await self.save_report(record, persona, report)
        LOG.info("persona %s: %s", persona.id, report.status)
        return report

    def _failed(
        self, persona: Persona, device: Device, reason: str, started: float
    ) -> PersonaReport:
        """A failed persona's report, with what its model calls cost so far, which the run's
        spend holds even when the persona was stopped in the middle of its loop."""
        return _failed(persona, device, reason, started, self.spend.spent_by(persona.id))

    def step_taken(self, persona: int, step: Step) -> None:
        """Hand a step the trace has written to be saved, redacted once more."""
        self.saver.put(
            functools.partial(_save_step, persona, _scrubbed(asdict(step), self.redactor))
        )

    def _charged(self, charge: ModelCharge) -> None:
        """Hand a charge the run's spend has counted to be saved."""
        clean = replace(
            charge, spender=self.redactor(charge.spender), model=self.redactor(charge.model)
        )
        self.saver.put(functools.partial(_save_charge, clean))

    async def save_report(
        self, record: RunPersona, persona: Persona, report: PersonaReport
    ) -> None:
        """Save a persona's report in its row, and its findings, which name their screenshots
        by their paths in the run's folder."""
        record.status = report.status
        record.reason = self.redactor(report.reason)
        record.score = report.score
        record.goal_reached = report.goal_reached
        record.summary = self.redactor(report.summary)
        record.actions = report.actions
        record.cost_usd = Decimal(f"{report.cost_usd:.4f}")
        record.seconds = report.seconds
        await record.asave()
        where = f"{persona.id}/screenshots"
        await self.save_findings(
            [
                replace(f, screenshots=tuple(f"{where}/{shot}.jpg" for shot in f.screenshots))
                for f in report.findings
            ]
        )

    async def save_findings(self, findings: Sequence[Finding]) -> None:
        """Save findings in the order given, after every finding saved before them."""
        if not findings:
            return
        # Their places are taken before the save, so that another persona's findings, saved
        # meanwhile, never come between them.
        first = self.next_order
        self.next_order += len(findings)
        clean = [_redacted(finding, self.redactor) for finding in findings]
        ids = await sync_to_async(_save_findings)(self.run_id, clean, first)
        self.found += zip(range(first, first + len(clean)), clean, ids, strict=True)

    def merge_client(self) -> MergeClient:
        """The client the run was given, a fake one for a fake model, or else Claude, as the
        run's own model."""
        if self.merger is not None:
            return self.merger
        if self.row.model.startswith("fake:"):
            return FakeMergeClient()
        return AnthropicMergeClient(make_client(), self.row.model)

    async def merging(self) -> None:
        """Group the run's findings, in their order, and save the groups. A merge that fails
        leaves them ungrouped, and the run goes on."""
        ordered = sorted(self.found, key=lambda entry: entry[0])
        findings = [finding for _, finding, _ in ordered]
        ids = [row for _, _, row in ordered]
        try:
            client = self.merge_client()
        except Exception as error:  # noqa: BLE001  # no client, such as no key: not merged
            LOG.warning("the merge could not start: %s", type(error).__name__)
            merged = Merged("failed", [], "")
        else:
            merged = await merge(findings, client=client, spend=self.spend)
        groups = [
            _Group(
                title=self.redactor(group.title),
                kind=group.kind,
                severity=group.severity,
                findings=[ids[index] for index in group.findings],
            )
            for group in merged.groups
        ]
        await sync_to_async(_save_groups)(self.run_id, groups)
        self.row.merge_status = merged.status
        self.row.summary = self.redactor(merged.summary)
        await self.row.asave(update_fields=["merge_status", "summary"])

    def summary(self, reports: Sequence[PersonaReport]) -> dict[str, Any]:
        return {
            "note": OBSERVATIONS,
            "run_id": self.run_id,
            "app": self.manifest.name,
            "brief": self.brief.name,
            "model": self.row.model,
            "personas": [
                {
                    "persona": r.persona,
                    "device": r.device,
                    "status": r.status,
                    "reason": r.reason,
                    "findings": len(r.findings),
                    "actions": r.actions,
                    "cost_usd": r.cost_usd,
                    "seconds": r.seconds,
                }
                for r in reports
            ],
            "checks": [self.finding_json(finding) for finding in self.checks_found()],
            "cost_usd": sum(r.cost_usd for r in reports),
        }

    def checks_found(self) -> list[Finding]:
        """The scripted findings, once identical ones are merged, in the run's order."""
        return [
            finding
            for _, finding, _ in sorted(self.found, key=lambda entry: entry[0])
            if finding.source == "scripted"
        ]

    @staticmethod
    def finding_json(finding: Finding) -> dict[str, Any]:
        return {
            "title": finding.title,
            "severity": finding.severity,
            "page": finding.page,
            "steps": list(finding.steps),
            "expected": finding.expected,
            "actual": finding.actual,
            "screenshots": list(finding.screenshots),
            "source": finding.source,
            "device": finding.device,
        }


async def _close(context: BrowserContext, browser: Browser) -> None:
    """Close a persona's context within `CLOSE_TIMEOUT`.

    A context that does not close in time means the browser container has stopped
    answering, so the connection to it is closed, which happens on Footfall's side and ends
    every call still waiting on it, those of the other personas on that browser included:
    a container that does not answer one persona will not answer the others.
    """
    try:
        async with asyncio.timeout(CLOSE_TIMEOUT):
            await context.close()
    except PlaywrightError:
        return
    except TimeoutError:
        LOG.warning(
            "a context did not close within %g s, so the connection to the run's browser "
            "was closed",
            CLOSE_TIMEOUT,
        )
        with contextlib.suppress(PlaywrightError, TimeoutError):
            async with asyncio.timeout(CLOSE_TIMEOUT):
                await browser.close()


async def _close_browsers(browsers: Mapping[str, Browser]) -> None:
    # Each within CLOSE_TIMEOUT: a browser container that has stopped answering must not
    # hold the run open, and the run is stopped next however this ends.
    for browser in browsers.values():
        with contextlib.suppress(PlaywrightError, TimeoutError):
            async with asyncio.timeout(CLOSE_TIMEOUT):
                await browser.close()


def _clean_tail(text: str, password: str | None) -> str:
    """A log tail, safe to print: no terminal control characters and the password out.

    It is cleaned, then stripped of characters that show nothing, then redacted, as the
    executor does, so that cleaning can never join a password split by such a character.
    It is cut to its last `LOG_TAIL_CAP` characters only then, so no cut leaves part of one.
    """
    text = clean_text(text, sys.maxsize)
    if password:
        text = strip_invisible(text).replace(password, REDACTED)
    return text[-LOG_TAIL_CAP:]


# Footfall's own errors, whose messages it writes. Any other error's message can quote a
# page, the API's reply or what was typed, so a run that ends on one keeps its class alone.
_TOLD: Final = (
    LocalRunError,
    RunnerError,
    ManifestError,
    PersonaError,
    ModelSpecError,
    BrowserConnectError,
    SignInError,
    MaskError,
    SaveError,
)


def _reason(error: BaseException, password: str | None) -> str:
    """Why a run failed, as its row keeps it. A Footfall error gives its message, cleaned and
    redacted as a log tail is, and the app's last output after `APP_OUTPUT` when it holds
    some. The runner redacts its logs and messages, but by plain replacement, which a
    password cut by a character that shows nothing gets past, and its message can quote a
    path the seed named. Any other error gives its class alone."""
    if not isinstance(error, _TOLD):
        return type(error).__name__
    message = _clean_tail(str(error), password)
    tail = getattr(error, "log_tail", "")
    tail = _clean_tail(tail, password) if isinstance(tail, str) else ""
    return f"{message}\n\n{APP_OUTPUT}\n{tail}" if tail.strip() else message


def _log_failure(run_id: str, error: BaseException) -> None:
    """Log an error that failed a run: its class and the frames it passed through, never its
    message, which can quote a page, the API's reply or what was typed."""
    LOG.error(
        "run %s failed with %s\n%s",
        run_id,
        type(error).__name__,
        "".join(traceback.format_tb(error.__traceback__)),
    )


async def _ready(run: _Run, copy: str, address: str) -> None:
    app = run.manifest.app
    try:
        await wait_ready(address, app.ready, app.ready_timeout)
    except TimeoutError:
        try:
            tail = await run.runner.logs(run.run_id, copy)
        except Exception:  # noqa: BLE001  # the timeout is the news; the logs are a bonus
            LOG.warning("could not read the logs of the copy for %s", copy)
            tail = ""
        raise NotReadyError(
            f"the copy of the app for {copy} did not answer {app.ready} within "
            f"{app.ready_timeout} seconds",
            _clean_tail(tail, run.password),
        ) from None


async def execute(
    run_id: str,
    *,
    runner: Runner,
    day: DaySpend,
    cancelled: asyncio.Event,
    connect: ConnectBrowser | None = None,
    merger: MergeClient | None = None,
    results: Path = RESULTS,
    workspaces: Path = DEFAULT_WORKSPACES,
    budget: Budget | None = None,
    proxy_container: str = DEFAULT_PROXY_CONTAINER,
) -> None:
    """Run the run whose row is `run_id`, from its workspace, `workspaces / run_id`, and
    record what it does in the run database.

    The row moves through preparing, checking, running and merging to finished, or from
    checking to finished in a quick run. A failure at any stage ends it failed, with a reason
    cleaned of the password, and setting `cancelled` ends it cancelled. A persona that had not
    ended then fails. A full run fails at once when `day`, the service's spend for the day,
    has reached its ceiling, and a quick run, which makes no model call, goes ahead. However
    the run ends, the runner is asked to stop it, and its workspace is deleted.

    `connect` takes an engine and the run's Playwright endpoint and returns a browser; by
    default it connects to the run's browser container. The merge uses `merger`, or a client
    for the run's own model. Screenshots, each persona's report and trace, and the summary go
    in `results / run_id`. `budget` is each persona's, and `proxy_container` is the egress
    proxy's name on the run's network. Raises when it is cancelled itself, once the run is
    stopped and recorded as cancelled, or when a KeyboardInterrupt or SystemExit stops it, once
    it is stopped and recorded as failed, and when the run's row cannot be read or saved.
    """
    row = await Run.objects.aget(id=run_id)
    workspace = workspaces / run_id
    saver = _Saver()
    run: _Run | None = None
    interrupted: BaseException | None = None
    state, reason = Run.State.FINISHED, ""
    try:
        if row.mode == Run.Mode.FULL and day.reached():
            state = Run.State.FAILED
            reason = (
                f"the day's spend ceiling of ${day.ceiling_usd:.2f} had been reached before "
                "the run started"
            )
        else:
            row.state, row.started_at = Run.State.PREPARING, timezone.now()
            await row.asave(update_fields=["state", "started_at"])
            run = _Run(
                row,
                _load(row, workspace),
                saver=saver,
                runner=runner,
                day=day,
                connect=connect,
                merger=merger,
                results=results,
                workspace=workspace,
                budget=budget or Budget(),
                proxy_url=f"http://{proxy_container}:{PROXY_PORT}",
            )
            state, reason = await run.go(cancelled)
    except asyncio.CancelledError as error:
        interrupted = error
        state, reason = Run.State.CANCELLED, CANCELLED
    except Exception as error:  # noqa: BLE001  # the run's failure, recorded below
        _log_failure(run_id, error)
        state, reason = Run.State.FAILED, _reason(error, run.password if run else None)
    except BaseException as error:  # noqa: BLE001  # recorded, then raised again
        # KeyboardInterrupt, SystemExit: the run is stopped and recorded as failed below,
        # then the exception goes on.
        interrupted = error
        state, reason = Run.State.FAILED, type(error).__name__
    password = run.password if run else None
    try:
        # The runner first: whatever else goes wrong from here, the run is stopped.
        try:
            await _finish(runner, run_id, workspace, quiet=state != Run.State.FINISHED)
        except Exception as error:  # noqa: BLE001  # a stop that failed fails the run
            state, reason = Run.State.FAILED, _reason(error, password)
        try:
            await saver.drain()
        except SaveError as error:
            if state == Run.State.FINISHED:
                state, reason = Run.State.FAILED, str(error)
        if row.mode == Run.Mode.FULL and state != Run.State.FINISHED:
            await _end_personas(row, CANCELLED if state == Run.State.CANCELLED else FAILED_FIRST)
        row.state, row.reason, row.finished_at = state, reason, timezone.now()
        await row.asave(update_fields=["state", "reason", "finished_at"])
    finally:
        await saver.close()
        if run is not None:
            run.close()
    LOG.info("run %s: %s", run_id, state)
    if interrupted is not None:
        raise interrupted


async def _finish(runner: Runner, run_id: str, workspace: Path, *, quiet: bool) -> None:
    """Stop the run and delete its workspace. A stop that fails is raised, unless `quiet`,
    when the run is ending on another error, which is then the one recorded."""
    try:
        await runner.stop(run_id)
    except Exception as error:
        if not quiet:
            raise
        # The class alone: the runner's message can quote a path the seed named, which a
        # password cut by a character that shows nothing can ride on.
        LOG.error("could not stop run %s (%s)", run_id, type(error).__name__)
    finally:
        await asyncio.to_thread(shutil.rmtree, workspace, ignore_errors=True)


# ---------------------------------------------------------------- results


def _when(moment: datetime | None) -> str | None:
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
        spent = sum((charge.usd for charge in Charge.objects.filter(run=run)), Decimal(0))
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
                "reason": run.reason,
                "summary": run.summary,
                "merge_status": run.merge_status,
                "created_at": _when(run.created_at),
                "started_at": _when(run.started_at),
                "finished_at": _when(run.finished_at),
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


# ---------------------------------------------------------------- footfall test

_MOST_LEVELS: Final = 4096  # folders above one that are believed, before giving up


def _lies_in(fd: int, top: Identity) -> bool:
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


def _open_results(out: Path, tested: Path) -> Folder:
    """Open the results folder `out`, one part at a time from the root, or from the working
    folder when `out` is relative, making each part that is missing, mode 0o700.

    `tested` is the checkout under test, all of which is the tested branch's, so in any
    folder that lies inside it a part that is a link is refused with OutputError, whatever
    path led there. Anywhere else a link is the operator's own, as /var and /tmp are on a
    Mac, or a home folder can be, and is followed. `out` itself is never followed when it is
    a link, wherever it is.
    """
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
            follow = above_out and (part == ".." or not _lies_in(current, top))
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
class _Results:
    """The results folder and each persona's folder in it, all held open, so that nothing is
    written by path once they are made."""

    out: Folder
    personas: dict[str, Folder]

    def tidy(self) -> None:
        """Remove the persona folders a failed run left empty, so that they block no later
        run."""
        for name in self.personas:
            with contextlib.suppress(OSError):
                self.out.remove(name)  # only an empty folder

    def close(self) -> None:
        for folder in self.personas.values():
            folder.close()
        self.out.close()


def _prepare_results(out: Path, personas: Sequence[Persona], tested: Path) -> _Results:
    """Open the results folder, making it if it is missing, make a folder in it for each
    persona, refusing to overwrite what an earlier run left there, and return them all, open.

    The results folder may lie inside `tested`, the checkout under test, whose branch
    decides what is there. `_open_results` says which links on the way there it refuses;
    in the results folder, OutputError refuses a link, even one to nothing, where
    summary.json or a persona's folder would go. From then on every result is written by
    name in a folder held open, never by path, so a link put in place of one later moves
    nothing.
    """
    folder = _open_results(out, tested)
    made: dict[str, Folder] = {}
    try:
        names = [*(p.id for p in personas), CHECKS_COPY, "summary.json"]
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
            made[persona.id] = folder.make(persona.id)
    except BaseException:
        _Results(folder, made).close()
        raise
    return _Results(folder, made)


def _copy(path: Path, folder: Folder, name: str) -> None:
    """Copy the file at `path` to the new file `name` in `folder`, if there is one."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return
    folder.write(name, data)


def _export(source: Path, results: _Results) -> None:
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
        top = results.out.make(CHECKS_COPY)
        try:
            for persona_folder in sorted(p for p in checks.iterdir() if p.is_dir()):
                copied = top.make(persona_folder.name)
                try:
                    for shot in sorted(persona_folder.iterdir()):
                        _copy(shot, copied, shot.name)
                finally:
                    copied.close()
        finally:
            top.close()


def _reports_of(run_id: str) -> list[PersonaReport]:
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


def _failure(reason: str) -> LocalRunError:
    """The error that tells the operator why a run failed, with the app's last output apart
    from the message, as the command line prints it."""
    message, _, tail = reason.partition(f"\n\n{APP_OUTPUT}\n")
    return LocalRunError(message, tail)


async def test_folder(
    folder: Path,
    *,
    persona_ids: Sequence[str],
    brief_name: str,
    focus: str | None,
    model_spec: str,
    out: Path,
    runner: Runner,
    budget: Budget,
    cost_ceiling_usd: float = RUN_COST_CEILING_USD,
    connect_browser: ConnectBrowser | None = None,
    workspaces: Path = DEFAULT_WORKSPACES,
    proxy_container: str = DEFAULT_PROXY_CONTAINER,
    stdout: TextIO | None = None,
    all_files: bool = False,
    untracked: bool = False,
) -> list[PersonaReport]:
    """Test a local folder with the named personas (the manifest's, when none are named).

    Only the files git tracks are copied. With `untracked`, so are the untracked files git
    does not ignore, each named on standard error first. With `all_files`, which a folder
    outside git needs, every file is copied; the two cannot be asked for together, and
    ValueError says so.

    `budget` is each persona's; `cost_ceiling_usd` is the most the whole run may spend on
    model calls, after which no persona starts another turn.

    The run is made in the run database, FOOTFALL_DATABASE, with its folder copied into
    `workspaces`, and executed as the orchestrator executes one, its own results in
    `RESULTS`. `connect_browser` takes an engine and the run's Playwright endpoint and
    returns a browser; by default it connects to the run's browser container. Writes the
    results into `out` in phase 1's layout and prints a table of them. Once the run is
    executed, the runner is asked to stop it however it ends. Raises ManifestError,
    PersonaError, ModelSpecError or OutputError when the run cannot go ahead, and
    LocalRunError, with the app's last output when there is some, when the folder cannot be
    copied or the run fails.
    """
    if all_files and untracked:
        raise ValueError("untracked and all_files cannot both be asked for")
    if not is_amount(cost_ceiling_usd):
        raise ValueError("a run's cost ceiling must be a finite, positive number of dollars")
    refuse_a_link_into(folder)
    manifest = load_manifest(folder)
    brief = load_brief(folder, manifest, brief_name)
    devices = load_devices()
    personas = select(load_personas(devices), list(persona_ids) or list(manifest.test.personas))
    model_from_spec(model_spec)  # a spec that names nothing runnable stops the run here
    listing = None
    if not all_files:
        listing = await asyncio.to_thread(
            functools.partial(list_files, folder, untracked=untracked)
        )
        # Both were read from the folder, never through a link; neither is used unless the
        # run would copy it too.
        require_listed(manifest, brief, listing.names)
        name_untracked(listing.untracked)

    # The branch decides its whole checkout, not only the folder tested in it.
    checkout = await asyncio.to_thread(worktree_top, folder)
    results = _prepare_results(out, personas, checkout)
    try:
        database = Path(os.environ.get("FOOTFALL_DATABASE") or DEFAULT_DATABASE)
        await sync_to_async(db.setup)(database)
        row = await Run.objects.acreate(
            mode=Run.Mode.FULL,
            app_name=manifest.name,
            source=str(folder),
            brief=brief.name,
            focus=focus,
            model=model_spec,
            persona_ids=[persona.id for persona in personas],
            cost_ceiling_usd=Decimal(str(cost_ceiling_usd)),
        )
        for persona in personas:
            await RunPersona.objects.acreate(
                run=row, persona=persona.id, device=devices[persona.device].name
            )
        workspace = workspaces / row.id
        try:
            await copy_folder(folder, workspace, listing, out=out)
        except Exception as error:
            await asyncio.to_thread(shutil.rmtree, workspace, ignore_errors=True)
            row.state, row.reason = Run.State.FAILED, _reason(error, None)
            row.finished_at = timezone.now()
            await row.asave(update_fields=["state", "reason", "finished_at"])
            await _end_personas(row, FAILED_FIRST)
            raise
        await execute(
            row.id,
            runner=runner,
            # The day's ceiling is the service's, which a footfall test run has none of yet.
            day=DaySpend(cost_ceiling_usd, 0.0),
            cancelled=asyncio.Event(),
            connect=connect_browser,
            results=RESULTS,
            workspaces=workspaces,
            budget=budget,
            proxy_container=proxy_container,
        )
        row = await Run.objects.aget(id=row.id)
        _export(RESULTS / row.id, results)
        if row.state != Run.State.FINISHED:
            raise _failure(row.reason)
        reports = await sync_to_async(_reports_of)(row.id)
        print(format_table(reports), file=stdout or sys.stdout)
    except BaseException:
        results.tidy()
        raise
    finally:
        results.close()
    return reports


test_folder.__test__ = False  # type: ignore[attr-defined]  # not a pytest test, despite its name
