"""A run, from its row in the run database to its results.

The orchestrator holds the Anthropic key and drives the browsers; the runner, over its socket,
holds Docker. Nothing here starts a container or opens the Docker socket (AGENTS.md rule 1).
`execute` reads a run's row and its workspace, the copy of the folder under test that
`footfall.workspace` made, and asks the runner to prepare the app, to start one copy of it for
the scripted checks and, in a full run, one for each persona, then one browser container, and
to stop it all at the end, whatever happened in between. The row says which stage the run is
in as it goes: preparing, checking, running, merging, and then finished, failed or cancelled.
A quick run goes from checking to finished. Once the run is stopped, the runner is asked for
the hosts outside the server that its containers asked the egress proxy for, and the row keeps
them with how the run ended.

When the manifest has a `[login]` section, the run makes a throwaway username and password.
When the section has a `code_label` too, the run makes a throwaway authenticator secret as well.
The password and the secret reach a container only through the seed step's environment
(AGENTS.md rule 3), and every redaction of the password below redacts the secret too.
Footfall signs in each browser context of the scripted checks, and each persona when the
brief starts signed in. An app that asks for a code takes each code once, so the scripted
checks then sign in once, on the first persona's device, and every persona's checks share
that session. Either way the tester is given the account in its first message, and
every executor redacts the password from the trace and the report wherever it appears whole,
once characters that show nothing are taken out, and whatever whitespace stands where it has
whitespace. The match ignores case. Otherwise it is exact: the password typed in two parts,
reversed, encoded or with other characters between its own, is not found, and stays. Every
text saved in the run database is redacted the same way once more first. No log line and no
printed table holds the tester's text at all. A screenshot can still show the
password, if the app displays what was typed in plain text. Hiding it better, in text as in
screenshots, is left to issue #7.

The scripted checks run first, in one browser context for each persona in turn, against a copy
of the app of their own. Each persona then runs in its own browser context, and a persona that
fails, whatever the reason, ends alone: its context is closed and the others carry on. Each
one's report is written as it ends, and the run's summary once all have and the merge has
grouped their findings.

The rows a run saves, and `results_of`, which reads them back, are in `footfall.orchestrator
.records`; what `footfall test` writes to `--out`, and its table, in `footfall.orchestrator
.export`.
"""

import asyncio
import contextlib
import functools
import json
import logging
import os
import secrets
import sys
import time
import traceback
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, NamedTuple, Protocol
from urllib.parse import quote as url_quote
from urllib.parse import urljoin, urlsplit

from asgiref.sync import sync_to_async
from django.utils import timezone
from playwright.async_api import Browser, BrowserContext, Page, StorageState, async_playwright
from playwright.async_api import Error as PlaywrightError

# Importing footfall.db configures Django, which the models need before they are imported.
from footfall import db  # noqa: F401
from footfall.browsers import (
    BrowserConnectError,
    SignInError,
    connect_run_server,
    open_context,
    shared_state,
    sign_in,
)
from footfall.checks import CHECKS_COPY
from footfall.checks.scripted import PAGE_TIMEOUT, check_pages, merge_identical
from footfall.hosts import Hosts
from footfall.manifest import Brief, Manifest, ManifestError, load_brief, load_manifest
from footfall.merge import SPENDER as MERGE_SPENDER
from footfall.merge import AnthropicMergeClient, FakeMergeClient, MergeClient, Merged, merge
from footfall.orchestrator.records import (
    Group,
    SaveError,
    Saver,
    SavingTrace,
    end_personas,
    redacted,
    save_charge,
    save_findings,
    save_groups,
    save_step,
    scrubbed,
)
from footfall.personas import Device, Persona, PersonaError, load_devices, load_personas, select
from footfall.runner.service import RunnerError
from footfall.runs.models import Run, RunPersona, new_run_id
from footfall.spend import DaySpend, ModelCharge, RunSpend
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
    PersonaReport,
    clean_text,
)
from footfall.tester.screen import quote
from footfall.tester.tools import REDACTED, Executor, Redactor
from footfall.tester.trace import Step
from footfall.totp import fresh_code, new_secret
from footfall.workspace import LocalRunError

__all__ = [
    "APP_OUTPUT",
    "CANCELLED",
    "DEFAULT_PROXY_CONTAINER",
    "DEFAULT_WORKSPACES",
    "FAILED_FIRST",
    "PERSON_UNKNOWN",
    "PROXY_PORT",
    "RESULTS",
    "RUNC_WARNING",
    "STOPPED",
    "DatabaseOpenError",
    "FetchFailed",
    "NotReadyError",
    "Runner",
    "SaveError",
    "execute",
    "log_failure",
    "new_run_id",
    "wait_ready",
]

LOG = logging.getLogger(__name__)

# Each run's screenshots and exports are in RESULTS / run_id.
RESULTS: Final = Path(os.environ.get("FOOTFALL_RESULTS") or "/var/lib/footfall/results")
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
# Seconds the runner may take to give a run's hosts once the run is stopped. Its client keeps
# no timer of its own, and the end of a run must not wait on it for ever. It stays well inside
# the minute deploy/compose.yaml gives the orchestrator to stop. Docker kills an orchestrator
# that takes longer. `recover` then fails its runs because the orchestrator restarted.
HOSTS_WAIT = 30.0
# Seconds a persona may take beyond what its model calls may: setting up its context and
# signing in, which take at most about two and a quarter minutes by their own timeouts, and
# the browser's part of the turns that run past the time limit, about a minute each.
BROWSER_ALLOWANCE = 600.0
# What a run's reason puts between why it failed and the app's last output.
APP_OUTPUT: Final = "The app's last output:"
CANCELLED: Final = "the run was cancelled"
# The reason of a persona that had not ended when its run failed.
FAILED_FIRST: Final = "the run failed before this persona ended"
# The reason of a run that was under way when the orchestrator was stopped.
STOPPED: Final = "the orchestrator stopped"

type ConnectBrowser = Callable[[str, str], Awaitable[Browser]]


RUNC_WARNING: Final = (
    "footfall: warning: FOOTFALL_RUNTIME=runc starts containers without gVisor, so code "
    "under test runs on the host's own kernel. Use it for development only, never on a server."
)


class Runner(Protocol):
    """What a run needs from the runner; `RunnerClient` is the real one. `prepare` returns the
    runtime the run's containers start under, as the runner says, or None. `hosts` returns the
    egress proxy's record of the hosts the run reached and the names it refused, or None when
    the proxy holds no record of the run."""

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

    async def start_browsers(self, run_id: str, assets: Sequence[str], personas: int) -> str: ...

    async def logs(self, run_id: str, copy: str) -> str: ...

    async def stop(self, run_id: str) -> None: ...

    async def hosts(self, run_id: str) -> Hosts | None: ...


class DatabaseOpenError(Exception):
    """The run database could not be opened. Its cause, the database's own error, is kept as
    `__cause__`; the message says nothing of it, since a database's message can quote a path."""


class NotReadyError(LocalRunError):
    """An app copy did not answer its ready path in time."""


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


def _write_json(folder: Folder, name: str, data: object, redact: frozenset[str]) -> None:
    """Write `data` as JSON to the new file `name` in `folder`, with the password and any
    secret taken out once more in case anything held them. The file is made exclusively,
    which never follows a link, even one to nothing: a name already there, link or not,
    raises FileExistsError. It is the operator's alone, mode 0o600."""
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    for secret in redact:
        text = text.replace(secret, REDACTED)
    folder.write(name, text.encode("utf-8"))


# ---------------------------------------------------------------- one run


class _Shared(NamedTuple):
    """The session that every persona's scripted checks start from, and the name of the
    device it was made on."""

    state: StorageState
    device: str


@dataclass(frozen=True)
class _App:
    """What a run tests: the manifest and the brief in its workspace, its personas and their
    devices, and the throwaway account when the app has its own sign-in. `totp_secret` is
    the account's authenticator secret, when the app asks for a code after the password."""

    manifest: Manifest
    brief: Brief
    devices: Mapping[str, Device]
    personas: list[Persona]
    account: tuple[str, str] | None
    totp_secret: str | None = None


def _load(row: Run, workspace: Path) -> _App:
    manifest = load_manifest(workspace)
    brief = load_brief(workspace, manifest, row.brief)
    devices = load_devices()
    personas = select(load_personas(devices), list(row.persona_ids))
    account = None
    totp_secret = None
    if manifest.login is not None:
        account = ("tester-" + secrets.token_urlsafe(6), secrets.token_urlsafe(24))
        # Never masked here: this process's output reaches a job log only through `docker
        # compose logs`, which prefixes each line, so a mask command would print the password.
        if manifest.login.code_label is not None:
            totp_secret = new_secret()
    return _App(manifest, brief, devices, personas, account, totp_secret)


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
        saver: Saver,
        runner: Runner,
        day: DaySpend,
        person: DaySpend | None,
        connect: ConnectBrowser | None,
        merger: MergeClient | None,
        results: Path,
        workspace: Path,
        budget: Budget,
        proxy_url: str,
        api_key: str | None = None,
    ) -> None:
        self.row = row
        self.api_key = api_key
        self.run_id = row.id
        self.quick = row.mode == Run.Mode.QUICK
        self.manifest = app.manifest
        self.brief = app.brief
        self.devices = app.devices
        self.personas = app.personas
        self.account = app.account
        self.password = app.account[1] if app.account else None
        self.totp_secret = app.totp_secret
        self.redact = frozenset(x for x in (self.password, self.totp_secret) if x)
        self.redactor = Redactor(self.redact)
        self.saver = saver
        self.runner = runner
        self.connect = connect
        self.merger = merger
        self.workspace = workspace
        self.budget = budget
        self.proxy_url = proxy_url
        self.spend = RunSpend(
            float(row.cost_ceiling_usd), run_id=row.id, day=day, person=person, record=self._charged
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
        log_failure(self.run_id, error)
        return Run.State.FAILED, _reason(error, self.redact)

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
            # The quick checks open a context for each persona too, so both modes count them.
            endpoint = await self.runner.start_browsers(
                self.run_id, self.manifest.browser.assets, len(self.personas)
            )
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
            _write_json(self.folder, "summary.json", self.summary(reports), self.redact)

    async def prepare(self) -> dict[str, str]:
        """Prepare the app, start its copies, and wait until each answers. Returns each copy's
        address, by its name."""
        app = self.manifest.app
        env: dict[str, str] = {}
        if self.account is not None:
            env = {"FOOTFALL_USERNAME": self.account[0], "FOOTFALL_PASSWORD": self.account[1]}
        if self.totp_secret is not None:
            env["FOOTFALL_TOTP_SECRET"] = self.totp_secret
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
        shared: _Shared | None = None
        if self.can_sign_in and self.totp_secret is not None and self.personas:
            first = self.personas[0]
            device = self.devices[first.device]
            signed = await self.shared_session(first, browsers[device.engine], origin)
            if isinstance(signed, SignInError):
                # No persona's checks can sign in, and the sign-in ran on one device only.
                return [self.sign_in_failed(first, device, signed, for_every_persona=True)]
            shared = _Shared(signed, device.name)
        folder = self.folder.make(CHECKS_COPY)
        try:
            for persona in self.personas:
                shots = folder.make(persona.id)
                try:
                    device = self.devices[persona.device]
                    browser = browsers[device.engine]
                    findings = await self.check(persona, browser, origin, shots, shared)
                finally:
                    shots.close()
                found += _in_folder(findings, f"{CHECKS_COPY}/{persona.id}")
        finally:
            folder.close()
        return merge_identical(found)

    async def shared_session(
        self, persona: Persona, browser: Browser, origin: str
    ) -> StorageState | SignInError:
        """Sign the run's account in once for every persona's scripted checks, on `persona`'s
        device, and give the context's session as contexts on either engine can start from
        it, or the sign-in's error. An app that asks for a code takes each code once, so a
        second sign-in on the checks' copy could fail. The session is never logged or saved.
        It must be had within `checks_limit()` seconds, or the run fails."""
        device = self.devices[persona.device]
        context = None
        limit = self.checks_limit()
        deadline = asyncio.timeout(limit)
        try:
            async with deadline:
                context, _ = await self.open_guarded(persona, device, browser, origin)
                page = await context.new_page()
                try:
                    await self.sign_in_to(page, origin)
                except SignInError as error:
                    return error
                return await shared_state(context)
        except TimeoutError:
            if deadline.expired():
                raise LocalRunError(
                    f"signing in for the scripted checks on {device.name} ran past its hard "
                    f"limit of {limit:g} s, so Footfall stopped the run"
                ) from None
            raise
        finally:
            if context is not None:
                await _close(context, browser)

    async def check(
        self,
        persona: Persona,
        browser: Browser,
        origin: str,
        shots: Folder,
        shared: _Shared | None = None,
    ) -> list[Finding]:
        """The scripted checks on one persona's device, in a context of their own, signed in
        first when the app has its own sign-in. `shared` is the session the checks share
        when the app asks for a code. A device that does not keep it gives the sign-in's
        finding and loads no more pages. They must end within `checks_limit()` seconds, or
        the run fails."""
        device = self.devices[persona.device]
        context = None
        limit = self.checks_limit()
        deadline = asyncio.timeout(limit)
        try:
            async with deadline:
                context, _ = await self.open_guarded(
                    persona,
                    device,
                    browser,
                    origin,
                    storage_state=shared.state if shared is not None else None,
                )
                if shared is not None:
                    lost = await self.session_lost(context, origin, shared.device)
                    if lost is not None:
                        return [self.sign_in_failed(persona, device, lost)]
                elif self.can_sign_in:
                    page = await context.new_page()  # the first page, which the checks use
                    try:
                        await self.sign_in_to(page, origin)
                    except SignInError as error:
                        # A broken sign-in form is what a persona should report, so it is a
                        # finding here, the rest of these checks are skipped, and the run
                        # goes on. The persona meets the same failure itself.
                        return [self.sign_in_failed(persona, device, error)]
                return await check_pages(
                    context,
                    origin=origin,
                    pages=self.manifest.test.pages,
                    persona=persona.id,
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

    @property
    def can_sign_in(self) -> bool:
        """Whether the app has its own sign-in, and so the run an account to sign in with."""
        return self.manifest.login is not None and self.account is not None

    async def sign_in_to(self, page: Page, origin: str) -> None:
        """Sign the run's account in on `page`, if the app has a sign-in, with a fresh code
        from the account's secret when the app asks for one."""
        login = self.manifest.login
        if login is not None and self.account is not None:
            code = None
            if self.totp_secret is not None:
                code = functools.partial(fresh_code, self.totp_secret)
            await sign_in(page, login, *self.account, origin, code=code)

    async def session_lost(
        self, context: BrowserContext, origin: str, made_on: str
    ) -> SignInError | None:
        """Whether `context`, which started from the session made on the device `made_on`,
        is signed out, or None when it is not or this cannot tell. It loads the first of the
        manifest's pages that is not the sign-in page, in the page the checks then use. An
        app that sends that page to its sign-in page has not kept the session, as an app
        that holds its session in session storage does not."""
        login = self.manifest.login
        if login is None:
            return None
        sign_in_path = urlsplit(urljoin(origin + "/", login.page)).path
        pages = self.manifest.test.pages
        first = next((p for p in pages if urlsplit(p).path != sign_in_path), None)
        if first is None:
            return None
        page = context.pages[0] if context.pages else await context.new_page()
        try:
            await page.goto(urljoin(origin + "/", first), timeout=PAGE_TIMEOUT * 1000)
        except PlaywrightError:
            return None  # the checks give a page that does not load its own finding
        if urlsplit(page.url).path != sign_in_path:
            return None
        return SignInError(
            f"could not sign in: this device did not keep the session from signing in on "
            f"{made_on}, and {quote(first, 80)} went to {quote(login.page, 80)}"
        )

    async def open_guarded(
        self,
        persona: Persona,
        device: Device,
        browser: Browser,
        origin: str,
        *,
        storage_state: StorageState | None = None,
    ) -> tuple[BrowserContext, Guard]:
        """Open the persona's context on its device, with the guard installed, which keeps it
        on the app at `origin`, and with `storage_state` when given. A context that cannot
        be guarded is closed."""
        context = await open_context(
            browser,
            persona,
            device,
            self.descriptors,
            origin,
            self.proxy_url,
            storage_state=storage_state,
        )
        try:
            guard = Guard(
                origin, frozenset(self.manifest.browser.assets), redact=Redactor(self.redact)
            )
            await guard.install(context)
        except BaseException:
            await _close(context, browser)
            raise
        return context, guard

    def sign_in_failed(
        self,
        persona: Persona,
        device: Device,
        error: SignInError,
        *,
        for_every_persona: bool = False,
    ) -> Finding:
        """The scripted finding for a persona's context whose sign-in failed, with its cleaned
        reason. `for_every_persona` says that it was the one sign-in the checks share."""
        login = self.manifest.login
        page = login.page if login is not None else "/"
        name = clean_text(device.name, CAPS["title"], single_line=True)
        step = f"Sign in on {device.name} as {persona.id}"
        if for_every_persona:
            step += " for every persona's checks"
        return Finding(
            title="Signing in failed",
            severity="blocker",
            page=clean_text(page, PAGE_CAP, single_line=True),
            steps=(clean_text(step, CAPS["step"], single_line=True),),
            expected="The run's account signs in",
            actual=clean_text(_clean_tail(str(error), self.redact), CAPS["actual"]),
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
                    context, guard = await self.open_guarded(persona, device, browser, app_origin)
                    page = await context.new_page()
                    await page.goto(app_origin + "/", timeout=GOTO_TIMEOUT_MS)
                    if self.brief.start == "signed-in":
                        await self.sign_in_to(page, app_origin)
                    screenshots = folder.make("screenshots")
                    executor = Executor(
                        page,
                        guard,
                        SavingTrace(
                            folder.path / "trace.jsonl",
                            folder,
                            functools.partial(self.step_taken, record.pk),
                        ),
                        screenshots,
                        touch=self.touch(device),
                        engine=device.engine,
                        redact=self.redact,
                    )
                    report = await run_persona(
                        persona=persona,
                        device=device,
                        executor=executor,
                        model=model_from_spec(self.row.model, self.api_key),
                        brief=self.brief,
                        focus=self.row.focus,
                        app_name=self.manifest.name,
                        budget=self.budget,
                        account=self.account,
                        spend=self.spend,
                        asks_for_code=self.totp_secret is not None,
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
                _write_json(folder, "report.json", report.to_json(), self.redact)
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
        self.saver.put(functools.partial(save_step, persona, scrubbed(asdict(step), self.redactor)))

    def _charged(self, charge: ModelCharge) -> None:
        """Hand a charge the run's spend has counted to be saved."""
        clean = replace(
            charge, spender=self.redactor(charge.spender), model=self.redactor(charge.model)
        )
        self.saver.put(functools.partial(save_charge, clean))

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
        await self.save_findings(_in_folder(report.findings, f"{persona.id}/screenshots"))

    async def save_findings(self, findings: Sequence[Finding]) -> None:
        """Save findings in the order given, after every finding saved before them."""
        if not findings:
            return
        # Their places are taken before the save, so that another persona's findings, saved
        # meanwhile, never come between them.
        first = self.next_order
        self.next_order += len(findings)
        clean = [redacted(finding, self.redactor) for finding in findings]
        ids = await sync_to_async(save_findings)(self.run_id, clean, first)
        self.found += zip(range(first, first + len(clean)), clean, ids, strict=True)

    def merge_client(self) -> MergeClient:
        """The client the run was given, a fake one for a fake model, or else Claude, as the
        run's own model."""
        if self.merger is not None:
            return self.merger
        if self.row.model.startswith("fake:"):
            return FakeMergeClient()
        if self.api_key is None:
            raise LocalRunError(NO_RUN_KEY)
        return AnthropicMergeClient(make_client(self.api_key), self.row.model)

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
            Group(
                title=self.redactor(group.title),
                kind=group.kind,
                severity=group.severity,
                findings=[ids[index] for index in group.findings],
            )
            for group in merged.groups
        ]
        await sync_to_async(save_groups)(self.run_id, groups)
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
            "merge_cost_usd": self.spend.spent_by(MERGE_SPENDER),
            "cost_usd": sum(r.cost_usd for r in reports) + self.spend.spent_by(MERGE_SPENDER),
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


def _in_folder(findings: Sequence[Finding], where: str) -> list[Finding]:
    """The findings, each screenshot named by its path in the run's folder: `where` is the
    folder, under it, that holds the screenshots, whose names the findings give without
    their `.jpg`."""
    return [
        replace(f, screenshots=tuple(f"{where}/{shot}.jpg" for shot in f.screenshots))
        for f in findings
    ]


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


def _clean_tail(text: str, redact: frozenset[str]) -> str:
    """A log tail, safe to print: no terminal control characters and the password and any
    secret out.

    It is cleaned, then redacted as the executor redacts, which takes out the characters
    that show nothing first and ignores case. Cleaning can then never join a password split
    by such a character, and a secret a seed printed in lower case is still found. It is cut
    to its last `LOG_TAIL_CAP` characters only then, so no cut leaves part of one.
    """
    return Redactor(redact)(clean_text(text, sys.maxsize))[-LOG_TAIL_CAP:]


class FetchFailed(Exception):
    """The files of a run from GitHub could not be downloaded. `reason` is written for the
    person who started the run, and holds no token."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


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
    SaveError,
    FetchFailed,
)


PERSON_UNKNOWN: Final = (
    "what the person who started the run has spent today could not be worked out"
)


NO_RUN_KEY: Final = (
    "the orchestrator had no Anthropic API key as the run started; an admin can add one in Settings"
)


def _reason(error: BaseException, redact: frozenset[str]) -> str:
    """Why a run failed, as its row keeps it. A Footfall error gives its message, cleaned and
    redacted as a log tail is, and the app's last output after `APP_OUTPUT` when it holds
    some. The runner redacts its logs and messages, but by plain replacement, which a
    password cut by a character that shows nothing gets past, and its message can quote a
    path the seed named. Any other error gives its class alone."""
    if not isinstance(error, _TOLD):
        return type(error).__name__
    message = _clean_tail(str(error), redact)
    tail = getattr(error, "log_tail", "")
    tail = _clean_tail(tail, redact) if isinstance(tail, str) else ""
    return f"{message}\n\n{APP_OUTPUT}\n{tail}" if tail.strip() else message


def log_failure(run_id: str, error: BaseException) -> None:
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
            _clean_tail(tail, run.redact),
        ) from None


async def execute(
    run_id: str,
    *,
    runner: Runner,
    day: DaySpend,
    person: DaySpend | None = None,
    people: Callable[[str], Awaitable[DaySpend | None]] | None = None,
    cancelled: asyncio.Event,
    connect: ConnectBrowser | None = None,
    merger: MergeClient | None = None,
    results: Path = RESULTS,
    workspaces: Path = DEFAULT_WORKSPACES,
    budget: Budget | None = None,
    proxy_container: str = DEFAULT_PROXY_CONTAINER,
    anthropic_key: Callable[[], str | None] | None = None,
    fetch: Callable[[str, Path], Awaitable[None]] | None = None,
) -> None:
    """Run the run whose row is `run_id`, from its workspace, `workspaces / run_id`, and
    record what it does in the run database.

    The row moves through preparing, checking, running and merging to finished, or from
    checking to finished in a quick run. A failure at any stage ends it failed, with a reason
    cleaned of the password, and setting `cancelled` ends it cancelled. A persona that had not
    ended then fails. `people`, when given, finds `person` for the run, and a run it cannot
    find it for fails with `PERSON_UNKNOWN`. A full run fails at once when `person`, the day's
    spend of whoever started it, has reached its ceiling, or `day`, the service's spend for
    the day, has, and a quick run, which makes no model call, goes ahead. However
    the run ends, the runner is asked to stop it, and its workspace is deleted. Then the row
    keeps the hosts the run reached and the names the proxy refused, each redacted, unless the
    runner cannot say, which leaves them null and never fails the run.

    `connect` takes an engine and the run's Playwright endpoint and returns a browser; by
    default it connects to the run's browser container. The merge uses `merger`, or a client
    for the run's own model. Screenshots, each persona's report and trace, and the summary go
    in `results / run_id`. `budget` is each persona's, by default with the run's own action
    ceiling, and `proxy_container` is the egress proxy's name on the run's network.
    `anthropic_key` gives the Anthropic key, read once as a full run with a model of Claude's
    starts; the run's testers and its merge make their clients from it, and a run it finds
    none for fails with `NO_RUN_KEY`. A run of a repository on GitHub has no workspace when
    it leaves the queue: `fetch`, given its id and its workspace's path, downloads the files
    there once the row is preparing, and a `FetchFailed` fails the run with its reason. A
    cancel stops the download, and the run is recorded as cancelled. A run
    of a local folder never calls it. Raises
    when it is cancelled itself, as the orchestrator does when it is stopped, once the run is
    stopped and recorded as failed, or as cancelled when `cancelled` was set. Raises when a
    KeyboardInterrupt or SystemExit stops it, once it is stopped and recorded as failed, and
    when the run's row cannot be read or saved.
    """
    row = await Run.objects.aget(id=run_id)
    workspace = workspaces / run_id
    saver = Saver()
    run: _Run | None = None
    interrupted: BaseException | None = None
    state, reason = Run.State.FINISHED, ""
    try:
        if people is not None:
            try:
                person = await people(run_id)
            except Exception as error:
                log_failure(run_id, error)
                raise LocalRunError(PERSON_UNKNOWN) from error
        over = next((s for s in (person, day) if s is not None and s.reached()), None)
        if row.mode == Run.Mode.FULL and over is not None:
            state, reason = Run.State.FAILED, over.reason_before_start
        else:
            api_key = None
            if row.mode == Run.Mode.FULL and not row.model.startswith("fake:"):
                api_key = anthropic_key() if anthropic_key is not None else None
                if api_key is None:
                    raise LocalRunError(NO_RUN_KEY)
            row.state, row.started_at = Run.State.PREPARING, timezone.now()
            await row.asave(update_fields=["state", "started_at"])
            fetched = True
            if row.repository:
                if fetch is None:
                    raise RuntimeError("a run of a repository on GitHub was given no fetch")
                fetched = await _fetch_unless_cancelled(fetch, run_id, workspace, cancelled)
            if not fetched:
                state, reason = Run.State.CANCELLED, CANCELLED
            else:
                run = _Run(
                    row,
                    _load(row, workspace),
                    saver=saver,
                    runner=runner,
                    day=day,
                    person=person,
                    connect=connect,
                    merger=merger,
                    results=results,
                    workspace=workspace,
                    budget=budget or Budget(max_actions=row.max_actions),
                    proxy_url=f"http://{proxy_container}:{PROXY_PORT}",
                    api_key=api_key,
                )
                state, reason = await run.go(cancelled)
    except asyncio.CancelledError as error:
        # The orchestrator cancels `execute` itself only when it is stopped. The run then
        # fails. A run fails too when the orchestrator is killed and restarts. A run someone
        # had asked to cancel is cancelled.
        interrupted = error
        if cancelled.is_set():
            state, reason = Run.State.CANCELLED, CANCELLED
        else:
            state, reason = Run.State.FAILED, STOPPED
    except Exception as error:  # noqa: BLE001  # the run's failure, recorded below
        log_failure(run_id, error)
        state, reason = Run.State.FAILED, _reason(error, run.redact if run else frozenset())
    except BaseException as error:  # noqa: BLE001  # recorded, then raised again
        # KeyboardInterrupt, SystemExit: the run is stopped and recorded as failed below,
        # then the exception goes on.
        interrupted = error
        state, reason = Run.State.FAILED, type(error).__name__
    redact = run.redact if run else frozenset[str]()
    try:
        # The runner first: whatever else goes wrong from here, the run is stopped.
        try:
            await _finish(runner, run_id, workspaces, quiet=state != Run.State.FINISHED)
        except Exception as error:  # noqa: BLE001  # a stop that failed fails the run
            state, reason = Run.State.FAILED, _reason(error, redact)
        # Once the containers are gone, so that the proxy's record of the run is complete.
        hosts = await _hosts(runner, run_id, run.redactor if run else Redactor())
        try:
            await saver.drain()
        except SaveError as error:
            if state == Run.State.FINISHED:
                state, reason = Run.State.FAILED, str(error)
        if row.mode == Run.Mode.FULL and state != Run.State.FINISHED:
            await end_personas(row, CANCELLED if state == Run.State.CANCELLED else FAILED_FIRST)
        # The hosts with the state, so that no run is seen to have ended without them.
        row.state, row.reason, row.finished_at, row.hosts = state, reason, timezone.now(), hosts
        await row.asave(update_fields=["state", "reason", "finished_at", "hosts"])
    finally:
        await saver.close()
        if run is not None:
            run.close()
    LOG.info("run %s: %s", run_id, state)
    if interrupted is not None:
        raise interrupted


async def _fetch_unless_cancelled(
    fetch: Callable[[str, Path], Awaitable[None]],
    run_id: str,
    workspace: Path,
    cancelled: asyncio.Event,
) -> bool:
    """Download the run's files with `fetch`, and say whether they came. A person's cancel
    stops the download at once, as it stops the stages: the fetch is cancelled, which stops
    and waits for its unpacking thread, and `False` is returned; so it is for a fetch that
    fails after the cancel. A failure of the fetch otherwise is raised."""
    work = asyncio.ensure_future(fetch(run_id, workspace))
    stop = asyncio.ensure_future(cancelled.wait())
    try:
        await asyncio.wait({work, stop}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        # The fetch ends before anything else happens, even when this task is cancelled
        # again meanwhile: its thread may still be writing into the workspace.
        for task in (work, stop):
            task.cancel()
        while not (work.done() and stop.done()):
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({work, stop})
    if work.cancelled():
        return False
    error = work.exception()
    if error is None:
        return True
    if cancelled.is_set() and isinstance(error, Exception):
        return False
    raise error


async def _hosts(
    runner: Runner, run_id: str, redactor: Callable[[str], str]
) -> dict[str, object] | None:
    """The run's hosts as its row keeps them, with each name redacted, or None when the proxy
    holds no record of the run. A read that fails or takes longer than `HOSTS_WAIT`, or an
    answer that cannot be redacted, is logged and gives None too: recording hosts never fails
    a run, whichever runner answers."""
    try:
        async with asyncio.timeout(HOSTS_WAIT):
            hosts = await runner.hosts(run_id)
        if hosts is None:
            return None
        return {
            "reached": [redactor(name) for name in hosts.reached],
            "refused": [redactor(name) for name in hosts.refused],
            "more_refused": hosts.more_refused,
        }
    except Exception as error:  # noqa: BLE001  # a run is never failed for its hosts
        # The class alone, as for a stop that fails.
        LOG.error("could not read the hosts of run %s (%s)", run_id, type(error).__name__)
        return None


async def _finish(runner: Runner, run_id: str, workspaces: Path, *, quiet: bool) -> None:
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
        # Imported here: the queue module imports this one.
        from footfall.orchestrator.queue import remove_workspace

        await asyncio.to_thread(remove_workspace, workspaces, run_id)
