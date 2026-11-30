"""One run of a local folder: what `footfall test` does, from the manifest to the results.

The orchestrator holds the Anthropic key and drives the browsers; the runner, over its socket,
holds Docker. Nothing here starts a container or opens the Docker socket (AGENTS.md rule 1).
A run copies the folder into the workspaces root and asks the runner to prepare it, to start
one copy of the app for each persona and one browser container, and to stop it all at the end,
whatever happened in between. It copies only the files git tracks, so that a `.env` the
developer keeps out of git never reaches a container (AGENTS.md rule 3), whatever the tested
branch's own `.gitignore` says. Untracked files that git does not ignore are copied only when
the caller asks for them, and each is named on standard error first, since the branch's
`.gitignore` decides which they are. A folder outside git is copied only when the caller asks
for every file.

When the manifest has a `[login]` section, the run makes a throwaway username and password.
The password reaches a container only through the seed step's environment (AGENTS.md rule 3).
Footfall signs each persona in before it starts when the brief starts signed in. Either way
the tester is given the account in its first message, and every executor redacts the
password from the trace and the report wherever it appears whole, once characters that show
nothing are taken out, and whatever whitespace stands where it has whitespace. Otherwise the
match is exact: the password typed in two parts, or written in another case, reversed,
encoded or with other characters between its own, is not found, and stays. No log line and
no printed table holds the tester's text at all. A screenshot can still show the password,
if the app displays what was typed in plain text. Hiding it better, in text as in
screenshots, is left to issue #7.

Each persona runs in its own browser context, and a persona that fails, whatever the reason,
ends alone: its context is closed and the others carry on. Each one's report is written as it
ends, and the run's summary once all have.
"""

import asyncio
import base64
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
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol, TextIO
from urllib.parse import quote as url_quote

from playwright.async_api import Browser, BrowserContext, async_playwright
from playwright.async_api import Error as PlaywrightError

from footfall.actions import mask
from footfall.browsers import Engine, SignInError, connect_run_server, open_context, sign_in
from footfall.manifest import (
    Brief,
    Manifest,
    load_brief,
    load_manifest,
    require_listed,
)
from footfall.personas import Device, Persona, PersonaError, load_devices, load_personas, select
from footfall.runner.service import RunnerError
from footfall.tester import loop as tester_loop
from footfall.tester.folder import FOLDER_MODE, Folder
from footfall.tester.guard import Guard
from footfall.tester.loop import Budget, RunSpend, run_persona
from footfall.tester.model import model_from_spec
from footfall.tester.report import OBSERVATIONS, PersonaReport, clean_text, strip_invisible
from footfall.tester.tools import REDACTED, Executor, Redactor
from footfall.tester.trace import Trace
from footfall.workspace import (
    _NOT_A_FOLDER,
    _SEARCH,
    Listing,
    LocalRunError,
    OutputError,
    _Identity,
    _shown,
    _worktree_top,
    copy_folder,
    list_files,
    name_untracked,
    refuse_a_link_into,
)

__all__ = [
    "DEFAULT_PROXY_CONTAINER",
    "DEFAULT_WORKSPACES",
    "PROXY_PORT",
    "LocalRunError",
    "NotReadyError",
    "OutputError",
    "Runner",
    "format_table",
    "new_run_id",
    "test_folder",
    "wait_ready",
]

LOG = logging.getLogger(__name__)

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


def new_run_id() -> str:
    """A fresh run id: `r_` and 26 characters of lower-case base32, 128 random bits."""
    return "r_" + base64.b32encode(secrets.token_bytes(16)).decode("ascii").rstrip("=").lower()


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


class _Run:
    """One run's state, so that each persona's part can be written once."""

    def __init__(
        self,
        *,
        run_id: str,
        manifest: Manifest,
        brief: Brief,
        devices: Mapping[str, Device],
        descriptors: Mapping[str, Any],
        focus: str | None,
        model_spec: str,
        out: Path,
        results: "_Results",
        budget: Budget,
        spend: RunSpend,
        proxy_url: str,
        account: tuple[str, str] | None,
    ) -> None:
        self.run_id = run_id
        self.spend = spend
        self.results = results
        self.manifest = manifest
        self.brief = brief
        self.devices = devices
        self.descriptors = descriptors
        self.focus = focus
        self.model_spec = model_spec
        self.out = out
        self.budget = budget
        self.proxy_url = proxy_url
        self.account = account
        self.password = account[1] if account else None
        self.redact = frozenset({self.password}) if self.password else frozenset[str]()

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

    async def persona(self, persona: Persona, browser: Browser, address: str) -> PersonaReport:
        """Set up and run one persona, and write its report. Never raises but to be cancelled.

        The persona as a whole, set-up and sign-in included, must end within `limit()`
        seconds, or it is stopped and failed, so that a browser container that stops
        answering cannot hold it, and the run, open without end.
        """
        device = self.devices[persona.device]
        started = time.monotonic()
        folder = self.results.personas[persona.id]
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
                    Trace(folder.path / "trace.jsonl", folder),
                    screenshots,
                    touch=bool(self.descriptors[device.playwright].get("has_touch")),
                    redact=self.redact,
                )
                report = await run_persona(
                    persona=persona,
                    device=device,
                    executor=executor,
                    model=model_from_spec(self.model_spec),
                    brief=self.brief,
                    focus=self.focus,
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
                    f"the persona ran past its hard limit of {limit:g} s, so Footfall stopped "
                    "it; its actions are not counted, and its cost leaves out the model call "
                    "it stopped"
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
            # The report is still returned, and goes in the summary and the table.
            path = folder.path / "report.json"
            LOG.error("could not write %s: %s", path, error.strerror or type(error).__name__)
        LOG.info("persona %s: %s", persona.id, report.status)
        return report

    def _failed(
        self, persona: Persona, device: Device, reason: str, started: float
    ) -> PersonaReport:
        """A failed persona's report, with what its model calls cost so far, which the run's
        spend holds even when the persona was stopped in the middle of its loop."""
        return _failed(persona, device, reason, started, self.spend.spent_by(persona.id))

    def summary(self, reports: Sequence[PersonaReport]) -> dict[str, Any]:
        return {
            "note": OBSERVATIONS,
            "run_id": self.run_id,
            "app": self.manifest.name,
            "brief": self.brief.name,
            "model": self.model_spec,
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
            "cost_usd": sum(r.cost_usd for r in reports),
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


async def _ready(runner: Runner, run: _Run, copy: str, address: str) -> None:
    app = run.manifest.app
    try:
        await wait_ready(address, app.ready, app.ready_timeout)
    except TimeoutError:
        try:
            tail = await runner.logs(run.run_id, copy)
        except Exception:  # noqa: BLE001  # the timeout is the news; the logs are a bonus
            LOG.warning("could not read the logs of the copy for %s", copy)
            tail = ""
        raise NotReadyError(
            f"the copy of the app for {copy} did not answer {app.ready} within "
            f"{app.ready_timeout} seconds",
            _clean_tail(tail, run.password),
        ) from None


_MOST_LEVELS: Final = 4096  # folders above one that are believed, before giving up


def _lies_in(fd: int, top: _Identity) -> bool:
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
                parent = os.open("..", _SEARCH | os.O_DIRECTORY, dir_fd=current)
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
        raise OutputError(f"cannot read {_shown(tested)} ({error.strerror})") from None
    top = (info.st_dev, info.st_ino)
    first = 1 if out.is_absolute() else 0
    parts = out.parts[first:]
    # Every folder above the results is opened only to go through it, which needs search
    # permission alone; the results folder itself is opened to be read.
    current = os.open(out.anchor or ".", _SEARCH | os.O_DIRECTORY)
    try:
        for index, part in enumerate(parts, start=1):
            where = Path(*out.parts[: first + index])
            if part != "..":
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, FOLDER_MODE, dir_fd=current)
            above_out = index < len(parts)
            follow = above_out and (part == ".." or not _lies_in(current, top))
            access = _SEARCH if above_out else os.O_RDONLY
            flags = access | os.O_DIRECTORY | (0 if follow else os.O_NOFOLLOW)
            try:
                inner = os.open(part, flags, dir_fd=current)
            except OSError as error:
                if error.errno in _NOT_A_FOLDER:
                    raise OutputError(
                        f"{_shown(where)} is a link or a file, and Footfall writes no results "
                        "through a link; choose another results folder with --out"
                    ) from None
                why = error.strerror or type(error).__name__
                raise OutputError(f"cannot open {_shown(where)} ({why})") from None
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
        names = [*(p.id for p in personas), "summary.json"]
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

    `connect_browser` takes an engine and the run's Playwright endpoint and returns a
    browser; by default it connects to the run's browser container. Writes the results into
    `out` and prints a table of them. The runner is asked to stop the run however this ends.
    Raises ManifestError, PersonaError, ModelSpecError, OutputError, NotReadyError,
    RunnerError, BrowserConnectError, or MaskError when a secret could not be masked in a
    GitHub Actions log, when the run cannot go ahead.
    """
    if all_files and untracked:
        raise ValueError("untracked and all_files cannot both be asked for")
    refuse_a_link_into(folder)
    spend = RunSpend(cost_ceiling_usd)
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

    run_id = new_run_id()
    account = None
    if manifest.login is not None:
        account = ("tester-" + secrets.token_urlsafe(6), secrets.token_urlsafe(24))
        mask(account[1])  # in a GitHub Actions job, before anything can print it
    workspace = workspaces / run_id
    stream = stdout or sys.stdout
    async with contextlib.AsyncExitStack() as stack:
        playwright = await stack.enter_async_context(async_playwright())
        connect = connect_browser or functools.partial(connect_run_server, playwright)
        missing = [d.playwright for d in devices.values() if d.playwright not in playwright.devices]
        if missing:
            raise PersonaError(f"Playwright has no device called {missing[0]!r}")
        # The branch decides its whole checkout, not only the folder tested in it.
        checkout = await asyncio.to_thread(_worktree_top, folder)
        results = _prepare_results(out, personas, checkout)
        stack.callback(results.close)
        run = _Run(
            run_id=run_id,
            manifest=manifest,
            brief=brief,
            devices=devices,
            descriptors=playwright.devices,
            focus=focus,
            model_spec=model_spec,
            out=out,
            results=results,
            budget=budget,
            spend=spend,
            proxy_url=f"http://{proxy_container}:{PROXY_PORT}",
            account=account,
        )
        try:
            reports = await _go(run, runner, connect, personas, folder, workspace, listing)
            _write_json(results.out, "summary.json", run.summary(reports), run.password)
            print(format_table(reports), file=stream)
        except BaseException as error:
            if isinstance(error, LocalRunError | RunnerError):
                # The runner redacts its logs and messages, but by plain replacement, which a
                # password cut by a character that shows nothing gets past; and its message
                # can quote a path the seed named.
                error.log_tail = _clean_tail(error.log_tail, run.password)
                error.args = (_clean_tail(str(error), run.password),)
            await _finish(runner, run_id, workspace, quiet=True)
            results.tidy()
            raise
        await _finish(runner, run_id, workspace, quiet=False)
    return reports


test_folder.__test__ = False  # type: ignore[attr-defined]  # not a pytest test, despite its name


async def _go(
    run: _Run,
    runner: Runner,
    connect: ConnectBrowser,
    personas: Sequence[Persona],
    folder: Path,
    workspace: Path,
    listing: Listing | None,
) -> list[PersonaReport]:
    """Prepare the app, start its copies and the browsers, and run every persona.

    `listing` is the files git lists to copy, or None to copy every file in the folder.
    """
    manifest = run.manifest
    await copy_folder(folder, workspace, listing, out=run.out)
    env: dict[str, str] = {}
    if run.account is not None:
        env = {"FOOTFALL_USERNAME": run.account[0], "FOOTFALL_PASSWORD": run.account[1]}
    app = manifest.app
    LOG.info("preparing run %s", run.run_id)
    runtime = await runner.prepare(
        run.run_id, workspace, app.runtime, app.install, app.seed, app.egress, env
    )
    # The runner knows whether its containers start without gVisor, whatever this process's
    # own setting says; the command line has already warned when that says runc too.
    if runtime == "runc" and os.environ.get("FOOTFALL_RUNTIME") != "runc":
        print(RUNC_WARNING, file=sys.stderr)
    addresses: dict[str, str] = {}
    for persona in personas:
        addresses[persona.id] = await runner.start_app(
            run.run_id, persona.id, app.start, app.port, app.egress
        )
    # The first copy that is not ready ends the wait for the others.
    waits = [asyncio.create_task(_ready(runner, run, p, a)) for p, a in addresses.items()]
    try:
        await asyncio.gather(*waits)
    finally:
        for wait in waits:
            wait.cancel()
        await asyncio.gather(*waits, return_exceptions=True)

    endpoint = await runner.start_browsers(run.run_id, manifest.browser.assets)
    engines: list[Engine] = sorted({run.devices[p.device].engine for p in personas})
    browsers: dict[str, Browser] = {}
    try:
        for engine in engines:
            browsers[engine] = await connect(engine, endpoint)
        LOG.info("running %d personas", len(personas))
        # Every persona ends before anything is raised, so that none is still running when
        # its browser closes and the run stops.
        ended = await asyncio.gather(
            *(
                run.persona(p, browsers[run.devices[p.device].engine], addresses[p.id])
                for p in personas
            ),
            return_exceptions=True,
        )
        reports: list[PersonaReport] = []
        for outcome in ended:
            if isinstance(outcome, BaseException):
                raise outcome
            reports.append(outcome)
        return reports
    finally:
        # Each within CLOSE_TIMEOUT: a browser container that has stopped answering must not
        # hold the run open, and the run is stopped next however this ends.
        for browser in browsers.values():
            with contextlib.suppress(PlaywrightError, TimeoutError):
                async with asyncio.timeout(CLOSE_TIMEOUT):
                    await browser.close()


async def _finish(runner: Runner, run_id: str, workspace: Path, *, quiet: bool) -> None:
    """Stop the run and delete its workspace. A stop that fails is raised, unless `quiet`,
    when the run is ending on another error, which is then the one raised."""
    try:
        await runner.stop(run_id)
    except Exception:
        if not quiet:
            raise
        LOG.exception("could not stop run %s", run_id)
    finally:
        await asyncio.to_thread(shutil.rmtree, workspace, ignore_errors=True)
