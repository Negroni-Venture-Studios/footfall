"""A run: `execute`, from a run's row in the database to its results, and `footfall test`,
which makes one from a local folder and waits for it through the orchestrator, with fakes.

The runner is a fake that records each request. Most tests start every app copy as the same
`tests/app_server.py`; the sign-in tests run the demo app itself, seeded and served on
127.0.0.1 as the runner would run it in containers. The browsers are local Chromium with name
lookups switched off, and the model is a `FakeModel` or a scripted tester. Each test has a
run database of its own.

The tests of the run itself make its rows and its workspace, as the orchestrator does, and
call `execute`. The tests of what `footfall test` copies, and of the folder it writes the
results to, call `submit_folder`, as `footfall test` does, with an orchestrator served in the
test's own process that runs `execute`.
"""

import asyncio
import base64
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.db import DatabaseError, connection
from django.utils import timezone
from playwright.async_api import Browser, async_playwright
from playwright.async_api import Error as PlaywrightError

from footfall import anthropic_key, totp, workspace
from footfall.browsers import (
    BrowserConnectError,
    SignInError,
    open_context,
    shared_state,
    sign_in,
)
from footfall.checks import CHECKS_COPY
from footfall.checks.scripted import check_pages
from footfall.hosts import Hosts
from footfall.manifest import ManifestError, load_manifest
from footfall.merge import FakeMergeClient, MergeReply, merge
from footfall.orchestrator import client as orchestrator_client
from footfall.orchestrator import export, run
from footfall.orchestrator.client import submit_folder
from footfall.orchestrator.export import format_table
from footfall.orchestrator.records import results_of
from footfall.orchestrator.run import (
    CANCELLED,
    FAILED_FIRST,
    PERSON_UNKNOWN,
    RUNC_WARNING,
    STOPPED,
    FetchFailed,
    execute,
    new_run_id,
    wait_ready,
)
from footfall.orchestrator.server import PersonSpends
from footfall.personas import load_devices, load_personas, select
from footfall.runner.service import RunnerError
from footfall.runs.models import Charge, FindingGroup, InstanceSettings, Person, Run, RunPersona
from footfall.runs.models import Finding as FindingRow
from footfall.runs.models import Step as StepRow
from footfall.spend import DaySpend
from footfall.tester import loop as tester_loop
from footfall.tester import tools
from footfall.tester.folder import Folder
from footfall.tester.loop import Budget, run_persona
from footfall.tester.model import ModelTurn
from footfall.tester.pricing import Usage
from footfall.tester.report import (
    OBSERVATIONS,
    Finding,
    PersonaReport,
    clean_text,
    strip_invisible,
)
from footfall.tester.screen import CaptureError, capture
from footfall.tester.tools import Executor
from footfall.workspace import LocalRunError, OutputError, copy_folder
from tests.app_server import AppServer
from tests.folders import (
    GIT,
    MANIFEST,
    TOKEN_URL,
    app_files,
    commit_all,
    git,
    git_output,
    hostile_repository,
    linked_file,
    moved_git_folder,
    shaped_folder,
    tracked_two_pages,
    two_pages,
)
from tests.orchestrator_fakes import serving

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo-app"
SCRIPTS = Path(__file__).parent / "fixtures" / "scripts"
FINISHES = f"fake:{SCRIPTS / 'finishes.json'}"
A_KEY = "sk-ant-test-abcdefghijklmnopqrstuvwxyz"
ENDPOINT = "ws://10.89.0.40:3000/bm90LWEtcmVhbC1wYXRoLWJ1dC1jbG9zZQ"
HOME = (
    "<!doctype html><title>Home</title><h1>Home</h1>"
    '<a href="/second" style="font-size:30px">Second</a>'
)
SECOND = "<!doctype html><title>Second</title><h1>Second page</h1>"
# A home page that logs an error to the console as it loads, which the scripted checks find.
LOGS_AN_ERROR = HOME + "<script>console.error('The basket could not be read')</script>"
CHROMIUM_PERSONAS = ["low-vision", "one-handed"]  # both on Chromium devices, so one local browser
SAME_DEVICE = ["low-vision", "skims"]  # both on a Pixel 7
CONSOLE_ERRORS = "The page logged errors to the console"


@pytest.fixture(autouse=True)
async def rows(
    async_database: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Path]:
    """The test's own run database, and its own folder for each run's results, with a run
    waited for looked at every hundredth of a second."""
    monkeypatch.setenv("FOOTFALL_DATABASE", str(async_database))
    monkeypatch.setattr(run, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(orchestrator_client, "POLL_SECONDS", 0.01)
    yield async_database


# ---------------------------------------------------------------- fakes


class FakeRunner:
    """Answers as the runner would, and records every request. `hosts_answer` is what
    `hosts` gives: by default an empty record."""

    def __init__(self, address: Callable[[str], str]) -> None:
        self.address = address
        self.calls: list[tuple[Any, ...]] = []
        self.envs: list[dict[str, str]] = []
        self.log_text = ""
        self.fail: dict[str, Exception] = {}
        self.workspace_files: list[str] = []
        self.hosts_answer: Hosts | None = Hosts(reached=[], refused=[], more_refused=0)

    def _maybe_fail(self, op: str) -> None:
        if op in self.fail:
            raise self.fail[op]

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
        self.calls.append(("prepare", run_id, workspace, runtime, install, seed, tuple(egress)))
        self.envs.append(dict(env))
        self.workspace_files = sorted(
            f"{p.relative_to(workspace)} -> {p.readlink()}"
            if p.is_symlink()
            else str(p.relative_to(workspace))
            for p in workspace.rglob("*")
            if p.is_symlink() or p.is_file()
        )
        self._maybe_fail("prepare")
        return "runsc"

    async def start_app(
        self, run_id: str, copy: str, start: str, port: int, egress: Sequence[str]
    ) -> str:
        self.calls.append(("start_app", run_id, copy, start, port, tuple(egress)))
        self._maybe_fail("start_app")
        return self.address(copy)

    async def start_browsers(self, run_id: str, assets: Sequence[str], personas: int) -> str:
        self.calls.append(("start_browsers", run_id, tuple(assets), personas))
        self._maybe_fail("start_browsers")
        return ENDPOINT

    async def logs(self, run_id: str, copy: str) -> str:
        self.calls.append(("logs", run_id, copy))
        return self.log_text

    async def stop(self, run_id: str) -> None:
        self.calls.append(("stop", run_id))
        self._maybe_fail("stop")

    async def hosts(self, run_id: str) -> Hosts | None:
        self.calls.append(("hosts", run_id))
        self._maybe_fail("hosts")
        return self.hosts_answer

    def ops(self) -> list[str]:
        return [call[0] for call in self.calls]


Connect = Callable[[str, str], Awaitable[Browser]]


@pytest.fixture
async def connect() -> AsyncIterator[tuple[Connect, list[tuple[str, str]]]]:
    """A `connect_browser` that launches local Chromium, for any engine, and records its calls.

    Chromium resolves no names at all, so nothing a page asks for leaves this machine.
    """
    calls: list[tuple[str, str]] = []
    launched: list[Browser] = []
    async with async_playwright() as playwright:

        async def launch(engine: str, endpoint: str) -> Browser:
            calls.append((engine, endpoint))
            browser = await playwright.chromium.launch(
                args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
            )
            launched.append(browser)
            return browser

        try:
            yield launch, calls
        finally:
            for browser in launched:
                await browser.close()


def serve_two_pages(app: AppServer, home: str = HOME) -> None:
    app.page("/", home)
    app.page("/second", SECOND)
    app.reply("/healthz", "ok", headers={"Content-Type": "text/plain"})


async def make_run(
    folder: Path,
    tmp_path: Path,
    *,
    personas: Sequence[str] = ("low-vision",),
    model: str = FINISHES,
    brief: str = "default",
    mode: str = "full",
    cost_ceiling_usd: float = 12.0,
) -> Run:
    """A run's row and its personas' rows, with every file of the folder copied into its
    workspace, as `footfall test` makes them."""
    devices = load_devices()
    row = await Run.objects.acreate(
        mode=mode,
        app_name=load_manifest(folder).name,
        source=str(folder),
        brief=brief,
        model=model,
        persona_ids=list(personas),
        cost_ceiling_usd=cost_ceiling_usd,
    )
    # A quick run runs no persona, so it has no persona rows (`footfall test` and the
    # service make them for full runs only).
    for persona in select(load_personas(devices), list(personas)) if mode == "full" else []:
        await RunPersona.objects.acreate(
            run=row, persona=persona.id, device=devices[persona.device].name
        )
    await copy_folder(folder, tmp_path / "workspaces" / row.id, None, out=None)
    return row


async def run_row(
    folder: Path,
    runner: Any,
    connect_browser: Connect | None,
    tmp_path: Path,
    *,
    personas: Sequence[str] = ("low-vision",),
    model: str = FINISHES,
    brief: str = "default",
    mode: str = "full",
    budget: Budget | None = None,
    cost_ceiling_usd: float = 12.0,
    day: DaySpend | None = None,
    person: DaySpend | None = None,
    people: Any = None,
    cancelled: asyncio.Event | None = None,
    merger: Any = None,
    proxy_container: str = "footfall-proxy",
    api_key: Callable[[], str | None] | None = None,
) -> Run:
    """Make a run of the folder and execute it, and return its row as the run left it.
    `api_key` is what the orchestrator would read as the run starts."""
    row = await make_run(
        folder,
        tmp_path,
        personas=personas,
        model=model,
        brief=brief,
        mode=mode,
        cost_ceiling_usd=cost_ceiling_usd,
    )
    await execute(
        row.id,
        runner=runner,
        day=day or DaySpend(100.0, 0.0),
        person=person,
        people=people,
        cancelled=cancelled or asyncio.Event(),
        connect=connect_browser,
        merger=merger,
        results=tmp_path / "results",
        workspaces=tmp_path / "workspaces",
        budget=budget or Budget(max_actions=8, max_seconds=120),
        proxy_container=proxy_container,
        anthropic_key=api_key,
    )
    return await Run.objects.aget(id=row.id)


async def personas_of(row: Run) -> dict[str, RunPersona]:
    return {p.persona: p async for p in RunPersona.objects.filter(run=row)}


async def findings_of(row: Run) -> list[FindingRow]:
    return [f async for f in FindingRow.objects.filter(run=row).order_by("order")]


def results_folder(tmp_path: Path, row: Run) -> Path:
    return tmp_path / "results" / row.id


def report_of(tmp_path: Path, row: Run, persona: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        (results_folder(tmp_path, row) / persona / "report.json").read_text()
    )
    return data


async def run_folder(
    folder: Path,
    runner: Any,
    connect_browser: Connect,
    tmp_path: Path,
    *,
    personas: Sequence[str] = ("low-vision",),
    model: str = FINISHES,
    brief: str = "default",
    all_files: bool = True,
    untracked: bool = False,
    budget: Budget | None = None,
    cost_ceiling_usd: float = 12.0,
    out: Path | None = None,
) -> list[Any]:
    """`footfall test` of the folder, through an orchestrator served in this process, which
    executes the run with `runner` and `connect_browser`, and return each persona's report."""
    workspaces = tmp_path / "workspaces"
    results = tmp_path / "results"

    async def go(run_id: str, cancelled: asyncio.Event) -> None:
        await execute(
            run_id,
            runner=runner,
            day=DaySpend(100.0, 0.0),
            cancelled=cancelled,
            connect=connect_browser,
            results=results,
            workspaces=workspaces,
            budget=budget or Budget(max_actions=8, max_seconds=120),
        )

    async with serving(workspaces, go) as live:
        reports = await submit_folder(
            live.client,
            folder,
            persona_ids=personas,
            brief_name=brief,
            focus=None,
            model_spec=model,
            cost_ceiling_usd=cost_ceiling_usd,
            workspaces=workspaces,
            results=results,
            all_files=all_files,
            untracked=untracked,
            out=out or tmp_path / "out",
        )
    assert reports is not None
    return reports


# ---------------------------------------------------------------- small parts


def test_new_run_id_matches_the_runners_rule() -> None:
    ids = {new_run_id() for _ in range(200)}
    assert len(ids) == 200
    assert all(re.fullmatch(r"r_[a-z2-7]{26}", run_id) for run_id in ids)


async def test_wait_ready_returns_once_the_app_answers(app_server: AppServer) -> None:
    address = f"127.0.0.1:{app_server.port}"
    app_server.reply("/healthz", status=503)

    async def recover() -> None:
        await asyncio.sleep(0.6)
        app_server.reply("/healthz", "ok")

    started = time.monotonic()
    await asyncio.gather(wait_ready(address, "/healthz", 10), recover())
    assert 0.5 < time.monotonic() - started < 5
    assert app_server.paths().count("/healthz") >= 2


async def test_wait_ready_gives_up_after_the_timeout(app_server: AppServer) -> None:
    app_server.reply("/healthz", status=500)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await wait_ready(f"127.0.0.1:{app_server.port}", "/healthz", 1)
    assert time.monotonic() - started < 3
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed = sock.getsockname()[1]
    with pytest.raises(TimeoutError):
        await wait_ready(f"127.0.0.1:{closed}", "/", 1)


def test_the_table_has_a_line_for_each_persona_and_a_total() -> None:
    finding = Finding("t", "minor", "/", (), "e", "a", (), "low-vision", "Pixel 7")
    reports = [
        PersonaReport(
            "low-vision", "Pixel 7", "finished", "x", 7, "yes", "", [finding] * 2, 5, 0.1234, 9.0
        ),
        PersonaReport("one-handed", "Pixel 5", "failed", "y", None, None, "", [], 0, 0.0, 1.0),
    ]
    lines = format_table(reports).splitlines()
    assert re.split(r"\s{2,}", lines[0]) == ["persona", "status", "findings", "actions", "cost"]
    assert re.split(r"\s{2,}", lines[1]) == ["low-vision", "finished", "2", "5", "$0.12"]
    assert re.split(r"\s{2,}", lines[2]) == ["one-handed", "failed", "0", "0", "$0.00"]
    assert re.split(r"\s{2,}", lines[3].strip()) == ["total", "2", "5", "$0.12"]
    assert lines[4:] == ["", OBSERVATIONS]


def test_the_table_adds_a_line_for_the_merge_when_it_cost_anything() -> None:
    reports = [
        PersonaReport("low-vision", "Pixel 7", "finished", "x", 7, "yes", "", [], 5, 0.25, 9.0)
    ]
    lines = format_table(reports, 0.0712).splitlines()
    assert re.split(r"\s{2,}", lines[2].strip()) == ["merge", "$0.07"]
    assert re.split(r"\s{2,}", lines[3].strip()) == ["total", "0", "5", "$0.32"]
    assert "merge" not in format_table(reports, 0.0)


def test_the_line_on_the_scripted_checks_comes_before_the_observations_note() -> None:
    reports = [
        PersonaReport("low-vision", "Pixel 7", "finished", "x", 7, "yes", "", [], 5, 0.25, 9.0)
    ]
    lines = format_table(reports, checks="The scripted checks found 4 problems.").splitlines()
    assert lines[-4:] == ["", "The scripted checks found 4 problems.", "", OBSERVATIONS]


# ---------------------------------------------------------------- whole runs


async def test_footfall_test_writes_results(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    serve_two_pages(app_server)
    launch, launches = connect
    folder = two_pages(tmp_path)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    reports = await run_folder(folder, runner, launch, tmp_path, personas=CHROMIUM_PERSONAS)

    assert [(r.persona, r.status) for r in reports] == [
        ("low-vision", "finished"),
        ("one-handed", "finished"),
    ]
    out = tmp_path / "out"
    for persona in CHROMIUM_PERSONAS:
        report = json.loads((out / persona / "report.json").read_text())
        assert report["note"] == OBSERVATIONS
        assert report["persona"] == persona
        assert report["status"] == "finished"
        assert report["findings"][0]["title"] == "No way back from the second page"
        steps = (out / persona / "trace.jsonl").read_text().splitlines()
        assert [json.loads(step)["tool"] for step in steps] == ["go", "finish"]
        assert all(json.loads(step)["note"] == OBSERVATIONS for step in steps)
        shots = sorted(p.name for p in (out / persona / "screenshots").iterdir())
        assert shots == ["01.jpg", "02.jpg"]
    summary = json.loads((out / "summary.json").read_text())
    assert next(iter(summary.items())) == ("note", OBSERVATIONS)
    assert re.fullmatch(r"r_[a-z2-7]{26}", summary["run_id"])
    assert summary["app"] == "Two pages"
    assert summary["brief"] == "default"
    assert [p["persona"] for p in summary["personas"]] == CHROMIUM_PERSONAS
    assert summary["personas"][0]["findings"] == 1
    assert summary["cost_usd"] == 0.0

    run_id = summary["run_id"]
    workspace = tmp_path / "workspaces" / run_id
    assert runner.calls[0] == (
        "prepare",
        run_id,
        workspace,
        "python3.13",
        None,
        None,
        ("api.example.com",),
    )
    assert runner.envs == [{}]  # no [login], so no account and no password
    assert runner.workspace_files == ["footfall.toml", "footfall/briefs/default.md", "serve.py"]
    starts = [call for call in runner.calls if call[0] == "start_app"]
    # A copy for each persona, and one for the scripted checks.
    assert starts == [
        ("start_app", run_id, copy, "python3 serve.py", 8080, ("api.example.com",))
        for copy in [*CHROMIUM_PERSONAS, CHECKS_COPY]
    ]
    assert ("start_browsers", run_id, ("fonts.example.com",), 2) in runner.calls  # two personas
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert runner.ops().count("stop") == 1
    assert launches == [("chromium", ENDPOINT)]
    assert not workspace.exists()
    assert app_server.paths().count("/healthz") >= 3

    # The run is in the database as well, made by the orchestrator and executed.
    row = await Run.objects.aget(id=run_id)
    assert (row.state, row.mode, row.brief, row.model) == ("finished", "full", "default", FINISHES)
    assert row.app_name == "Two pages"
    assert row.persona_ids == CHROMIUM_PERSONAS
    assert row.cost_ceiling_usd == Decimal("12")
    assert {p: r.status for p, r in (await personas_of(row)).items()} == {
        persona: "finished" for persona in CHROMIUM_PERSONAS
    }
    # The results folder holds phase 1's layout, and the checks' screenshots beside it.
    assert sorted(p.name for p in out.iterdir()) == [
        CHECKS_COPY,
        *CHROMIUM_PERSONAS,
        "summary.json",
    ]

    printed = capsys.readouterr().out
    assert printed.splitlines()[0] == f"Run {run_id} is queued at place 1."
    assert re.split(r"\s{2,}", printed.splitlines()[1]) == [
        "persona",
        "status",
        "findings",
        "actions",
        "cost",
    ]
    assert re.split(r"\s{2,}", printed.splitlines()[2]) == [
        "low-vision",
        "finished",
        "1",
        "1",
        "$0.00",
    ]
    assert printed.splitlines()[-1] == OBSERVATIONS
    assert ENDPOINT not in printed


async def test_footfall_test_exports_the_scripted_findings_and_their_screenshots(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    serve_two_pages(app_server, LOGS_AN_ERROR)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    reports = await run_folder(
        two_pages(tmp_path), runner, connect[0], tmp_path, personas=SAME_DEVICE
    )
    out = tmp_path / "out"
    summary = json.loads((out / "summary.json").read_text())
    # The checks come after the personas, labelled as observations like the rest, once
    # identical findings are merged: one console finding for the one device.
    assert list(summary)[-3:] == ["checks", "merge_cost_usd", "cost_usd"]
    (console,) = [c for c in summary["checks"] if c["title"] == CONSOLE_ERRORS]
    assert console["source"] == "scripted"
    assert console["screenshots"] == [f"{CHECKS_COPY}/low-vision/check-pixel-7-01.jpg"]
    assert summary["note"] == OBSERVATIONS
    # The screenshots of the checks are in --out, at the paths the findings give.
    assert (out / console["screenshots"][0]).read_bytes()
    assert (out / CHECKS_COPY / "skims" / "check-pixel-7-01.jpg").is_file()
    # The personas' part is unchanged: their counts leave the scripted findings out.
    assert [p["findings"] for p in summary["personas"]] == [len(r.findings) for r in reports]
    assert sorted(p.name for p in out.iterdir()) == [
        CHECKS_COPY,
        *sorted(SAME_DEVICE),
        "summary.json",
    ]
    printed = capsys.readouterr().out
    total = printed.splitlines()[len(SAME_DEVICE) + 2].split()  # after its place and the header
    assert total[:2] == ["total", str(sum(len(r.findings) for r in reports))]


async def test_footfall_test_refuses_a_checks_folder_that_is_already_there(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server)
    (tmp_path / "out" / CHECKS_COPY).mkdir(parents=True)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    with pytest.raises(OutputError, match="already exists"):
        await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert runner.calls == []


async def test_contexts_use_the_proxy_container_and_the_device(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_two_pages(app_server)
    opened: list[tuple[str, str, str]] = []
    executors: list[bool] = []
    real_open = open_context
    real_executor = Executor

    async def recording_open(
        browser: Browser, persona: Any, device: Any, *rest: Any, **options: Any
    ) -> Any:
        descriptors, origin, proxy = rest
        opened.append((persona.id, origin, proxy))
        return await real_open(browser, persona, device, descriptors, origin, proxy, **options)

    def recording_executor(*args: Any, **options: Any) -> Any:
        executors.append(options["touch"])
        return real_executor(*args, **options)

    monkeypatch.setattr(run, "open_context", recording_open)
    monkeypatch.setattr(run, "Executor", recording_executor)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(
        two_pages(tmp_path),
        runner,
        connect[0],
        tmp_path,
        personas=["long-labels", "one-handed"],  # a laptop without touch, and a phone with it
        proxy_container="proxy-for-tests",
    )
    statuses = {p: r.status for p, r in (await personas_of(row)).items()}
    assert statuses == {"long-labels": "finished", "one-handed": "finished"}
    origin = f"http://127.0.0.1:{app_server.port}"
    # Each persona's device has two contexts: one for the scripted checks, then its own.
    assert sorted(opened) == [
        ("long-labels", origin, "http://proxy-for-tests:3128"),
        ("long-labels", origin, "http://proxy-for-tests:3128"),
        ("one-handed", origin, "http://proxy-for-tests:3128"),
        ("one-handed", origin, "http://proxy-for-tests:3128"),
    ]
    assert sorted(executors) == [False, True]


async def test_unready_app_fails_with_logs_and_cleans_up(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed = sock.getsockname()[1]
    runner = FakeRunner(lambda copy: f"127.0.0.1:{closed}")
    runner.log_text = "Traceback (most recent call last):\n\x1b[31mOSError: port in use\x1b[0m\n"
    started = time.monotonic()
    row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert time.monotonic() - started < 10
    assert row.state == "failed"
    assert row.finished_at is not None
    assert "low-vision" in row.reason
    assert "/healthz" in row.reason
    assert "OSError: port in use" in row.reason  # the app's last output
    assert "\x1b" not in row.reason  # no terminal escapes reach the operator
    assert ("logs", runner.calls[0][1], "low-vision") in runner.calls
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert "start_browsers" not in runner.ops()
    assert connect[1] == []
    assert list((tmp_path / "workspaces").iterdir()) == []
    # Nothing was written for the persona, and its row says it never ran.
    assert not (results_folder(tmp_path, row) / "low-vision").exists()
    (persona,) = (await personas_of(row)).values()
    assert (persona.status, persona.reason) == ("failed", run.FAILED_FIRST)


async def test_footfall_test_raises_the_runs_reason_with_the_apps_last_output(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed = sock.getsockname()[1]
    runner = FakeRunner(lambda copy: f"127.0.0.1:{closed}")
    runner.log_text = "Traceback (most recent call last):\n\x1b[31mOSError: port in use\x1b[0m\n"
    with pytest.raises(LocalRunError) as caught:
        await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert "low-vision" in str(caught.value)
    assert "/healthz" in str(caught.value)
    assert "OSError" not in str(caught.value)  # the message, apart from the output
    assert "OSError: port in use" in caught.value.log_tail
    assert "\x1b" not in caught.value.log_tail  # no terminal escapes reach the operator
    assert runner.ops()[-2:] == ["stop", "hosts"]
    # Nothing was written for the persona, so its empty folder goes, and a run can follow.
    assert list((tmp_path / "out").iterdir()) == []


@pytest.mark.parametrize("op", ["prepare", "start_app", "start_browsers"])
async def test_stop_is_called_when_a_step_fails(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    op: str,
) -> None:
    serve_two_pages(app_server)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    runner.fail[op] = RunnerError(f"{op} went wrong", "the last lines")
    row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert row.state == "failed"
    assert row.reason.startswith(f"{op} went wrong")
    assert row.reason.endswith("the last lines")
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert list((tmp_path / "workspaces").iterdir()) == []


async def test_stop_is_called_when_the_browsers_cannot_be_reached(
    tmp_path: Path, app_server: AppServer
) -> None:
    serve_two_pages(app_server)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")

    async def unreachable(engine: str, endpoint: str) -> Browser:
        raise BrowserConnectError("could not connect to the run's chromium browser")

    row = await run_row(two_pages(tmp_path), runner, unreachable, tmp_path)
    assert (row.state, row.reason) == ("failed", "could not connect to the run's chromium browser")
    assert runner.ops()[-2:] == ["stop", "hosts"]


async def test_a_failed_stop_is_reported(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    runner.fail["stop"] = RunnerError("could not remove footfall-r_x-app-grace")
    row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert row.state == "failed"
    assert "could not remove" in row.reason
    assert (results_folder(tmp_path, row) / "low-vision" / "report.json").exists()
    # The personas had ended, and keep what they found.
    assert (await personas_of(row))["low-vision"].status == "finished"
    assert len(await findings_of(row)) >= 1


async def test_a_persona_that_fails_leaves_the_others_running(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    serve_two_pages(app_server)
    real = run_persona

    async def kenji_breaks(**options: Any) -> Any:
        if options["persona"].id == "one-handed":
            raise RuntimeError("something inside the persona broke")
        return await real(**options)

    monkeypatch.setattr(run, "run_persona", kenji_breaks)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    reports = await run_folder(
        two_pages(tmp_path), runner, connect[0], tmp_path, personas=CHROMIUM_PERSONAS
    )
    assert [(r.persona, r.status, r.reason) for r in reports] == [
        ("low-vision", "finished", "the tester called finish"),
        ("one-handed", "failed", "RuntimeError"),
    ]
    failed = json.loads((tmp_path / "out" / "one-handed" / "report.json").read_text())
    assert failed["status"] == "failed"
    assert "broke" not in json.dumps(failed)
    assert runner.ops()[-2:] == ["stop", "hosts"]
    printed = capsys.readouterr().out
    assert re.split(r"\s{2,}", printed.splitlines()[3]) == [
        "one-handed",
        "failed",
        "0",
        "0",
        "$0.00",
    ]
    row = await Run.objects.aget()
    assert row.state == "finished"  # one persona failing does not fail the run
    assert (await personas_of(row))["one-handed"].reason == "RuntimeError"


async def forever(*arguments: Any, **options: Any) -> Any:
    """Stands in for a call to a browser container that keeps its connection and never answers."""
    await asyncio.Event().wait()


def for_each_persona(
    checks: Callable[..., Awaitable[Any]], persona: Callable[..., Awaitable[Any]]
) -> Callable[..., Awaitable[Any]]:
    """An `open_context` that opens each persona's first context, the scripted checks', with
    `checks`, and its own, the second, with `persona`."""
    opened: dict[str, int] = {}

    async def open_one(browser: Browser, who: Any, *rest: Any, **options: Any) -> Any:
        opened[who.id] = opened.get(who.id, 0) + 1
        return await (checks if opened[who.id] == 1 else persona)(browser, who, *rest, **options)

    return open_one


@pytest.mark.parametrize("part", ["open_context", "run_persona"])
async def test_a_persona_that_never_ends_is_stopped_at_its_hard_limit(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    part: str,
) -> None:
    serve_two_pages(app_server)
    if part == "open_context":  # the persona's own context; the checks' opens as it should
        monkeypatch.setattr(run, part, for_each_persona(open_context, forever))
    else:
        monkeypatch.setattr(run, part, forever)
    monkeypatch.setattr(tester_loop, "MIN_TURN", 0.1)
    monkeypatch.setattr(run, "BROWSER_ALLOWANCE", 0.4)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    budget = Budget(max_seconds=0.5, grace_turns=0)  # a hard limit of 0.5 + 0.1 + 0.4 s
    started = time.monotonic()
    async with asyncio.timeout(15):  # a bound for this test, should the run keep none
        row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path, budget=budget)
    assert time.monotonic() - started < 10
    report = (await personas_of(row))["low-vision"]
    assert report.status == "failed"
    assert report.reason == (
        "the persona ran past its hard limit of 1 s, so Footfall stopped it; its actions are "
        "not counted, and its cost leaves out the model call it stopped"
    )
    written = report_of(tmp_path, row, "low-vision")
    assert written["status"] == "failed"
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert row.state == "finished"


class NoBrowser:
    """Stands in for the browser, its context and its page, so that a run's own accounting is
    tested with no browser launched."""

    async def new_page(self) -> "NoBrowser":
        return self

    async def goto(self, *arguments: Any, **options: Any) -> None:
        return None

    async def close(self) -> None:
        return None

    async def install(self, context: Any) -> None:
        return None


def without_a_browser(monkeypatch: pytest.MonkeyPatch) -> Connect:
    """Every part of a run that would use a browser, the scripted checks included, stood in
    for."""
    stand_in = NoBrowser()

    async def opened(*arguments: Any, **options: Any) -> NoBrowser:
        return stand_in

    async def connect_browser(engine: str, endpoint: str) -> Any:
        return stand_in

    async def no_checks(*arguments: Any, **options: Any) -> list[Finding]:
        return []

    monkeypatch.setattr(run, "open_context", opened)
    monkeypatch.setattr(run, "Guard", lambda origin, assets, **options: stand_in)
    monkeypatch.setattr(run, "Executor", lambda *arguments, **options: stand_in)
    monkeypatch.setattr(run, "check_pages", no_checks)
    return connect_browser


async def test_a_persona_stopped_at_its_hard_limit_reports_what_it_spent(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling R74: a persona stopped at its hard limit reported a cost of nothing, so the
    run's summary read low exactly when a run went wrong. It reports what its model calls
    cost before it was stopped, which the run's spend holds."""
    serve_two_pages(app_server)

    async def spends_then_hangs(**options: Any) -> Any:
        options["spend"].add(options["persona"].id, 0.75, "model-x", Usage(1, 2, 3, 4))
        await asyncio.Event().wait()

    connect_browser = without_a_browser(monkeypatch)
    monkeypatch.setattr(run, "run_persona", spends_then_hangs)
    monkeypatch.setattr(tester_loop, "MIN_TURN", 0.1)
    monkeypatch.setattr(run, "BROWSER_ALLOWANCE", 0.4)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    budget = Budget(max_seconds=0.5, grace_turns=0)  # a hard limit of 0.5 + 0.1 + 0.4 s
    day = DaySpend(100.0, 0.25)
    async with asyncio.timeout(15):
        row = await run_row(
            two_pages(tmp_path), runner, connect_browser, tmp_path, budget=budget, day=day
        )
    report = (await personas_of(row))["low-vision"]
    assert report.status == "failed"
    assert "hard limit" in report.reason
    assert report.cost_usd == Decimal("0.75")
    assert day.spent_usd == 1.0  # the day's spend, which every run shares, counted it too
    summary = json.loads((results_folder(tmp_path, row) / "summary.json").read_text())
    assert summary["cost_usd"] == 0.75
    assert summary["personas"][0]["cost_usd"] == 0.75
    # The run's spend saved the charge as it was made.
    (charge,) = [c async for c in Charge.objects.filter(run=row)]
    assert (charge.spender, charge.model, charge.usd) == ("low-vision", "model-x", Decimal("0.75"))
    tokens = (charge.input_tokens, charge.output_tokens)
    assert (*tokens, charge.cache_write_tokens, charge.cache_read_tokens) == (1, 2, 3, 4)


async def test_every_persona_of_a_run_shares_its_cost_ceiling(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling R74: the operator's ceiling reaches each persona's loop as one spend, which the
    tested repository's manifest and brief have no say in. It is the run's row's."""
    serve_two_pages(app_server)
    spends: list[Any] = []

    async def records(**options: Any) -> Any:
        spends.append(options["spend"])
        raise CaptureError("no page here")

    connect_browser = without_a_browser(monkeypatch)
    monkeypatch.setattr(run, "run_persona", records)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    await run_row(
        two_pages(tmp_path),
        runner,
        connect_browser,
        tmp_path,
        personas=CHROMIUM_PERSONAS,
        budget=Budget(),
        cost_ceiling_usd=4.25,
    )
    assert len(spends) == 2
    assert spends[0] is spends[1]
    assert spends[0].ceiling_usd == 4.25


async def test_testers_get_the_action_ceiling_the_run_was_made_with(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_two_pages(app_server)
    budgets: list[Budget] = []

    async def records(**options: Any) -> Any:
        budgets.append(options["budget"])
        raise CaptureError("no page here")

    connect_browser = without_a_browser(monkeypatch)
    monkeypatch.setattr(run, "run_persona", records)
    row = await make_run(two_pages(tmp_path), tmp_path, personas=CHROMIUM_PERSONAS)
    await Run.objects.filter(id=row.id).aupdate(max_actions=5)
    await execute(
        row.id,
        runner=FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}"),
        day=DaySpend(100.0, 0.0),
        cancelled=asyncio.Event(),
        connect=connect_browser,
        results=tmp_path / "results",
        workspaces=tmp_path / "workspaces",
    )
    assert budgets == [Budget(max_actions=5)] * len(CHROMIUM_PERSONAS)


async def test_footfall_test_gives_the_run_its_cost_ceiling(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_two_pages(app_server)
    connect_browser = without_a_browser(monkeypatch)
    spends: list[Any] = []

    async def records(**options: Any) -> Any:
        spends.append(options["spend"])
        raise CaptureError("no page here")

    monkeypatch.setattr(run, "run_persona", records)
    await run_folder(
        two_pages(tmp_path),
        FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}"),
        connect_browser,
        tmp_path,
        personas=CHROMIUM_PERSONAS,
        budget=Budget(),
        cost_ceiling_usd=4.25,
    )
    assert (await Run.objects.aget()).cost_ceiling_usd == Decimal("4.25")
    assert spends[0].ceiling_usd == 4.25


async def test_a_browser_that_never_closes_does_not_hold_the_run(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Observation 8 of fix round 2: closing the run's browsers at the end of the run had no
    timer of Footfall's, so a browser container that stopped answering held the run open,
    against the rule that every wait on it is bounded."""
    serve_two_pages(app_server)

    class NeverCloses(NoBrowser):
        async def close(self) -> None:
            await asyncio.Event().wait()

    without_a_browser(monkeypatch)

    async def connect_browser(engine: str, endpoint: str) -> Any:
        return NeverCloses()

    async def fails(**options: Any) -> Any:
        raise CaptureError("the page could not be read")

    monkeypatch.setattr(run, "run_persona", fails)
    monkeypatch.setattr(run, "CLOSE_TIMEOUT", 0.2)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    task = asyncio.create_task(run_row(two_pages(tmp_path), runner, connect_browser, tmp_path))
    done, _ = await asyncio.wait({task}, timeout=5)
    if not done:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        pytest.fail("the run was still waiting for its browser to close")
    row = task.result()
    assert (await personas_of(row))["low-vision"].status == "failed"
    assert runner.ops()[-2:] == ["stop", "hosts"]


async def test_a_context_that_never_closes_closes_the_connection_to_the_browsers(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_two_pages(app_server)
    real_open = open_context
    browsers: list[Browser] = []

    async def never_closes(browser: Browser, *rest: Any, **options: Any) -> Any:
        context = await real_open(browser, *rest, **options)
        browsers.append(browser)
        monkeypatch.setattr(context, "close", forever)
        return context

    # The persona's own context; the scripted checks' closes as it should.
    monkeypatch.setattr(run, "open_context", for_each_persona(real_open, never_closes))
    monkeypatch.setattr(run, "CLOSE_TIMEOUT", 0.5)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    started = time.monotonic()
    async with asyncio.timeout(15):  # a bound for this test, should the close keep none
        row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert time.monotonic() - started < 10
    assert (await personas_of(row))["low-vision"].status == "finished"
    assert (results_folder(tmp_path, row) / "low-vision" / "report.json").exists()
    (browser,) = browsers
    assert not browser.is_connected()
    assert runner.ops()[-2:] == ["stop", "hosts"]


async def test_a_page_that_stops_answering_ends_only_its_persona(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_two_pages(app_server)
    closed: list[str] = []
    real_open = open_context

    async def tracking_open(browser: Browser, persona: Any, *rest: Any, **options: Any) -> Any:
        context = await real_open(browser, persona, *rest, **options)
        context.on("close", lambda _: closed.append(persona.id))
        if persona.id == "one-handed":
            # Every capture of this persona's page hangs, as a hostile page's would.
            await context.add_init_script("window.__hang = true;")
        return context

    async def hanging_capture(page: Any, *, timeout: float, **options: Any) -> Any:
        if await page.evaluate("Boolean(window.__hang)"):
            raise CaptureError("the page did not answer")
        return await capture(page, timeout=timeout, **options)

    monkeypatch.setattr(tools, "capture", hanging_capture)
    monkeypatch.setattr(run, "open_context", tracking_open)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(
        two_pages(tmp_path), runner, connect[0], tmp_path, personas=CHROMIUM_PERSONAS
    )
    reports = await personas_of(row)
    assert [(p, reports[p].status) for p in CHROMIUM_PERSONAS] == [
        ("low-vision", "finished"),
        ("one-handed", "failed"),
    ]
    assert reports["one-handed"].reason == "the page stopped answering"
    # Each persona's context for the scripted checks closed, and then its own.
    assert sorted(closed) == sorted(CHROMIUM_PERSONAS * 2)


# ---------------------------------------------------------------- the run's stages, from its row

TWO_FINDINGS = [
    [{"tool": "go", "input": {"to": "/second"}}],
    [
        {
            "tool": "finish",
            "input": {
                "summary": "Two things went wrong.",
                "score": 4,
                "goal_reached": "partly",
                # Neither in the order of their titles nor of their severities.
                "findings": [
                    {
                        "title": "Zebra crossing has no label",
                        "severity": "minor",
                        "page": "/second",
                        "steps": ["Open /second"],
                        "expected": "A label.",
                        "actual": "No label.",
                        "screenshots": ["02"],
                    },
                    {
                        "title": "Apple button does nothing",
                        "severity": "major",
                        "page": "/",
                        "steps": ["Press the apple"],
                        "expected": "Something happens.",
                        "actual": "Nothing happens.",
                        "screenshots": ["01"],
                    },
                ],
            },
        }
    ],
]


class OneGroup:
    """A scripted merge client: it puts every finding in one group, and keeps each prompt."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def complete(self, system: str, prompt: str, schema: dict[str, Any]) -> MergeReply:
        self.prompts.append(prompt)
        lines = [line for line in prompt.splitlines() if line[:1].isdigit()]
        answer = {
            "groups": [
                {
                    "title": "One problem, seen everywhere",
                    "kind": "usability",
                    "findings": [int(line.partition(".")[0]) for line in lines],
                }
            ],
            "summary": "Everyone found the same thing.",
        }
        return MergeReply(json.dumps(answer), "fake", Usage(0, 0, 0, 0))


class PricedGroup(OneGroup):
    """`OneGroup`, on a model with a price: 10,000 tokens in and 1,000 out cost $0.06."""

    async def complete(self, system: str, prompt: str, schema: dict[str, Any]) -> MergeReply:
        reply = await super().complete(system, prompt, schema)
        return MergeReply(reply.text, "claude-opus-5-5", Usage(10_000, 1_000, 0, 0))


async def test_the_runs_cost_counts_the_merge(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server, LOGS_AN_ERROR)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path, merger=PricedGroup())
    assert (row.state, row.merge_status) == ("finished", "merged"), row.reason
    summary = json.loads((results_folder(tmp_path, row) / "summary.json").read_text())
    assert (summary["merge_cost_usd"], summary["cost_usd"]) == (0.06, 0.06)
    assert list(summary)[-3:] == ["checks", "merge_cost_usd", "cost_usd"]
    results = await sync_to_async(results_of)(row.id)
    assert (results["run"]["merge_cost_usd"], results["run"]["cost_usd"]) == (0.06, 0.06)


async def test_a_full_run_records_checks_personas_and_the_merge(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server, LOGS_AN_ERROR)
    script = tmp_path / "two-findings.json"
    script.write_text(json.dumps(TWO_FINDINGS))
    merger = OneGroup()
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(
        two_pages(tmp_path),
        runner,
        connect[0],
        tmp_path,
        personas=CHROMIUM_PERSONAS,
        model=f"fake:{script}",
        merger=merger,
    )
    assert row.state == "finished", row.reason
    assert row.started_at is not None
    assert row.finished_at is not None
    assert row.reason == ""

    findings = await findings_of(row)
    scripted = [f for f in findings if f.source == "scripted"]
    assert CONSOLE_ERRORS in {f.title for f in scripted}
    assert {f.source for f in findings} == {"scripted", *CHROMIUM_PERSONAS}
    # The scripted checks report first, and each persona's findings keep the order it
    # reported them in.
    assert [f.order for f in findings] == list(range(len(findings)))
    assert findings[: len(scripted)] == scripted
    for persona in CHROMIUM_PERSONAS:
        assert [f.title for f in findings if f.source == persona] == [
            "Zebra crossing has no label",
            "Apple button does nothing",
        ]

    assert row.merge_status == "merged"
    (group,) = [g async for g in FindingGroup.objects.filter(run=row)]
    assert (group.title, group.kind, group.severity) == (
        "One problem, seen everywhere",
        "usability",
        "major",
    )
    assert {f.group_id for f in findings} == {group.pk}
    assert row.summary == "Everyone found the same thing."
    (prompt,) = merger.prompts
    assert prompt.startswith(OBSERVATIONS)
    assert len([line for line in prompt.splitlines() if line[:1].isdigit()]) == len(findings)

    for persona, record in (await personas_of(row)).items():
        assert (record.status, record.reason) == ("finished", "the tester called finish")
        assert (record.score, record.goal_reached, record.actions) == (4, "partly", 1)
        assert record.summary == "Two things went wrong."
        assert record.device == load_devices()[record.device].name
        steps = [s async for s in StepRow.objects.filter(persona=record).order_by("number")]
        assert [(s.number, s.tool, s.input) for s in steps] == [
            (1, "go", {"to": "/second"}),
            (2, "finish", steps[1].input),
        ]
        assert (steps[0].path_before, steps[0].path_after) == ("/", "/second")
        assert (steps[0].screenshot_before, steps[0].screenshot_after) == ("01", "02")
        report = report_of(tmp_path, row, persona)
        assert report["note"] == OBSERVATIONS
        assert [f["screenshots"] for f in report["findings"]] == [["02"], ["01"]]

    summary = json.loads((results_folder(tmp_path, row) / "summary.json").read_text())
    assert next(iter(summary)) == "note"
    assert summary["note"] == OBSERVATIONS
    assert [p["persona"] for p in summary["personas"]] == CHROMIUM_PERSONAS

    results = await sync_to_async(results_of)(row.id)
    assert next(iter(results)) == "note"
    assert results["note"] == OBSERVATIONS
    assert json.loads(json.dumps(results)) == results  # plain JSON, as the socket sends it
    assert results["run"]["id"] == row.id
    assert results["run"]["state"] == "finished"
    assert results["run"]["merge_status"] == "merged"
    assert results["run"]["summary"] == "Everyone found the same thing."
    assert [p["persona"] for p in results["personas"]] == CHROMIUM_PERSONAS
    assert [p["status"] for p in results["personas"]] == ["finished", "finished"]
    assert [f["id"] for f in results["findings"]] == [f.pk for f in findings]
    assert [f["title"] for f in results["findings"]] == [f.title for f in findings]
    assert results["groups"] == [
        {
            "id": group.pk,
            "title": "One problem, seen everywhere",
            "kind": "usability",
            "severity": "major",
            "findings": [f.pk for f in findings],
        }
    ]
    # Every screenshot a finding names is a file in the run's results folder.
    shots = [shot for f in results["findings"] for shot in f["screenshots"]]
    assert len(shots) >= len(findings)
    assert all((results_folder(tmp_path, row) / shot).is_file() for shot in shots)


async def test_results_are_read_in_one_transaction(tmp_path: Path) -> None:
    """The run, its personas, its groups and its findings are one snapshot: every query that
    reads them runs in the same transaction, so a run saving meanwhile cannot split them."""
    row = await make_run(two_pages(tmp_path), tmp_path)
    seen: list[bool] = []

    def watch(execute_query: Any, sql: str, params: Any, many: Any, context: Any) -> Any:
        if sql.startswith("SELECT"):
            seen.append(connection.in_atomic_block)
        return execute_query(sql, params, many, context)

    def read() -> dict[str, Any]:
        with connection.execute_wrapper(watch):
            return results_of(row.id)

    results = await sync_to_async(read)()
    assert results["run"]["id"] == row.id
    assert len(seen) >= 4  # the run, its charges, findings, personas and groups
    assert all(seen)


async def test_a_quick_run_runs_no_persona_and_makes_no_model_call(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_two_pages(app_server, LOGS_AN_ERROR)

    def no_model(*arguments: Any) -> Any:
        raise AssertionError("a quick run asked for a model")

    class NoMerge:
        async def complete(self, *arguments: Any) -> MergeReply:
            raise AssertionError("a quick run asked for a merge")

    monkeypatch.setattr(run, "model_from_spec", no_model)
    monkeypatch.setattr(run, "make_client", no_model)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(
        two_pages(tmp_path),
        runner,
        connect[0],
        tmp_path,
        personas=CHROMIUM_PERSONAS,
        mode="quick",
        merger=NoMerge(),
    )
    assert row.state == "finished", row.reason
    findings = await findings_of(row)
    assert findings
    assert {f.source for f in findings} == {"scripted"}
    assert CONSOLE_ERRORS in {f.title for f in findings}
    assert row.merge_status == "not run"
    # Persona rows belong to full runs: a quick run neither needs them nor leaves any.
    assert not await RunPersona.objects.filter(run=row).aexists()
    assert (await sync_to_async(results_of)(row.id))["personas"] == []
    assert [call[2] for call in runner.calls if call[0] == "start_app"] == [CHECKS_COPY]
    # The scripted checks open a context for each persona, so the browsers are sized for both.
    assert [call[3] for call in runner.calls if call[0] == "start_browsers"] == [2]
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert not await Charge.objects.filter(run=row).aexists()
    assert not await StepRow.objects.filter(persona__run=row).aexists()
    summary = json.loads((results_folder(tmp_path, row) / "summary.json").read_text())
    assert (summary["note"], summary["personas"], summary["cost_usd"]) == (OBSERVATIONS, [], 0)


async def test_personas_on_one_device_share_a_finding_but_not_a_screenshot(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server, LOGS_AN_ERROR)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(
        two_pages(tmp_path), runner, connect[0], tmp_path, personas=SAME_DEVICE, mode="quick"
    )
    assert row.state == "finished", row.reason
    # One finding for the one device, not one for each persona.
    (finding,) = [f for f in await findings_of(row) if f.title == CONSOLE_ERRORS]
    assert finding.device == "Pixel 7"
    assert finding.screenshots == [f"{CHECKS_COPY}/low-vision/check-pixel-7-01.jpg"]
    assert finding.steps == ["Open / on Pixel 7 as low-vision"]  # whose screenshot it has
    for persona in SAME_DEVICE:
        shot = results_folder(tmp_path, row) / CHECKS_COPY / persona / "check-pixel-7-01.jpg"
        assert shot.is_file()


async def test_cancelling_a_run_stops_its_personas_and_its_containers(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_two_pages(app_server)
    cancelled = asyncio.Event()
    ended: list[str] = []

    async def cancelled_in_its_loop(**options: Any) -> Any:
        cancelled.set()
        try:
            await asyncio.Event().wait()
        finally:
            ended.append(options["persona"].id)

    connect_browser = without_a_browser(monkeypatch)
    monkeypatch.setattr(run, "run_persona", cancelled_in_its_loop)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    async with asyncio.timeout(15):
        row = await run_row(
            two_pages(tmp_path), runner, connect_browser, tmp_path, cancelled=cancelled
        )
    assert (row.state, row.reason) == ("cancelled", CANCELLED)
    assert row.finished_at is not None
    assert ended == ["low-vision"]
    persona = (await personas_of(row))["low-vision"]
    assert (persona.status, persona.reason) == ("failed", CANCELLED)
    assert runner.ops().count("stop") == 1
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert list((tmp_path / "workspaces").iterdir()) == []


async def test_cancelling_a_run_closes_a_real_personas_browser_context(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a real local browser, the context a persona was using is closed when the run is
    cancelled in the persona's loop."""
    serve_two_pages(app_server)
    cancelled = asyncio.Event()
    contexts: list[Any] = []
    real_close = run._close

    async def recording_close(context: Any, browser: Any) -> None:
        contexts.append(context)
        await real_close(context, browser)

    async def cancelled_in_its_loop(**options: Any) -> Any:
        cancelled.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(run, "_close", recording_close)
    monkeypatch.setattr(run, "run_persona", cancelled_in_its_loop)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    async with asyncio.timeout(60):
        row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path, cancelled=cancelled)
    assert row.state == "cancelled"
    assert len(contexts) == 2  # the checks' context, then the persona's, which was cancelled
    for context in contexts:
        with pytest.raises(PlaywrightError):
            await context.new_page()  # a closed context opens no page
    assert runner.ops()[-2:] == ["stop", "hosts"]


async def cancelled_from_outside(
    tmp_path: Path,
    app_server: AppServer,
    monkeypatch: pytest.MonkeyPatch,
    runner: FakeRunner,
    *,
    asked: bool,
) -> Run:
    """Cancel `execute` itself while its persona loops, as the orchestrator does to the runs
    under way when it stops, with its event set first when `asked`, as a cancel that arrives
    at the same moment sets it. Returns the run's row once `execute` has raised."""
    serve_two_pages(app_server)
    looping = asyncio.Event()

    async def loops(**options: Any) -> Any:
        looping.set()
        await asyncio.Event().wait()

    connect_browser = without_a_browser(monkeypatch)
    monkeypatch.setattr(run, "run_persona", loops)
    row = await make_run(two_pages(tmp_path), tmp_path)
    cancelled = asyncio.Event()
    task = asyncio.create_task(
        execute(
            row.id,
            runner=runner,
            day=DaySpend(100.0, 0.0),
            cancelled=cancelled,
            connect=connect_browser,
            results=tmp_path / "results",
            workspaces=tmp_path / "workspaces",
        )
    )
    async with asyncio.timeout(15):
        await looping.wait()
        if asked:
            cancelled.set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    return await Run.objects.aget(id=row.id)


async def test_a_run_under_way_when_the_orchestrator_stops_fails(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clean stop, such as docker compose restart, records what a kill and the restart
    after it would: a failed run, not one somebody cancelled."""
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await cancelled_from_outside(tmp_path, app_server, monkeypatch, runner, asked=False)
    assert (row.state, row.reason) == ("failed", STOPPED)
    assert row.finished_at is not None
    persona = (await personas_of(row))["low-vision"]
    assert (persona.status, persona.reason) == ("failed", FAILED_FIRST)
    assert runner.ops().count("stop") == 1
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert list((tmp_path / "workspaces").iterdir()) == []


async def test_a_run_asked_to_stop_as_the_orchestrator_stops_is_cancelled(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await cancelled_from_outside(tmp_path, app_server, monkeypatch, runner, asked=True)
    assert (row.state, row.reason) == ("cancelled", CANCELLED)
    persona = (await personas_of(row))["low-vision"]
    assert (persona.status, persona.reason) == ("failed", CANCELLED)
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert list((tmp_path / "workspaces").iterdir()) == []


async def test_a_run_whose_day_is_spent_fails_before_preparing(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    day = DaySpend(5.0, 5.0)
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path, day=day)
    # The run never started, so it does not say a tester was stopped before it finished.
    assert (row.state, row.reason) == (
        "failed",
        "the day's spend ceiling of $5.00 had been reached before the run started",
    )
    assert "tester" not in row.reason
    assert "prepare" not in runner.ops()
    assert runner.ops() == ["stop", "hosts"]  # asked to stop all the same, as every run is
    assert row.started_at is None
    assert row.finished_at is not None
    assert list((tmp_path / "workspaces").iterdir()) == []
    assert connect[1] == []


async def test_a_full_run_fails_at_once_when_its_person_has_reached_their_ceiling(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    person = DaySpend(2.0, 2.0, name="this person's daily ceiling")
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    day = DaySpend(2.0, 2.0)  # reached too; the person's is named first
    row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path, day=day, person=person)
    assert (row.state, row.reason) == (
        "failed",
        "this person's daily ceiling of $2.00 had been reached before the run started",
    )
    assert "prepare" not in runner.ops()
    assert row.started_at is None


async def test_a_database_error_finding_the_persons_spend_fails_the_run_cleanly(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    async def people(run: str) -> DaySpend | None:
        raise DatabaseError("secret-marker-in-a-message")

    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path, people=people)
    assert (row.state, row.reason) == ("failed", PERSON_UNKNOWN)
    assert "secret-marker" not in row.reason
    assert row.started_at is None
    assert runner.ops() == ["stop", "hosts"]
    assert list((tmp_path / "workspaces").iterdir()) == []


async def test_a_person_whose_ceiling_is_zero_fails_the_run_cleanly(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    await Person.objects.acreate(
        github_id=7, login="p", checked_at=timezone.now(), day_ceiling_usd=Decimal(0)
    )
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    row = await make_run(two_pages(tmp_path), tmp_path)
    await Run.objects.filter(id=row.id).aupdate(started_by=7)
    await execute(
        row.id,
        runner=runner,
        day=DaySpend(100.0, 0.0),
        people=PersonSpends().of,
        cancelled=asyncio.Event(),
        connect=connect[0],
        results=tmp_path / "results",
        workspaces=tmp_path / "workspaces",
        budget=Budget(max_actions=8, max_seconds=120),
    )
    found = await Run.objects.aget(id=row.id)
    assert (found.state, found.reason) == ("failed", PERSON_UNKNOWN)
    assert runner.ops() == ["stop", "hosts"]
    assert list((tmp_path / "workspaces").iterdir()) == []


async def test_a_quick_run_still_runs_when_the_day_is_spent(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server, LOGS_AN_ERROR)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(
        two_pages(tmp_path), runner, connect[0], tmp_path, mode="quick", day=DaySpend(5.0, 5.0)
    )
    assert row.state == "finished", row.reason
    findings = await findings_of(row)
    assert CONSOLE_ERRORS in {f.title for f in findings}
    assert {f.source for f in findings} == {"scripted"}


async def test_the_run_moves_through_its_stages(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each stage is on the run's row while it lasts. The checks end before any persona
    starts, and with no merge client given, a fake model's run merges with the fake one."""
    serve_two_pages(app_server, LOGS_AN_ERROR)
    seen: list[tuple[str, str]] = []

    async def state() -> str:
        return (await Run.objects.aget()).state

    class Watching(FakeRunner):
        async def prepare(self, *arguments: Any) -> str | None:
            seen.append(("prepare", await state()))
            return await super().prepare(*arguments)

        async def start_browsers(self, run_id: str, assets: Sequence[str], personas: int) -> str:
            seen.append(("start_browsers", await state()))
            return await super().start_browsers(run_id, assets, personas)

        async def stop(self, run_id: str) -> None:
            seen.append(("stop", await state()))
            await super().stop(run_id)

    real_checks, real_persona, real_merge = check_pages, run_persona, merge

    async def checks(*arguments: Any, **options: Any) -> Any:
        seen.append(("checks", await state()))
        return await real_checks(*arguments, **options)

    async def persona(**options: Any) -> Any:
        record = await RunPersona.objects.aget(persona=options["persona"].id)
        scripted = await FindingRow.objects.filter(source="scripted").acount()
        seen.append(("persona", f"{await state()}, {record.status}, {scripted} scripted"))
        return await real_persona(**options)

    async def merging(findings: Any, *, client: Any, spend: Any) -> Any:
        seen.append(("merge", f"{await state()}, {type(client).__name__}"))
        return await real_merge(findings, client=client, spend=spend)

    monkeypatch.setattr(run, "check_pages", checks)
    monkeypatch.setattr(run, "run_persona", persona)
    monkeypatch.setattr(run, "merge", merging)
    runner = Watching(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert row.state == "finished", row.reason
    scripted = len([f for f in await findings_of(row) if f.source == "scripted"])
    assert seen == [
        ("prepare", "preparing"),
        ("start_browsers", "preparing"),
        ("checks", "checking"),
        ("persona", f"running, running, {scripted} scripted"),
        ("merge", "merging, FakeMergeClient"),
        ("stop", "merging"),  # finished once its containers are gone
    ]
    assert scripted > 0
    assert row.merge_status == "merged"


async def test_a_runs_own_model_merges_its_findings(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_two_pages(app_server)
    connect_browser = without_a_browser(monkeypatch)
    made: list[tuple[object, str]] = []
    client = object()

    class Recording:
        def __init__(self, client: object, model: str) -> None:
            made.append((client, model))

        async def complete(self, system: str, prompt: str, schema: dict[str, Any]) -> MergeReply:
            return await FakeMergeClient().complete(system, prompt, schema)

    async def finds(**options: Any) -> PersonaReport:
        persona, device = options["persona"].id, options["device"].name
        found = Finding("A label is missing", "minor", "/", (), "", "", (), persona, device)
        return PersonaReport(persona, device, "finished", "done", 7, "yes", "", [found], 1, 0, 1)

    monkeypatch.setattr(run, "run_persona", finds)
    keys: list[str] = []

    def make(api_key: str) -> object:
        keys.append(api_key)
        return client

    monkeypatch.setattr(run, "make_client", make)
    monkeypatch.setattr(run, "AnthropicMergeClient", Recording)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(
        two_pages(tmp_path),
        runner,
        connect_browser,
        tmp_path,
        model="claude-sonnet-5-5",
        api_key=lambda: A_KEY,
    )
    assert made == [(client, "claude-sonnet-5-5")]
    assert keys == [A_KEY]
    assert row.merge_status == "merged"
    (group,) = [g async for g in FindingGroup.objects.filter(run=row)]
    assert group.title == "A label is missing"


async def test_a_run_uses_the_key_from_the_file_as_it_starts(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key is read as each run starts, so one replaced between two runs reaches the
    second, for the testers' client and the merge's."""
    serve_two_pages(app_server)
    connect_browser = without_a_browser(monkeypatch)
    keys = tmp_path / "keys"
    seen: list[tuple[str, str]] = []

    async def finds(**options: Any) -> PersonaReport:
        persona, device = options["persona"].id, options["device"].name
        return PersonaReport(persona, device, "finished", "done", 7, "yes", "", [], 1, 0, 1)

    def made_from(spec: str, api_key: str | None = None) -> Any:
        seen.append(("tester", str(api_key)))
        return object()

    def make(api_key: str) -> object:
        seen.append(("merge", api_key))
        return object()

    class NoMerge:
        def __init__(self, client: object, model: str) -> None:
            pass

        async def complete(self, *arguments: Any) -> MergeReply:
            return await FakeMergeClient().complete(*arguments)

    monkeypatch.setattr(run, "run_persona", finds)
    monkeypatch.setattr(run, "model_from_spec", made_from)
    monkeypatch.setattr(run, "make_client", make)
    monkeypatch.setattr(run, "AnthropicMergeClient", NoMerge)

    def read_key() -> str | None:
        found = anthropic_key.read(keys, {})
        return found[0] if found else None

    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    first, second = f"{A_KEY}-first", f"{A_KEY}-second"
    folder = two_pages(tmp_path)
    for text in (first, second):
        anthropic_key.save(keys, text)
        await run_row(
            folder,
            runner,
            connect_browser,
            tmp_path,
            model="claude-sonnet-5-5",
            api_key=read_key,
        )
    assert seen == [("tester", first), ("merge", first), ("tester", second), ("merge", second)]


async def test_a_full_run_with_no_key_as_it_starts_fails_without_starting(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_two_pages(app_server)
    connect_browser = without_a_browser(monkeypatch)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(
        two_pages(tmp_path),
        runner,
        connect_browser,
        tmp_path,
        model="claude-sonnet-5-5",
        api_key=lambda: None,
    )
    assert row.state == "failed"
    assert "no Anthropic API key" in row.reason
    assert row.started_at is None


async def test_a_merge_that_cannot_start_leaves_the_findings_ungrouped(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No client for the run's model, such as with no key: the run still finishes."""
    serve_two_pages(app_server)
    connect_browser = without_a_browser(monkeypatch)

    async def finds(**options: Any) -> PersonaReport:
        persona, device = options["persona"].id, options["device"].name
        found = Finding("A label is missing", "minor", "/", (), "", "", (), persona, device)
        return PersonaReport(persona, device, "finished", "done", 7, "yes", "", [found], 1, 0, 1)

    def no_key(api_key: str) -> Any:
        raise RuntimeError("no API key in this test")

    monkeypatch.setattr(run, "run_persona", finds)
    monkeypatch.setattr(run, "make_client", no_key)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(
        two_pages(tmp_path),
        runner,
        connect_browser,
        tmp_path,
        model="claude-sonnet-5-5",
        api_key=lambda: A_KEY,
    )
    assert (row.state, row.merge_status) == ("finished", "failed")
    assert not await FindingGroup.objects.filter(run=row).aexists()
    assert [f.group_id for f in await findings_of(row)] == [None]


async def test_a_workspace_the_run_cannot_read_fails_it_before_the_runner_prepares(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    row = await make_run(two_pages(tmp_path), tmp_path)
    (tmp_path / "workspaces" / row.id / "footfall.toml").write_text('name = "Two pages"\n')
    await execute(
        row.id,
        runner=runner,
        day=DaySpend(100.0, 0.0),
        cancelled=asyncio.Event(),
        connect=connect[0],
        results=tmp_path / "results",
        workspaces=tmp_path / "workspaces",
    )
    row = await Run.objects.aget(id=row.id)
    assert row.state == "failed"
    assert row.reason.startswith("The manifest or brief has problems:")
    assert runner.ops() == ["stop", "hosts"]
    assert list((tmp_path / "workspaces").iterdir()) == []
    (persona,) = (await personas_of(row)).values()
    assert (persona.status, persona.reason) == ("failed", run.FAILED_FIRST)


async def github_run(tmp_path: Path, **fields: Any) -> Run:
    """A queued quick run of a repository on GitHub, with no workspace, as `start_from_github`
    leaves it."""
    return await Run.objects.acreate(
        mode="quick",
        app_name="Two pages",
        source="",
        brief="default",
        model=FINISHES,
        persona_ids=["low-vision"],
        cost_ceiling_usd=1.0,
        repository="Negroni-Venture-Studios/shop",
        ref="trunk",
        commit="7c2e91d0a4b8365f1e0d9c7b2a4856f3e1d0c9b8",
        started_by=7,
        **fields,
    )


async def execute_with(row: Run, tmp_path: Path, runner: FakeRunner, fetch: Any) -> Run:
    await execute(
        row.id,
        runner=runner,
        day=DaySpend(100.0, 0.0),
        cancelled=asyncio.Event(),
        results=tmp_path / "results",
        workspaces=tmp_path / "workspaces",
        fetch=fetch,
    )
    return await Run.objects.aget(id=row.id)


async def test_a_run_from_github_is_unpacked_before_it_prepares(tmp_path: Path) -> None:
    folder = two_pages(tmp_path)
    fetched: list[tuple[str, Path]] = []

    async def fetch(run_id: str, workspace: Path) -> None:
        fetched.append((run_id, workspace))
        shutil.copytree(folder, workspace)

    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    runner.fail["prepare"] = RunnerError("stopped after prepare")
    row = await execute_with(await github_run(tmp_path), tmp_path, runner, fetch)
    assert fetched == [(row.id, tmp_path / "workspaces" / row.id)]
    assert "footfall.toml" in runner.workspace_files
    assert runner.ops()[0] == "prepare"
    assert (row.state, row.reason) == ("failed", "stopped after prepare")


async def test_a_failed_fetch_fails_the_run_with_its_reason_and_leaves_no_workspace(
    tmp_path: Path,
) -> None:
    async def fetch(run_id: str, workspace: Path) -> None:
        workspace.mkdir(parents=True)
        (workspace / "half.txt").write_text("not all of it")
        raise FetchFailed("GitHub did not send the files at 7c2e91d.")

    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    row = await execute_with(await github_run(tmp_path), tmp_path, runner, fetch)
    assert (row.state, row.reason) == ("failed", "GitHub did not send the files at 7c2e91d.")
    assert row.finished_at is not None
    assert runner.ops() == ["stop", "hosts"]
    assert list((tmp_path / "workspaces").iterdir()) == []


async def test_a_run_from_github_with_no_fetch_fails_loudly(tmp_path: Path) -> None:
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    row = await execute_with(await github_run(tmp_path), tmp_path, runner, None)
    assert (row.state, row.reason) == ("failed", "RuntimeError")
    assert runner.ops() == ["stop", "hosts"]
    assert not list((tmp_path / "workspaces").glob("*"))


async def test_a_local_run_never_fetches(tmp_path: Path) -> None:
    fetched: list[str] = []

    async def fetch(run_id: str, workspace: Path) -> None:
        fetched.append(run_id)

    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    runner.fail["prepare"] = RunnerError("stopped after prepare")
    row = await make_run(two_pages(tmp_path), tmp_path, mode="quick")
    row = await execute_with(row, tmp_path, runner, fetch)
    assert fetched == []
    assert row.reason == "stopped after prepare"


async def test_scripted_checks_that_never_end_fail_the_run_at_their_hard_limit(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_two_pages(app_server)
    connect_browser = without_a_browser(monkeypatch)
    monkeypatch.setattr(run, "check_pages", forever)
    monkeypatch.setattr(run, "PAGE_TIMEOUT", 0.1)
    monkeypatch.setattr(run, "BROWSER_ALLOWANCE", 0.2)  # a hard limit of 1 * 3 * 0.1 + 0.2 s
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    async with asyncio.timeout(15):  # a bound for this test, should the checks keep none
        row = await run_row(two_pages(tmp_path), runner, connect_browser, tmp_path)
    assert row.state == "failed"
    assert row.reason == (
        "the scripted checks on Pixel 7 ran past their hard limit of 0.5 s, so Footfall "
        "stopped the run"
    )
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert (await personas_of(row))["low-vision"].status == "failed"


async def test_an_unexpected_error_in_a_stage_is_logged_by_class_and_frames_not_message(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve_two_pages(app_server)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    runner.fail["start_browsers"] = ZeroDivisionError("the-hush-hush-message")
    row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert (row.state, row.reason) == ("failed", "ZeroDivisionError")
    failure = next(r for r in caplog.records if "ZeroDivisionError" in r.getMessage())
    assert "_maybe_fail" in failure.getMessage()  # a frame of the function that failed
    assert "the-hush-hush-message" not in caplog.text


async def test_an_unexpected_error_before_the_stages_is_logged_the_same_way(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_load(*arguments: Any) -> Any:
        raise KeyError("-".join(["the", "other", "hush"]))

    monkeypatch.setattr(run, "_load", broken_load)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert (row.state, row.reason) == ("failed", "KeyError")
    failure = next(r for r in caplog.records if "KeyError" in r.getMessage())
    assert "broken_load" in failure.getMessage()
    assert "the-other-hush" not in caplog.text


async def test_a_charge_that_cannot_be_saved_fails_the_run(
    tmp_path: Path,
    app_server: AppServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A row that cannot be saved is never dropped in silence."""
    serve_two_pages(app_server)
    connect_browser = without_a_browser(monkeypatch)

    async def spends(**options: Any) -> Any:
        options["spend"].add(options["persona"].id, 0.5, "model-x", Usage(1, 1, 0, 0))
        raise CaptureError("the page could not be read")

    def unsaved(*arguments: Any) -> None:
        raise DatabaseError("database disk image is malformed")

    monkeypatch.setattr(run, "run_persona", spends)
    monkeypatch.setattr(run, "save_charge", unsaved)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(two_pages(tmp_path), runner, connect_browser, tmp_path)
    assert (row.state, row.reason) == (
        "failed",
        "a row of the run could not be saved (DatabaseError)",
    )
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert not await Charge.objects.filter(run=row).aexists()
    # The class was logged, and not the database's message, which can quote the row.
    assert "a row of the run could not be saved (DatabaseError)" in caplog.text
    assert "malformed" not in caplog.text


def exported_checks(tmp_path: Path, files: bool) -> Path:
    """Export a run's folder holding the checks of one persona, empty or with a screenshot,
    into a prepared results folder, and tidy it as a failed run does. Returns the folder."""
    source = tmp_path / "source"
    (source / CHECKS_COPY / "low-vision").mkdir(parents=True)
    if files:
        (source / CHECKS_COPY / "low-vision" / "check-01.jpg").write_bytes(b"shot")
    out = tmp_path / "failed-out"
    results = export.prepare_results(out, ["low-vision"], two_pages(tmp_path))
    try:
        export.export_run(source, results)
        results.tidy()
    finally:
        results.close()
    return out


def test_personas_the_instance_chose_get_their_folders_once_they_are_known(
    tmp_path: Path,
) -> None:
    out = tmp_path / "chosen-out"
    (out / "skims").mkdir(parents=True)
    results = export.prepare_results(out, [], two_pages(tmp_path))
    try:
        with pytest.raises(OutputError, match="skims already exists"):
            results.add_personas(["one-handed", "skims"])
        results.add_personas(["one-handed", "one-handed"])
        assert sorted(results.personas) == ["one-handed"]
    finally:
        results.close()
    assert sorted(p.name for p in out.iterdir()) == ["one-handed", "skims"]


def test_a_failed_run_leaves_no_empty_checks_folder_to_block_the_next(tmp_path: Path) -> None:
    out = exported_checks(tmp_path, files=False)
    assert list(out.iterdir()) == []
    # The next run into the same folder is not refused.
    export.prepare_results(out, [], two_pages(tmp_path / "again")).close()


def test_a_failed_run_keeps_the_checks_screenshots_as_it_keeps_a_personas_files(
    tmp_path: Path,
) -> None:
    out = exported_checks(tmp_path, files=True)
    assert (out / CHECKS_COPY / "low-vision" / "check-01.jpg").read_bytes() == b"shot"


async def test_a_stop_that_fails_on_a_failing_run_is_logged_by_class_alone(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve_two_pages(app_server)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    runner.fail["prepare"] = RunnerError("prepare went wrong")
    runner.fail["stop"] = RunnerError("could not stop " + "/the/path/the/seed/named")
    row = await run_row(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert (row.state, row.reason) == ("failed", "prepare went wrong")  # the first error
    (logged,) = [r for r in caplog.records if "could not stop run" in r.getMessage()]
    assert logged.getMessage() == f"could not stop run {row.id} (RunnerError)"
    assert logged.exc_info is None
    assert "the/seed/named" not in caplog.text
    assert "Traceback" not in caplog.text


class Interrupt(BaseException):
    """What KeyboardInterrupt and SystemExit are to `except Exception`: not caught by it. A
    stand-in, since a real KeyboardInterrupt would stop the test run itself."""


async def test_an_interrupt_in_a_stage_still_stops_the_run_and_propagates(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_two_pages(app_server)
    connect_browser = without_a_browser(monkeypatch)

    async def interrupted(**options: Any) -> Any:
        raise Interrupt

    monkeypatch.setattr(run, "run_persona", interrupted)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await make_run(two_pages(tmp_path), tmp_path)
    with pytest.raises(Interrupt):
        await execute(
            row.id,
            runner=runner,
            day=DaySpend(100.0, 0.0),
            cancelled=asyncio.Event(),
            connect=connect_browser,
            results=tmp_path / "results",
            workspaces=tmp_path / "workspaces",
        )
    row = await Run.objects.aget(id=row.id)
    assert (row.state, row.reason) == ("failed", "Interrupt")
    assert row.finished_at is not None
    assert runner.ops().count("stop") == 1
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert (await personas_of(row))["low-vision"].status == "failed"
    assert list((tmp_path / "workspaces").iterdir()) == []


async def test_a_run_that_lost_a_row_makes_no_merge_call(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row lost before the merge fails the run at the stage boundary, before a paid call."""
    serve_two_pages(app_server)
    connect_browser = without_a_browser(monkeypatch)

    async def spends(**options: Any) -> Any:
        options["spend"].add(options["persona"].id, 0.5, "model-x", Usage(1, 1, 0, 0))
        return PersonaReport(
            persona=options["persona"].id,
            device=options["device"].name,
            status="finished",
            reason="the tester called finish",
            score=5,
            goal_reached="yes",
            summary="Done.",
            findings=[
                Finding(
                    title="A button does nothing",
                    severity="minor",
                    page="/",
                    steps=("Tap it",),
                    expected="It works",
                    actual="Nothing happens",
                    screenshots=(),
                    source=options["persona"].id,
                    device=options["device"].name,
                )
            ],
            actions=0,
            cost_usd=0.5,
            seconds=1.0,
        )

    def unsaved(*arguments: Any) -> None:
        raise DatabaseError("database disk image is malformed")

    merger = OneGroup()
    monkeypatch.setattr(run, "run_persona", spends)
    monkeypatch.setattr(run, "save_charge", unsaved)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await run_row(two_pages(tmp_path), runner, connect_browser, tmp_path, merger=merger)
    assert (row.state, row.reason) == (
        "failed",
        "a row of the run could not be saved (DatabaseError)",
    )
    assert merger.prompts == []
    assert row.merge_status == "not run"


async def test_existing_results_are_never_overwritten(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    (tmp_path / "out" / "low-vision").mkdir(parents=True)
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(OutputError, match="already"):
        await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert runner.calls == []


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("summary.json", "dangling"),
        ("summary.json", "file"),
        ("low-vision", "dangling"),
        ("low-vision", "folder"),
    ],
)
async def test_a_link_where_results_go_is_refused_before_the_run(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]], name: str, kind: str
) -> None:
    # A tested branch can track a link where the results go, when they go inside its folder.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    target = elsewhere / "planted-by-the-branch"
    if kind == "file":
        target.write_text("left alone")
    elif kind == "folder":
        target.mkdir()
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / name).symlink_to(target)
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(OutputError, match="is a link"):
        await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert runner.calls == []
    if kind == "dangling":
        assert list(elsewhere.iterdir()) == []
    elif kind == "file":
        assert target.read_text() == "left alone"
    else:
        assert list(target.iterdir()) == []


async def test_a_results_folder_that_is_a_link_is_refused_before_the_run(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    target = tmp_path / "elsewhere" / "planted-by-the-branch"
    target.mkdir(parents=True)
    (tmp_path / "out").symlink_to(target)
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(OutputError, match="is a link"):
        await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert runner.calls == []
    assert list(target.iterdir()) == []


async def test_a_link_the_branch_commits_outside_the_tested_folder_is_refused_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Part B, Minor 4, as the reviewer reproduced it: testing a subfolder, with --out
    x/results from the top of the checkout, followed a link x the branch commits outside the
    subfolder. The branch decides the whole checkout, so links are refused anywhere in its
    worktree, not only in the folder tested."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    top = tmp_path / "checkout"
    two_pages(top)  # the app, in checkout/app
    (top / "x").symlink_to(elsewhere)
    git(top, "init", "-q")
    commit_all(top)
    monkeypatch.chdir(top)

    async def no_browsers(engine: str, endpoint: str) -> Browser:
        raise BrowserConnectError("not reached in this test")

    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(OutputError, match="is a link"):
        await run_folder(
            top / "app", runner, no_browsers, tmp_path, all_files=False, out=Path("x") / "results"
        )
    assert runner.calls == []
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize("git", ["refuses", "missing"])
async def test_a_checkout_git_will_not_read_is_still_found_by_its_git_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, git: str
) -> None:
    """Fix round 2, Minor 3: with --all-files, git may refuse the repository, as it does one
    another user owns, and the check fell back to the tested folder, so a link the branch
    commits between that folder and the checkout's top was followed again. Without git's
    answer, the nearest folder above that holds a `.git` is the top."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    top = tmp_path / "checkout"
    two_pages(top)
    (top / "x").symlink_to(elsewhere)
    git_folder = top / ".git"
    git_folder.mkdir()  # git is not asked to read it here
    monkeypatch.chdir(top)
    if git == "missing":
        monkeypatch.setattr(shutil, "which", lambda name: None)
    else:
        real = workspace._run_git

        def refusing(git: str, folder: Path, arguments: Sequence[str], **options: Any) -> bytes:
            if "--show-toplevel" in arguments:
                raise LocalRunError("git cannot read the files (fatal: detected dubious ownership)")
            return real(git, folder, arguments, **options)

        monkeypatch.setattr(workspace, "_run_git", refusing)
    assert workspace.worktree_top(top / "app") == top.resolve()
    with pytest.raises(OutputError, match="is a link"):
        export.prepare_results(Path("x") / "results", [], workspace.worktree_top(top / "app"))
    assert list(elsewhere.iterdir()) == []


async def test_a_tested_folder_reached_through_a_link_in_its_checkout_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 3's observation: the branch can commit the tested folder, or one between it and
    the checkout's top, as a link out of the checkout. Every path that resolved the folder
    then lost the checkout, and links above the results were followed. The folder's path
    is walked as given, and a link inside a checkout on the way is refused."""
    outside = tmp_path / "outside"
    two_pages(outside)  # outside/app, where the branch's link leads
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    top = tmp_path / "checkout"
    top.mkdir()
    (top / "app").symlink_to(outside / "app")
    (top / "x").symlink_to(elsewhere)
    git(top, "init", "-q")
    commit_all(top)
    monkeypatch.chdir(top)

    async def no_browsers(engine: str, endpoint: str) -> Browser:
        raise BrowserConnectError("not reached in this test")

    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(LocalRunError, match="link") as refused:
        await run_folder(top / "app", runner, no_browsers, tmp_path, out=Path("x") / "results")
    assert '"app"' in str(refused.value)
    assert runner.calls == []
    assert list(elsewhere.iterdir()) == []
    workspace.refuse_a_link_into(outside / "app")  # the control: named by its own path


@pytest.fixture
def search_only(tmp_path: Path) -> Iterator[Path]:
    """A folder its owner may search and write in but not read, mode 0o311, as a shared
    drop folder can be."""
    if os.geteuid() == 0:
        pytest.skip("root reads every folder, whatever its mode")
    locked = tmp_path / "locked"
    (locked / "work").mkdir(parents=True)
    locked.chmod(0o311)
    try:
        yield locked
    finally:
        locked.chmod(0o700)


@pytest.mark.parametrize("relative", [False, True])
def test_results_need_only_search_permission_on_the_folders_above_them(
    tmp_path: Path, search_only: Path, monkeypatch: pytest.MonkeyPatch, relative: bool
) -> None:
    """Part B, Minor 5: --out needed read permission on every folder above it, so under a
    folder its owner may only search an absolute --out was refused, and a relative one of
    two parts or more raised a raw PermissionError. Search is all a path needs."""
    tested = two_pages(tmp_path)
    if relative:
        monkeypatch.chdir(search_only / "work")
        out = Path("a") / "out"
    else:
        out = search_only / "a" / "out"
    folder = export.open_results(out, tested)
    try:
        folder.write("summary.json", b"{}")
    finally:
        folder.close()
    assert (search_only / ("work" if relative else "") / "a" / "out" / "summary.json").exists()


def test_a_parent_that_cannot_be_opened_on_the_way_up_is_an_output_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno as errors

    real_open = os.open

    def refusing(path: Any, *args: Any, **kwargs: Any) -> int:
        if path == "..":
            raise OSError(errors.EIO, "Input/output error")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", refusing)
    with pytest.raises(OutputError, match="Input/output error"):
        export.open_results(tmp_path / "out-7140", two_pages(tmp_path))


@pytest.mark.usefixtures("no_umask")
def test_results_are_made_for_their_owner_alone(tmp_path: Path) -> None:
    out = tmp_path / "new" / "out"
    results = export.prepare_results(out, ["low-vision"], two_pages(tmp_path))
    try:
        run._write_json(results.out, "summary.json", {"run": "r"}, frozenset())
        # Each way `footfall test` writes in a persona's folder: the report, the trace's
        # lines, and the screenshots' folder and the screenshots in it (part B, Minor 9).
        persona = results.personas["low-vision"]
        run._write_json(persona, "report.json", {"persona": "low-vision"}, frozenset())
        persona.append("trace.jsonl", b"{}\n")
        screenshots = persona.make("screenshots")
        try:
            screenshots.write("01.jpg", b"\xff\xd8\xff")
        finally:
            screenshots.close()
    finally:
        results.close()
    made = (
        tmp_path / "new",
        out,
        out / "low-vision",
        out / "summary.json",
        out / "low-vision" / "report.json",
        out / "low-vision" / "trace.jsonl",
        out / "low-vision" / "screenshots",
        out / "low-vision" / "screenshots" / "01.jpg",
    )
    modes = {path.name: stat.S_IMODE(path.stat().st_mode) for path in made}
    assert modes == {
        "new": 0o700,
        "out": 0o700,
        "low-vision": 0o700,
        "summary.json": 0o600,
        "report.json": 0o600,
        "trace.jsonl": 0o600,
        "screenshots": 0o700,
        "01.jpg": 0o600,
    }


async def test_a_link_above_the_results_inside_the_tested_folder_is_refused(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    # The tested branch tracks a link where a folder above the results would be.
    folder = two_pages(tmp_path)
    target = tmp_path / "elsewhere" / "planted-by-the-branch"
    target.mkdir(parents=True)
    (folder / "results").symlink_to(target)
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(OutputError, match="is a link"):
        await run_folder(folder, runner, connect[0], tmp_path, out=folder / "results" / "run")
    assert runner.calls == []
    assert list(target.iterdir()) == []


def test_a_link_above_the_results_outside_the_tested_folder_is_followed(tmp_path: Path) -> None:
    # The operator's own links, such as /var or /tmp on a Mac, or a home folder that is a
    # link, lie outside the folder under test.
    real = tmp_path / "real-results-parent"
    real.mkdir()
    (tmp_path / "linked").symlink_to(real)
    out = tmp_path / "linked" / "deeper" / "out"
    export.prepare_results(out, ["low-vision"], two_pages(tmp_path)).close()
    assert (real / "deeper" / "out" / "low-vision").is_dir()


async def test_a_link_swapped_in_after_the_check_moves_no_result(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
) -> None:
    serve_two_pages(app_server)
    out = tmp_path / "out"
    targets = [tmp_path / "elsewhere" / name for name in ("planted-folder", "planted-out")]
    for target in targets:
        target.mkdir(parents=True)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    real_prepare = runner.prepare

    async def prepare(*arguments: Any) -> None:
        # Once Footfall has made the results folders, links take the place of both.
        (out / "low-vision").rename(tmp_path / "moved-grace")
        (out / "low-vision").symlink_to(targets[0])
        out.rename(tmp_path / "moved-out")
        out.symlink_to(targets[1])
        await real_prepare(*arguments)

    runner.prepare = prepare  # type: ignore[method-assign,assignment]
    (report,) = await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert report.status == "finished"
    assert [list(target.iterdir()) for target in targets] == [[], []]
    assert sorted(p.name for p in (tmp_path / "moved-out").iterdir()) == [
        CHECKS_COPY,
        "low-vision",
        "summary.json",
    ]
    moved = sorted(p.name for p in (tmp_path / "moved-grace").iterdir())
    assert moved == ["report.json", "screenshots", "trace.jsonl"]


def test_a_results_file_is_never_written_through_a_link(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere" / "planted-by-the-branch.json"
    target.parent.mkdir()
    (tmp_path / "report.json").symlink_to(target)
    folder = Folder.at(tmp_path)
    try:
        with pytest.raises(FileExistsError):
            run._write_json(folder, "report.json", {"summary": "s"}, frozenset())
    finally:
        folder.close()
    assert not target.exists()


async def test_a_bad_manifest_starts_nothing(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    folder = two_pages(tmp_path, MANIFEST.replace('runtime = "python3.13"', 'runtime = "cobol"'))
    with pytest.raises(ManifestError):
        await run_folder(folder, runner, connect[0], tmp_path)
    assert runner.calls == []
    assert not (tmp_path / "workspaces").exists()


async def test_footfall_test_with_out_and_no_personas_named_writes_the_instances_personas(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server)
    await InstanceSettings.objects.acreate(default_personas=CHROMIUM_PERSONAS)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    reports = await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path, personas=[])
    assert [r.persona for r in reports] == CHROMIUM_PERSONAS
    out = tmp_path / "out"
    for persona in CHROMIUM_PERSONAS:
        assert json.loads((out / persona / "report.json").read_text())["status"] == "finished"


async def test_a_persona_folder_in_out_that_the_instance_chose_is_refused_without_overwriting(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    """With no personas named, the folders can be made only once the run says which ran, so
    a folder already there is found after the run; nothing in it is overwritten."""
    serve_two_pages(app_server)
    await InstanceSettings.objects.acreate(default_personas=CHROMIUM_PERSONAS)
    (tmp_path / "out" / "low-vision").mkdir(parents=True)
    (tmp_path / "out" / "low-vision" / "mine.txt").write_text("keep")
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    with pytest.raises(OutputError, match="low-vision already exists"):
        await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path, personas=[])
    assert (tmp_path / "out" / "low-vision" / "mine.txt").read_text() == "keep"
    assert not (tmp_path / "out" / "low-vision" / "report.json").exists()


async def test_the_results_folder_is_left_out_of_the_copy(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server)
    folder = two_pages(tmp_path)
    (folder / "results" / "old").mkdir(parents=True)
    (folder / "results" / "old" / "report.json").write_text("{}")
    (folder / "link").symlink_to("/etc/hosts")
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    await run_folder(folder, runner, connect[0], tmp_path, out=folder / "results")
    # A link is copied as a link, never as the host file it points at.
    assert runner.workspace_files == [
        "footfall.toml",
        "footfall/briefs/default.md",
        "link -> /etc/hosts",
        "serve.py",
    ]


# ---------------------------------------------------------------- signing in


class LocalRunner(FakeRunner):
    """Runs the app's seed and copies as local processes on 127.0.0.1, as containers would."""

    def __init__(self, base: Path) -> None:
        super().__init__(lambda copy: "")
        self.base = base
        self.processes: list[subprocess.Popen[bytes]] = []
        self.ports: dict[str, int] = {}

    async def prepare(
        self,
        run_id: str,
        workspace: Path,
        runtime: str,
        install: str | None,
        seed: str | None,
        egress: Sequence[str],
        env: Mapping[str, str],
    ) -> None:
        await super().prepare(run_id, workspace, runtime, install, seed, egress, env)
        prepared = self.base / "prepared"
        shutil.copytree(workspace, prepared)
        done = subprocess.run(
            [sys.executable, "seed.py"],
            cwd=prepared,
            env={"PATH": "/usr/bin:/bin", **env},
            capture_output=True,
            check=False,
            timeout=60,
        )
        assert done.returncode == 0, done.stderr

    async def start_app(
        self, run_id: str, copy: str, start: str, port: int, egress: Sequence[str]
    ) -> str:
        self.calls.append(("start_app", run_id, copy, start, port, tuple(egress)))
        folder = self.base / "copies" / copy
        shutil.copytree(self.base / "prepared", folder)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            free = sock.getsockname()[1]
        self.processes.append(
            subprocess.Popen(
                [sys.executable, "serve.py"],
                cwd=folder,
                env={"PATH": "/usr/bin:/bin", "PORT": str(free)},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
        return f"127.0.0.1:{free}"

    def close(self) -> None:
        for process in self.processes:
            process.terminate()
            process.wait(timeout=10)


@pytest.fixture
def demo_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "tiny-tasks"
    shutil.copytree(DEMO, folder, ignore=shutil.ignore_patterns("*.sqlite3*", "__pycache__"))
    brief = folder / "footfall" / "briefs" / "signed-out.md"
    brief.write_text('+++\nstart = "signed-out"\n+++\n\nSign in and look at your list.\n')
    return folder


def with_codes(folder: Path) -> Path:
    """`folder`, its manifest changed to say the app asks for an authenticator code after the
    password, in the field and with the button that the demo app's code step has."""
    manifest = folder / "footfall.toml"
    text = manifest.read_text()
    line = 'submit = "Sign in"\n'
    assert text.count(line) == 1
    manifest.write_text(
        text.replace(line, line + 'code_label = "Authenticator code"\ncode_submit = "Verify"\n')
    )
    return folder


@pytest.fixture
def local_runner(tmp_path: Path) -> Iterator[LocalRunner]:
    runner = LocalRunner(tmp_path / "local-runner")
    try:
        yield runner
    finally:
        runner.close()


ACCOUNT = re.compile(r"the username (\S+) and the password (\S+)\.")


def latest_screen(messages: list[dict[str, Any]]) -> str:
    content = messages[-1]["content"]
    first = content[0]
    return str(first["content"][0]["text"] if first["type"] == "tool_result" else first["text"])


class SigningInTester:
    """A scripted tester that signs in with the account it was given, then reports the password.

    It reads the username and password from the first message, as a model would, and finds
    the fields on each screen by their names.
    """

    def __init__(self) -> None:
        self.turns = 0
        self.first: list[dict[str, Any]] = []
        self.systems: list[str] = []
        self.screens: list[str] = []

    async def turn(
        self, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]
    ) -> ModelTurn:
        self.turns += 1
        self.systems.append(system)
        self.first = messages[0]["content"]
        screen = latest_screen(messages)
        self.screens.append(screen)
        text = " ".join(b.get("text", "") for b in self.first if b["type"] == "text")
        found = ACCOUNT.search(text)
        assert found is not None
        username, password = found.groups()

        def element(name: str) -> int:
            match = re.search(rf'\[(\d+)\] \w+ "{name}"', screen)
            assert match is not None, screen
            return int(match.group(1))

        def tap(name: str) -> tuple[str, dict[str, Any]]:
            return "tap", {"element": element(name), "x": None, "y": None}

        steps: list[Callable[[], tuple[str, dict[str, Any]]]] = [
            lambda: ("go", {"to": "/login"}),
            lambda: tap("Username"),
            lambda: ("type", {"text": username}),
            lambda: tap("Password"),
            lambda: ("type", {"text": password}),
            lambda: tap("Sign in"),
            lambda: (
                "finish",
                {
                    "summary": f"Signed in with {password} and saw the list.",
                    "score": 7,
                    "goal_reached": "yes",
                    "findings": [
                        {
                            "title": f"The password {password} is easy to mistype",
                            "severity": "minor",
                            "page": "/login",
                            "steps": [f"Type {password}"],
                            "expected": "A way to show the password.",
                            "actual": f"Only dots for {password}.",
                            "screenshots": ["02"],
                        }
                    ],
                },
            ),
        ]
        name, data = steps[self.turns - 1]()
        block = {"type": "tool_use", "id": f"toolu_{self.turns:03d}", "name": name, "input": data}
        return ModelTurn([block], "tool_use", Usage(0, 0, 0, 0), "fake")


def everything_written(folder: Path) -> bytes:
    return b"".join(p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file())


async def test_the_password_never_reaches_the_results_even_when_typed(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    tester = SigningInTester()
    monkeypatch.setattr(run, "model_from_spec", lambda spec, api_key=None: tester)
    reports = await run_folder(
        demo_folder, local_runner, connect[0], tmp_path, personas=["low-vision"], brief="signed-out"
    )
    ((env,),) = [local_runner.envs]
    username, password = env["FOOTFALL_USERNAME"], env["FOOTFALL_PASSWORD"]
    assert re.fullmatch(r"[A-Za-z0-9_-]{32}", password)
    assert username != password

    (report,) = reports
    assert report.status == "finished", report.reason
    assert "Tiny Tasks" in tester.screens[-1] or "Sign out" in tester.screens[-1]
    first_text = json.dumps(tester.first)
    assert password in first_text  # the tester is given it, in its first message
    assert password not in tester.systems[0]  # and never in the system prompt

    out = everything_written(tmp_path / "out")
    assert password.encode() not in out
    assert password.encode() not in everything_written(tmp_path / "results")
    assert b"[password]" in (tmp_path / "out" / "low-vision" / "report.json").read_bytes()
    assert b"[password]" in (tmp_path / "out" / "low-vision" / "trace.jsonl").read_bytes()
    printed = capsys.readouterr()
    assert password not in printed.out + printed.err
    assert password not in caplog.text
    # The password went to the seed step's environment, and to no other request.
    requests = json.dumps([[str(part) for part in call] for call in local_runner.calls])
    assert password not in requests


async def test_footfall_signs_the_persona_in_when_the_brief_starts_signed_in(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = tmp_path / "look.json"
    script.write_text(
        json.dumps(
            [
                [
                    {
                        "tool": "finish",
                        "input": {
                            "summary": "Looked.",
                            "score": 5,
                            "goal_reached": "partly",
                            "findings": [],
                        },
                    }
                ]
            ]
        )
    )
    reports = await run_folder(
        demo_folder, local_runner, connect[0], tmp_path, model=f"fake:{script}"
    )
    (report,) = reports
    assert report.status == "finished", report.reason
    password = local_runner.envs[0]["FOOTFALL_PASSWORD"]
    trace = (tmp_path / "out" / "low-vision" / "trace.jsonl").read_text()
    assert json.loads(trace.splitlines()[0])["path_before"] == "/"  # signed in, on the list
    assert password.encode() not in everything_written(tmp_path / "out")
    assert password.encode() not in everything_written(tmp_path / "results")
    assert password not in capsys.readouterr().out


async def test_a_persona_signs_in_with_a_code_when_the_app_asks_for_one(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = tmp_path / "look.json"
    finish = {"summary": "Looked.", "score": 5, "goal_reached": "partly", "findings": []}
    script.write_text(json.dumps([[{"tool": "finish", "input": finish}]]))
    reports = await run_folder(
        with_codes(demo_folder), local_runner, connect[0], tmp_path, model=f"fake:{script}"
    )
    (report,) = reports
    assert report.status == "finished", report.reason
    secret = local_runner.envs[0]["FOOTFALL_TOTP_SECRET"]
    trace = (tmp_path / "out" / "low-vision" / "trace.jsonl").read_text()
    assert json.loads(trace.splitlines()[0])["path_before"] == "/"  # signed in, on the list
    assert secret.encode() not in everything_written(tmp_path / "out")
    assert secret.encode() not in everything_written(tmp_path / "results")
    assert secret not in capsys.readouterr().out


SIGN_IN_FAILED = "could not sign in: could not press Sign in"


async def test_a_sign_in_that_fails_in_the_checks_is_a_finding_not_a_failed_run(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A brief written to test signing in must still reach its personas when the form is
    broken. The first persona's checks fail to sign in, which is a blocker, the rest of that
    context's checks are skipped, and the next persona's context is checked as usual."""
    attempts: list[str] = []
    checked: list[str] = []

    async def fails_once(page: Any, *arguments: Any, **options: Any) -> None:
        attempts.append(page.url)
        if len(attempts) == 1:
            raise SignInError(SIGN_IN_FAILED)
        await sign_in(page, *arguments, **options)

    async def counting(context: Any, **options: Any) -> Any:
        checked.append(options["device"].name)
        return await check_pages(context, **options)

    monkeypatch.setattr(run, "sign_in", fails_once)
    monkeypatch.setattr(run, "check_pages", counting)
    row = await run_row(
        demo_folder,
        local_runner,
        connect[0],
        tmp_path,
        personas=CHROMIUM_PERSONAS,
        brief="signed-out",
    )
    assert row.state == "finished", row.reason
    failed = [f for f in await findings_of(row) if f.title == "Signing in failed"]
    (finding,) = failed
    assert (finding.source, finding.severity, finding.page) == ("scripted", "blocker", "/login")
    devices = load_devices()
    device = devices[load_personas(devices)[CHROMIUM_PERSONAS[0]].device].name
    assert finding.device == device
    assert finding.steps == [f"Sign in on {device} as {CHROMIUM_PERSONAS[0]}"]
    assert finding.expected == "The run's account signs in"
    assert finding.actual == SIGN_IN_FAILED
    assert finding.screenshots == []
    assert len(attempts) == 2  # the next persona's context signed in as usual
    assert len(checked) == 1  # and was checked, which the first context never was
    # The personas still ran.
    assert {p.status for p in (await personas_of(row)).values()} == {"finished"}


async def test_a_sign_in_that_fails_in_the_quick_checks_still_finishes_the_run(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fails(page: Any, *arguments: Any, **options: Any) -> None:
        raise SignInError(SIGN_IN_FAILED)

    monkeypatch.setattr(run, "sign_in", fails)
    row = await run_row(demo_folder, local_runner, connect[0], tmp_path, mode="quick")
    assert row.state == "finished", row.reason
    assert [f.title for f in await findings_of(row)] == ["Signing in failed"]


def every_value_in_the_database() -> str:
    """Every value of every row of every table, as one text."""
    values: list[Any] = []
    with connection.cursor() as cursor:
        for table in connection.introspection.table_names(cursor):
            cursor.execute(f"SELECT * FROM {connection.ops.quote_name(table)}")  # noqa: S608
            values += cursor.fetchall()
    return json.dumps(values, default=str, ensure_ascii=False)


async def test_the_password_is_never_in_the_database(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tester types the password, and writes it into its finding's title, steps and
    actual and into its summary. The scripted checks sign in with it too."""
    tester = SigningInTester()
    monkeypatch.setattr(run, "model_from_spec", lambda spec, api_key=None: tester)
    signed_in: list[str] = []

    async def recording_sign_in(page: Any, *arguments: Any, **options: Any) -> None:
        signed_in.append(page.url)
        await sign_in(page, *arguments, **options)

    monkeypatch.setattr(run, "sign_in", recording_sign_in)
    row = await run_row(demo_folder, local_runner, connect[0], tmp_path, brief="signed-out")
    password = local_runner.envs[0]["FOOTFALL_PASSWORD"]
    assert row.state == "finished", row.reason
    # The scripted checks' context signed in before its first page; the brief starts the
    # persona signed out.
    assert signed_in == ["about:blank"]
    assert {f.source for f in await findings_of(row)} == {"scripted", "low-vision"}
    assert password in json.dumps(tester.first)  # the tester had it
    (finding,) = [f for f in await findings_of(row) if f.source == "low-vision"]
    assert finding.actual == "Only dots for [password]."
    persona = (await personas_of(row))["low-vision"]
    typed = [s.input async for s in StepRow.objects.filter(persona=persona, tool="type")]
    assert {"text": "[password]"} in typed
    everything = await sync_to_async(every_value_in_the_database)()
    assert "[password]" in everything
    assert password not in everything
    assert password not in strip_invisible(everything)


async def test_an_app_that_asks_for_a_code_gives_its_seed_a_secret(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
) -> None:
    await run_row(with_codes(demo_folder), local_runner, connect[0], tmp_path, mode="quick")
    secret = local_runner.envs[0]["FOOTFALL_TOTP_SECRET"]
    assert len(base64.b32decode(secret)) == 20


async def test_the_run_signs_in_with_the_code_its_secret_gives(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    typed: list[tuple[float, str]] = []

    async def recording_sign_in(*arguments: Any, code: Any = None) -> None:
        typed.append((time.time(), await code()))

    monkeypatch.setattr(run, "sign_in", recording_sign_in)
    await run_row(with_codes(demo_folder), local_runner, connect[0], tmp_path, mode="quick")
    secret = local_runner.envs[0]["FOOTFALL_TOTP_SECRET"]
    assert typed
    for at, given in typed:
        assert given in {totp.code(secret, at), totp.code(secret, at + totp.PERIOD)}


async def test_an_app_without_a_code_gives_its_seed_no_secret(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
) -> None:
    await run_row(demo_folder, local_runner, connect[0], tmp_path, mode="quick")
    assert "FOOTFALL_TOTP_SECRET" not in local_runner.envs[0]


class QuotingTester:
    """A scripted tester that finishes at once and reports what `said` gives, as a tester
    that read an app's setup key off its settings page would."""

    def __init__(self, said: Callable[[], str]) -> None:
        self.said = said

    async def turn(
        self, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]
    ) -> ModelTurn:
        said = self.said()
        finish = {
            "summary": f"The settings page shows the key {said}.",
            "score": 5,
            "goal_reached": "yes",
            "findings": [
                {
                    "title": f"The key {said} is on show",
                    "severity": "minor",
                    "page": "/settings",
                    "steps": [f"Read {said}"],
                    "expected": "The key hidden.",
                    "actual": f"It shows {said}.",
                    "screenshots": [],
                }
            ],
        }
        block = {"type": "tool_use", "id": "toolu_001", "name": "finish", "input": finish}
        return ModelTurn([block], "tool_use", Usage(0, 0, 0, 0), "fake")


async def test_the_authenticator_secret_is_never_in_the_database_or_the_results(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def setup_key() -> str:
        secret = local_runner.envs[0]["FOOTFALL_TOTP_SECRET"]
        return f"{secret.lower()} (otpauth://totp/tiny?secret={secret})"

    monkeypatch.setattr(run, "model_from_spec", lambda spec, api_key=None: QuotingTester(setup_key))
    row = await run_row(with_codes(demo_folder), local_runner, connect[0], tmp_path)
    assert row.state == "finished", row.reason
    secret = local_runner.envs[0]["FOOTFALL_TOTP_SECRET"].lower()
    (finding,) = [f for f in await findings_of(row) if f.source == "low-vision"]
    assert finding.actual.startswith("It shows [password]")
    everything = await sync_to_async(every_value_in_the_database)()
    assert secret not in strip_invisible(everything).lower()
    for folder in (tmp_path / "out", tmp_path / "results"):
        if folder.exists():
            assert secret.encode() not in everything_written(folder).lower()
    assert secret not in capsys.readouterr().out.lower()


def counting_sign_ins(origins: list[str], fail_first: bool = False) -> Any:
    """A `sign_in` that notes the origin of each call, and fails the first call, which is on
    the scripted checks' copy, when asked to."""

    async def counted(page: Any, *arguments: Any, **options: Any) -> None:
        origins.append(arguments[-1])
        if fail_first and len(origins) == 1:
            raise SignInError(SIGN_IN_FAILED)
        await sign_in(page, *arguments, **options)

    return counted


def counting_checks(checked: list[str], cookies: list[set[str]] | None = None) -> Any:
    """A `check_pages` that notes each persona it checks, and the names of the cookies its
    context starts with."""

    async def counted(context: Any, **options: Any) -> Any:
        checked.append(options["persona"])
        if cookies is not None:
            cookies.append({cookie["name"] for cookie in await context.cookies()})
        return await check_pages(context, **options)

    return counted


async def test_the_scripted_checks_sign_in_once_when_the_app_asks_for_a_code(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origins: list[str] = []
    checked: list[str] = []
    cookies: list[set[str]] = []
    taken: list[Any] = []

    async def taking(context: Any) -> Any:
        taken.append(context)
        return await shared_state(context)

    monkeypatch.setattr(run, "sign_in", counting_sign_ins(origins))
    monkeypatch.setattr(run, "check_pages", counting_checks(checked, cookies))
    monkeypatch.setattr(run, "shared_state", taking)
    row = await run_row(
        with_codes(demo_folder), local_runner, connect[0], tmp_path, personas=CHROMIUM_PERSONAS
    )
    assert row.state == "finished", row.reason
    assert origins.count(origins[0]) == 1  # the checks' copy, signed in to once
    assert len(taken) == 1  # its session taken as every engine can keep it
    assert checked == CHROMIUM_PERSONAS
    assert all("session" in names for names in cookies)  # each began signed in
    assert not [f for f in await findings_of(row) if f.title == "Signing in failed"]


async def test_a_shared_sign_in_that_fails_stops_every_persona_s_checks(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origins: list[str] = []
    checked: list[str] = []
    monkeypatch.setattr(run, "sign_in", counting_sign_ins(origins, fail_first=True))
    monkeypatch.setattr(run, "check_pages", counting_checks(checked))
    row = await run_row(
        with_codes(demo_folder), local_runner, connect[0], tmp_path, personas=CHROMIUM_PERSONAS
    )
    assert row.state == "finished", row.reason
    (failed,) = [f for f in await findings_of(row) if f.title == "Signing in failed"]
    assert failed.device == "Pixel 7"  # low-vision's, the one device it ran on
    assert failed.steps == ["Sign in on Pixel 7 as low-vision for every persona's checks"]
    assert failed.actual == SIGN_IN_FAILED
    assert checked == []
    assert {p.status for p in (await personas_of(row)).values()} == {"finished"}


async def test_a_device_that_loses_the_shared_session_gives_its_checks_the_finding(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checked: list[str] = []

    async def lost(context: Any) -> Any:  # as a session kept in session storage would be
        return {"cookies": [], "origins": []}

    monkeypatch.setattr(run, "shared_state", lost)
    monkeypatch.setattr(run, "check_pages", counting_checks(checked))
    row = await run_row(
        with_codes(demo_folder), local_runner, connect[0], tmp_path, personas=CHROMIUM_PERSONAS
    )
    assert row.state == "finished", row.reason
    failed = [f for f in await findings_of(row) if f.title == "Signing in failed"]
    assert sorted(f.device for f in failed) == ["Pixel 5", "Pixel 7"]
    assert {f.actual for f in failed} == {
        "could not sign in: this device did not keep the session from signing in on Pixel 7, "
        'and "/" went to "/login"'
    }
    assert checked == []


async def test_a_shared_sign_in_that_never_ends_fails_the_run_at_its_hard_limit(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_two_pages(app_server)
    connect_browser = without_a_browser(monkeypatch)
    monkeypatch.setattr(run, "sign_in", forever)
    monkeypatch.setattr(run, "PAGE_TIMEOUT", 0.1)
    monkeypatch.setattr(run, "BROWSER_ALLOWANCE", 0.2)  # a hard limit of 1 * 3 * 0.1 + 0.2 s
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    manifest = MANIFEST + (
        '\n[login]\npage = "/"\nusername_label = "Email"\npassword_label = "Password"\n'
        'submit = "Sign in"\ncode_label = "Code"\n'
    )
    async with asyncio.timeout(15):  # a bound for this test, should the sign-in keep none
        row = await run_row(two_pages(tmp_path, manifest), runner, connect_browser, tmp_path)
    assert row.state == "failed"
    assert row.reason == (
        "signing in for the scripted checks on Pixel 7 ran past its hard limit of 0.5 s, so "
        "Footfall stopped the run"
    )
    assert runner.ops()[-2:] == ["stop", "hosts"]


async def test_an_app_without_a_code_still_signs_in_each_persona_s_checks(
    tmp_path: Path,
    demo_folder: Path,
    local_runner: LocalRunner,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origins: list[str] = []
    monkeypatch.setattr(run, "sign_in", counting_sign_ins(origins))
    row = await run_row(demo_folder, local_runner, connect[0], tmp_path, personas=CHROMIUM_PERSONAS)
    assert row.state == "finished", row.reason
    assert origins.count(origins[0]) == len(CHROMIUM_PERSONAS)


# ---------------------------------------------------------------- which files are copied


@pytest.mark.parametrize("untracked", [False, True])
async def test_only_the_files_git_tracks_are_copied(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    untracked: bool,
) -> None:
    serve_two_pages(app_server)
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    (folder / ".gitignore").write_text(".env\nnode_modules/\n")
    (folder / ".env").write_text("API_KEY=sk-not-a-real-key\n")  # gitleaks:allow
    (folder / "node_modules").mkdir()
    (folder / "node_modules" / "left-pad.js").write_text("module.exports = 1;\n")
    (folder / "link").symlink_to("serve.py")
    (folder / "gone.txt").write_text("tracked, then deleted\n")
    git(folder, "add", ".")
    (folder / "gone.txt").unlink()
    (folder / "notes.txt").write_text("not committed yet, and not ignored\n")
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    reports = await run_folder(
        folder, runner, connect[0], tmp_path, all_files=False, untracked=untracked
    )
    assert [r.status for r in reports] == ["finished"]
    expected = [".gitignore", "footfall.toml", "footfall/briefs/default.md", "link -> serve.py"]
    expected += ["notes.txt", "serve.py"] if untracked else ["serve.py"]
    assert runner.workspace_files == expected


async def test_results_inside_a_repository_are_not_copied(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server)
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    (folder / "results" / "old").mkdir(parents=True)
    (folder / "results" / "old" / "report.json").write_text("{}")
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    # The results are untracked and not ignored, so git lists them.
    await run_folder(
        folder,
        runner,
        connect[0],
        tmp_path,
        all_files=False,
        untracked=True,
        out=folder / "results",
    )
    assert runner.workspace_files == ["footfall.toml", "footfall/briefs/default.md", "serve.py"]


F01_SECRET = ".env.f01-secret"
F01_PLAIN = "f01-notes-untracked.txt"


async def run_to_prepare(
    folder: Path, connect: Connect, tmp_path: Path, *, untracked: bool
) -> FakeRunner:
    """Run the folder in git's mode as far as preparing the app, which stops it there, with
    no browser needed, and return the runner, which saw the workspace."""
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    runner.fail["prepare"] = RunnerError("f01-stop-marker")
    with pytest.raises(LocalRunError, match="f01-stop-marker"):
        await run_folder(folder, runner, connect, tmp_path, all_files=False, untracked=untracked)
    return runner


@pytest.mark.parametrize("untracked", [False, True])
async def test_a_file_the_tested_tree_un_ignores_is_copied_only_with_untracked(
    tmp_path: Path,
    connect: tuple[Connect, list[tuple[str, str]]],
    capsys: pytest.CaptureFixture[str],
    untracked: bool,
) -> None:
    """The audit's case: the developer's own exclude file keeps a secret out of git, and the
    branch under test commits a negation, which git ranks above that file."""
    folder = tracked_two_pages(tmp_path)
    (folder / ".git" / "info").mkdir(exist_ok=True)
    (folder / ".git" / "info" / "exclude").write_text(f"{F01_SECRET}\n")
    (folder / ".gitignore").write_text(f"!{F01_SECRET}\n")
    git(folder, "add", ".gitignore")
    (folder / F01_SECRET).write_text("F01_SECRET_MARKER_3b7e\n")
    # The control: git now counts the secret as untracked and not ignored.
    listed = git_output(folder, "ls-files", "--others", "--exclude-standard")
    assert listed.splitlines() == [F01_SECRET]
    runner = await run_to_prepare(folder, connect[0], tmp_path, untracked=untracked)
    printed = capsys.readouterr().err
    assert (F01_SECRET in runner.workspace_files) is untracked
    assert (f'"{F01_SECRET}"' in printed) is untracked
    assert {".gitignore", "footfall.toml", "serve.py"} <= set(runner.workspace_files)


@pytest.mark.parametrize("untracked", [False, True])
async def test_an_untracked_file_is_copied_and_named_only_with_untracked(
    tmp_path: Path,
    connect: tuple[Connect, list[tuple[str, str]]],
    capsys: pytest.CaptureFixture[str],
    untracked: bool,
) -> None:
    folder = tracked_two_pages(tmp_path)
    (folder / F01_PLAIN).write_text("F01_PLAIN_MARKER_8c21\n")
    runner = await run_to_prepare(folder, connect[0], tmp_path, untracked=untracked)
    printed = capsys.readouterr().err
    assert (F01_PLAIN in runner.workspace_files) is untracked
    assert (f'"{F01_PLAIN}"' in printed) is untracked
    assert {"footfall.toml", "footfall/briefs/default.md", "serve.py"} <= set(
        runner.workspace_files
    )


async def test_untracked_and_all_files_cannot_both_be_asked_for(tmp_path: Path) -> None:
    runner = FakeRunner(lambda copy: "127.0.0.1:9")

    async def no_browsers(engine: str, endpoint: str) -> Browser:
        raise BrowserConnectError("not reached in this test")

    with pytest.raises(ValueError, match="untracked and all_files"):
        await run_folder(two_pages(tmp_path), runner, no_browsers, tmp_path, untracked=True)
    assert runner.calls == []
    assert not (tmp_path / "workspaces").exists()


async def test_untracked_names_are_printed_cleaned(
    tmp_path: Path,
    connect: tuple[Connect, list[tuple[str, str]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tracked_two_pages(tmp_path)
    name = "f01-\x1b]0;title\x07name\nfootfall test: forged ##[add-mask]x"
    (folder / name).write_text("F01_ODD_NAME_MARKER\n")
    runner = await run_to_prepare(folder, connect[0], tmp_path, untracked=True)
    printed = capsys.readouterr().err
    assert name in runner.workspace_files
    assert "\x1b" not in printed
    assert "\x07" not in printed
    assert "##[" not in printed
    assert "f01-]0;titlename footfall test: forged ## [add-mask]x" in printed
    assert not [line for line in printed.splitlines() if line.startswith("footfall test: forged")]


@pytest.mark.parametrize(
    ("ignored", "label"),
    [("footfall/briefs/default.md", "default.md"), ("footfall.toml", "footfall.toml")],
)
async def test_a_manifest_or_brief_git_does_not_list_is_refused(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]], ignored: str, label: str
) -> None:
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    (folder / ".gitignore").write_text(f"{ignored}\n")
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(ManifestError) as caught:
        await run_folder(folder, runner, connect[0], tmp_path, all_files=False, untracked=True)
    assert caught.value.problems == [
        f"{label}: is not among the files the run copies, which git tracks or, with "
        "--untracked, does not ignore"
    ]
    assert runner.calls == []
    assert not (tmp_path / "workspaces").exists()
    assert not (tmp_path / "out").exists()


async def test_an_untracked_brief_is_refused_by_default(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    git(folder, "add", "footfall.toml", "serve.py")
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(ManifestError) as caught:
        await run_folder(folder, runner, connect[0], tmp_path, all_files=False)
    assert caught.value.problems == [
        "default.md: is not among the files the run copies, which git tracks or, with "
        "--untracked, does not ignore"
    ]
    assert runner.calls == []


@pytest.mark.parametrize("mode", ["tracked", "untracked", "all files"])
async def test_a_listed_brief_or_one_copied_with_all_files_goes_ahead(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]], mode: str
) -> None:
    """The positive control: the run gets as far as preparing the app, which stops it here,
    with no browser needed. An untracked brief is copied with --untracked, and an ignored
    one with --all-files, so each is read."""
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    if mode == "all files":
        (folder / ".gitignore").write_text("footfall/briefs/default.md\n")
    git(folder, "add", "footfall.toml", "serve.py")
    if mode == "tracked":
        git(folder, "add", "footfall")
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    runner.fail["prepare"] = RunnerError("f07-stop-marker")
    with pytest.raises(LocalRunError, match="f07-stop-marker"):
        await run_folder(
            folder,
            runner,
            connect[0],
            tmp_path,
            all_files=mode == "all files",
            untracked=mode == "untracked",
        )
    assert runner.ops() == ["prepare", "stop", "hosts"]
    assert "footfall/briefs/default.md" in runner.workspace_files


async def test_a_folder_outside_git_is_refused_without_all_files(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(LocalRunError, match="--all-files"):
        await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path, all_files=False)
    assert runner.calls == []
    assert not (tmp_path / "out").exists()


# ---------------------------------------------------------------- log tails and failures

LOGIN_MANIFEST = (
    MANIFEST
    + """
[login]
page = "/login"
username_label = "Username"
password_label = "Password"
submit = "Sign in"

[test]
briefs = "footfall/briefs"
"""
)


def split_password(password: str) -> str:
    """A log that holds the password whole, cut by a bell, and cut by a zero-width space."""
    half = len(password) // 2
    return (
        f"seeding with {password}\n"
        f"{password[:half]}\x07{password[half:]}\n"
        f"{password[:3]}\u200b{password[3:]}\n"
    )


def assert_scrubbed(tail: str, password: str) -> None:
    assert "[password]" in tail
    assert password not in strip_invisible(clean_text(tail, 10**9))


async def test_a_runner_log_tail_never_rebuilds_the_password(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    folder = two_pages(tmp_path, LOGIN_MANIFEST)
    (folder / "footfall" / "briefs" / "default.md").write_text(
        '+++\nstart = "signed-out"\n+++\nLook around.\n'
    )

    passwords: list[str] = []

    class SeedFails(FakeRunner):
        async def prepare(self, run_id: str, workspace: Path, *rest: Any) -> None:
            passwords.append(rest[-1]["FOOTFALL_PASSWORD"])
            raise RunnerError("seed failed with exit code 1", split_password(passwords[0]))

    runner = SeedFails(lambda copy: "127.0.0.1:9")
    row = await run_row(folder, runner, connect[0], tmp_path)
    assert row.state == "failed"
    tail = row.reason  # the runner's message, and the step's output after it
    assert tail.startswith("seed failed with exit code 1")
    assert_scrubbed(tail, passwords[0])
    assert "seeding with [password]" in tail
    assert "\x07" not in tail
    assert "\u200b" not in tail


async def test_a_runner_errors_message_never_rebuilds_the_password(tmp_path: Path) -> None:
    """Observation 7: the runner's message can quote a path the seed named, and the message,
    not only the log tail, is cleaned and redacted before it goes on to be printed."""
    folder = two_pages(tmp_path, LOGIN_MANIFEST)
    (folder / "footfall" / "briefs" / "default.md").write_text(
        '+++\nstart = "signed-out"\n+++\nLook around.\n'
    )
    passwords: list[str] = []

    class StartFails(FakeRunner):
        async def prepare(self, run_id: str, workspace: Path, *rest: Any) -> str:
            passwords.append(rest[-1]["FOOTFALL_PASSWORD"])
            return "runsc"

        async def start_app(self, *arguments: Any) -> str:
            password = passwords[0]
            raise RunnerError(f"the copy holds a FIFO at 'x/{password[:3]}\u200b{password[3:]}'")

    async def no_browsers(engine: str, endpoint: str) -> Browser:
        raise BrowserConnectError("not reached in this test")

    row = await run_row(folder, StartFails(lambda copy: "127.0.0.1:9"), no_browsers, tmp_path)
    message = row.reason
    assert message.startswith("the copy holds a FIFO")
    assert "[password]" in message
    assert passwords[0] not in strip_invisible(clean_text(message, 10**9))


async def test_a_runner_error_never_shows_the_secret_in_any_case(tmp_path: Path) -> None:
    """A seed can print the secret in an `otpauth://` address, and in lower case."""
    folder = with_codes(two_pages(tmp_path, LOGIN_MANIFEST))
    secrets: list[str] = []

    class StartFails(FakeRunner):
        async def prepare(self, run_id: str, workspace: Path, *rest: Any) -> str:
            secrets.append(rest[-1]["FOOTFALL_TOTP_SECRET"])
            return "runsc"

        async def start_app(self, *arguments: Any) -> str:
            raise RunnerError(f"seed said otpauth://totp/x?secret={secrets[0].lower()}")

    async def no_browsers(engine: str, endpoint: str) -> Browser:
        raise BrowserConnectError("not reached in this test")

    row = await run_row(folder, StartFails(lambda copy: "127.0.0.1:9"), no_browsers, tmp_path)
    message = row.reason
    assert message.startswith("seed said otpauth://totp/x?secret=")
    assert "[password]" in message
    assert secrets[0].lower() not in message.lower()


async def test_an_app_log_tail_never_rebuilds_the_password(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    folder = two_pages(tmp_path, LOGIN_MANIFEST)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed = sock.getsockname()[1]
    runner = FakeRunner(lambda copy: f"127.0.0.1:{closed}")
    seen: list[str] = []
    real_prepare = runner.prepare

    async def prepare(*arguments: Any) -> None:
        await real_prepare(*arguments)
        seen.append(arguments[-1]["FOOTFALL_PASSWORD"])
        runner.log_text = split_password(seen[0])

    runner.prepare = prepare  # type: ignore[method-assign,assignment]
    row = await run_row(folder, runner, connect[0], tmp_path)
    assert "did not answer /healthz" in row.reason
    assert_scrubbed(row.reason, seen[0])


async def test_wait_ready_survives_an_endless_line() -> None:
    async def flood(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"HTTP/1.1 200 " + b"x" * 70_000)
        with contextlib.suppress(ConnectionError):
            await writer.drain()
            await reader.read()
        writer.close()

    server = await asyncio.start_server(flood, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        with pytest.raises(TimeoutError):
            await wait_ready(f"127.0.0.1:{port}", "/healthz", 1)
    finally:
        server.close()


async def test_a_report_that_cannot_be_written_stops_nothing(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_two_pages(app_server)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    real_write = run._write_json

    def write(folder: Folder, name: str, data: object, redact: frozenset[str]) -> None:
        runner.calls.append(("written", folder.path.name, name))
        if folder.path.name == "one-handed":
            raise OSError(28, "No space left on device")
        real_write(folder, name, data, redact)

    monkeypatch.setattr(run, "_write_json", write)
    row = await run_row(
        two_pages(tmp_path), runner, connect[0], tmp_path, personas=CHROMIUM_PERSONAS
    )
    reports = await personas_of(row)
    assert [(p, reports[p].status) for p in CHROMIUM_PERSONAS] == [
        ("low-vision", "finished"),
        ("one-handed", "finished"),
    ]
    assert row.state == "finished"
    ops = [call[:2] for call in runner.calls]
    assert ops[ops.index(("stop", row.id)) :] == [("stop", row.id), ("hosts", row.id)]
    assert ("written", "low-vision") in ops and ("written", "one-handed") in ops


async def test_every_persona_ends_before_a_failure_is_raised(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_two_pages(app_server)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    real_persona = run._Run.persona

    async def persona(self: Any, who: Any, *rest: Any) -> Any:
        if who.id == "one-handed":
            raise RuntimeError("one-handed's part broke at once")
        report = await real_persona(self, who, *rest)
        runner.calls.append(("ended", who.id))
        return report

    monkeypatch.setattr(run._Run, "persona", persona)
    row = await run_row(
        two_pages(tmp_path), runner, connect[0], tmp_path, personas=CHROMIUM_PERSONAS
    )
    # The run fails, by the error's class alone: its message could quote a page.
    assert (row.state, row.reason) == ("failed", "RuntimeError")
    ops = runner.ops()
    assert ops[-3:] == ["ended", "stop", "hosts"]
    grace = report_of(tmp_path, row, "low-vision")
    assert grace["status"] == "finished"  # not cut short when its browser was closed
    reports = await personas_of(row)
    assert reports["low-vision"].status == "finished"
    assert (reports["one-handed"].status, reports["one-handed"].reason) == (
        "failed",
        run.FAILED_FIRST,
    )


# ---------------------------------------------------------------- the hosts a run reached

# What the proxy recorded for a run, and the form the run's row keeps it in.
FOUND = Hosts(
    reached=["api.example.com", "fonts.example.net"],
    refused=["tracker.example.org"],
    more_refused=3,
)
FOUND_SAVED = {
    "reached": ["api.example.com", "fonts.example.net"],
    "refused": ["tracker.example.org"],
    "more_refused": 3,
}
# A throwaway password in mixed case, known in advance, for a run of `signed_in_folder`.
FIXED_PASSWORD = "Kq7vRm2xTb9wLp4zNc8hJd3sFg6yHa5e"


class NeverAnswers(FakeRunner):
    """A runner that is asked for a run's hosts and never answers."""

    async def hosts(self, run_id: str) -> Hosts | None:
        self.calls.append(("hosts", run_id))
        await asyncio.Event().wait()
        return FOUND


def signed_in_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Two pages with a sign-in and a brief that starts signed out. A run of it makes its
    account as ever, with `FIXED_PASSWORD` for the random password."""
    real_load = run._load

    def load(row: Run, workspace: Path) -> Any:
        app = real_load(row, workspace)
        assert app.account is not None
        return dataclasses.replace(app, account=(app.account[0], FIXED_PASSWORD))

    monkeypatch.setattr(run, "_load", load)
    folder = two_pages(tmp_path, LOGIN_MANIFEST)
    (folder / "footfall" / "briefs" / "default.md").write_text(
        '+++\nstart = "signed-out"\n+++\nLook around.\n'
    )
    return folder


async def quick_finished_run(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner
) -> Run:
    """A quick run that finishes, with every part that would use a browser stood in for."""
    serve_two_pages(app_server)
    connect_browser = without_a_browser(monkeypatch)
    return await run_row(two_pages(tmp_path), runner, connect_browser, tmp_path, mode="quick")


async def test_a_finished_run_saves_its_hosts(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    runner.hosts_answer = FOUND
    row = await quick_finished_run(tmp_path, app_server, monkeypatch, runner)
    assert (row.state, row.reason) == ("finished", "")
    assert row.hosts == FOUND_SAVED
    assert runner.calls[-1] == ("hosts", row.id)


async def test_a_failed_run_saves_its_hosts(tmp_path: Path) -> None:
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    runner.fail["start_app"] = RunnerError("start went wrong")
    runner.hosts_answer = FOUND
    row = await run_row(two_pages(tmp_path), runner, None, tmp_path)
    assert (row.state, row.reason) == ("failed", "start went wrong")
    assert row.hosts == FOUND_SAVED


async def test_a_cancelled_run_saves_its_hosts(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even when the orchestrator cancels `execute` itself as the run is cancelled."""
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    runner.hosts_answer = FOUND
    row = await cancelled_from_outside(tmp_path, app_server, monkeypatch, runner, asked=True)
    assert (row.state, row.reason) == ("cancelled", CANCELLED)
    assert row.hosts == FOUND_SAVED


async def test_hosts_are_read_after_the_runner_stops_the_run(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proxy's record is read once the run's containers are gone, so that it holds every
    request they made, and before the run's row says it has ended, so that no reader sees an
    ended run whose hosts are still to come."""
    seen: list[tuple[str, str]] = []

    class Watching(FakeRunner):
        async def stop(self, run_id: str) -> None:
            seen.append(("stop", (await Run.objects.aget(id=run_id)).state))
            await super().stop(run_id)

        async def hosts(self, run_id: str) -> Hosts | None:
            seen.append(("hosts", (await Run.objects.aget(id=run_id)).state))
            return await super().hosts(run_id)

    runner = Watching(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await quick_finished_run(tmp_path, app_server, monkeypatch, runner)
    assert row.state == "finished", row.reason
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert runner.ops().count("hosts") == 1
    assert runner.calls[-1] == ("hosts", row.id)
    assert seen == [("stop", "checking"), ("hosts", "checking")]
    # An answer that holds no host is saved as one, not left as no record.
    assert row.hosts == {"reached": [], "refused": [], "more_refused": 0}


async def test_hosts_are_read_even_when_the_stop_fails(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop that fails a run that had finished is raised from the stop, and the hosts are
    read all the same."""
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    runner.fail["stop"] = RunnerError("could not remove footfall-r_x-app-grace")
    runner.hosts_answer = FOUND
    row = await quick_finished_run(tmp_path, app_server, monkeypatch, runner)
    assert (row.state, row.reason) == ("failed", "could not remove footfall-r_x-app-grace")
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert row.hosts == FOUND_SAVED


async def test_a_failed_hosts_read_leaves_the_run_as_it_ended(
    tmp_path: Path,
    app_server: AppServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    runner.fail["hosts"] = RunnerError("the proxy could not answer " + "/a/path/it/quoted")
    row = await quick_finished_run(tmp_path, app_server, monkeypatch, runner)
    assert (row.state, row.reason) == ("finished", "")
    assert row.finished_at is not None
    assert row.hosts is None
    (logged,) = [r for r in caplog.records if "could not read the hosts" in r.getMessage()]
    assert logged.getMessage() == f"could not read the hosts of run {row.id} (RunnerError)"
    assert logged.exc_info is None
    assert "a/path/it/quoted" not in caplog.text


async def test_a_hosts_read_that_never_answers_is_given_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The runner's client keeps no timer of its own, so the read is bounded here, and a read
    that runs out of time has failed."""
    monkeypatch.setattr(run, "HOSTS_WAIT", 0.1)
    runner = NeverAnswers(lambda copy: "127.0.0.1:9")
    runner.fail["start_app"] = RunnerError("start went wrong")
    async with asyncio.timeout(15):  # a bound for this test, should the read keep none
        row = await run_row(two_pages(tmp_path), runner, None, tmp_path)
    assert (row.state, row.reason) == ("failed", "start went wrong")
    assert runner.ops()[-1] == "hosts"
    assert row.hosts is None
    assert f"could not read the hosts of run {row.id} (TimeoutError)" in caplog.messages


async def test_a_hosts_read_that_never_answers_as_the_orchestrator_stops_is_given_up(
    tmp_path: Path,
    app_server: AppServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The orchestrator's own shutdown cancels `execute` itself, and the read is bounded in
    that task all the same: the run is recorded as stopped, with no hosts."""
    monkeypatch.setattr(run, "HOSTS_WAIT", 0.1)
    runner = NeverAnswers(lambda copy: f"127.0.0.1:{app_server.port}")
    row = await cancelled_from_outside(tmp_path, app_server, monkeypatch, runner, asked=False)
    assert (row.state, row.reason) == ("failed", STOPPED)
    assert row.finished_at is not None
    assert runner.ops()[-2:] == ["stop", "hosts"]
    assert row.hosts is None
    assert f"could not read the hosts of run {row.id} (TimeoutError)" in caplog.messages


async def test_a_hosts_answer_that_cannot_be_redacted_leaves_the_run_as_it_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`RunnerClient` checks the answer it passes on, but a runner need not be that one. An
    answer whose names cannot be redacted is a failed read too."""
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    runner.fail["start_app"] = RunnerError("start went wrong")
    runner.hosts_answer = Hosts(reached=["api.example.com"], refused=[7], more_refused=0)  # type: ignore[list-item]
    row = await run_row(signed_in_folder(tmp_path, monkeypatch), runner, None, tmp_path)
    assert (row.state, row.reason) == ("failed", "start went wrong")
    assert row.finished_at is not None
    assert row.hosts is None
    (logged,) = [r for r in caplog.records if "could not read the hosts" in r.getMessage()]
    assert logged.getMessage() == f"could not read the hosts of run {row.id} (TypeError)"
    assert logged.exc_info is None


async def test_a_run_the_proxy_has_no_record_of_keeps_no_hosts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The proxy has no record of a run it never listened for, or of one it has forgotten since
    it restarted or since it remembered too many runs. That is not an empty record, so the
    run's hosts stay null."""
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    runner.fail["start_app"] = RunnerError("start went wrong")
    runner.hosts_answer = None
    row = await run_row(two_pages(tmp_path), runner, None, tmp_path)
    assert runner.ops()[-1] == "hosts"
    assert row.hosts is None
    assert "could not read the hosts" not in caplog.text


async def test_a_name_holding_the_password_is_saved_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The code under test chooses the names it asks for, and its seed step was given the
    password, so each name is redacted, as every other text the run saves is. The proxy keeps
    names in lower case, and the redaction ignores case."""
    lower = FIXED_PASSWORD.lower()
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    runner.fail["start_app"] = RunnerError("start went wrong")
    runner.hosts_answer = Hosts(
        reached=["api.example.com"],
        refused=[f"{lower}.example.org", f"x-{lower}-y.example.net"],
        more_refused=2,
    )
    row = await run_row(signed_in_folder(tmp_path, monkeypatch), runner, None, tmp_path)
    assert runner.envs[0]["FOOTFALL_PASSWORD"] == FIXED_PASSWORD  # the run's own password
    assert row.hosts == {
        "reached": ["api.example.com"],
        "refused": ["[password].example.org", "x-[password]-y.example.net"],
        "more_refused": 2,
    }
    assert lower not in json.dumps(row.hosts).lower()


# ---------------------------------------------------------------- copying safely


async def test_a_link_in_place_of_a_tracked_folder_is_never_followed(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    # keys/ was committed, then replaced by an ignored link to a folder outside. git still
    # lists keys/id_key from its index; the copy must not read it through the link.
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "id_key").write_text("PRIVATE KEY THAT MUST STAY OUT\n")
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    (folder / "keys").mkdir()
    (folder / "keys" / "id_key").write_text("a key that was committed\n")
    git(folder, "add", "footfall.toml", "footfall", "keys/id_key")
    shutil.rmtree(folder / "keys")
    (folder / "keys").symlink_to(outside)
    (folder / ".gitignore").write_text("keys\n")
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(LocalRunError, match="keys"):
        await run_folder(folder, runner, connect[0], tmp_path, all_files=False)
    assert "prepare" not in runner.ops()
    assert list((tmp_path / "workspaces").iterdir()) == []
    # The copy comes before the run is asked for, so a copy that fails makes no run.
    assert not await Run.objects.aexists()


async def test_a_crafted_index_cannot_reach_through_a_link(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    # The index names keys/id_key without the file ever being in the folder, and keys is a
    # link that is not ignored, so it is listed and copied before keys/id_key.
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "id_key").write_text("PRIVATE KEY THAT MUST STAY OUT\n")
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    blob = (
        subprocess.run(
            [GIT, "-C", str(folder), "hash-object", "-w", "--stdin"],
            input=b"anything\n",
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .strip()
    )
    git(folder, "update-index", "--add", "--cacheinfo", f"100644,{blob},keys/id_key")
    (folder / "keys").symlink_to(outside)
    copied: list[Path] = []
    real_prepare = FakeRunner.prepare

    class Recording(FakeRunner):
        async def prepare(self, run_id: str, workspace: Path, *rest: Any) -> None:
            copied.extend(workspace.rglob("*"))
            await real_prepare(self, run_id, workspace, *rest)

    runner = Recording(lambda copy: "127.0.0.1:9")
    with pytest.raises(LocalRunError, match="keys"):
        await run_folder(folder, runner, connect[0], tmp_path, all_files=False, untracked=True)
    assert copied == []
    assert "prepare" not in runner.ops()


async def test_a_nested_repository_is_refused_by_name(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    nested = folder / "vendor" / "widget"
    nested.mkdir(parents=True)
    git(nested, "init", "-q")
    (nested / "widget.js").write_text("export default 1;\n")
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(LocalRunError) as caught:
        await run_folder(folder, runner, connect[0], tmp_path, all_files=False, untracked=True)
    assert "vendor/widget" in str(caught.value)
    assert "--all-files" in str(caught.value)
    assert "prepare" not in runner.ops()


@pytest.mark.parametrize(
    "failure",
    [subprocess.TimeoutExpired(["git"], 60), FileNotFoundError(2, "No such file", "git")],
)
async def test_git_that_hangs_or_cannot_start_is_reported(
    tmp_path: Path,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
) -> None:
    def run(*arguments: Any, **options: Any) -> Any:
        raise failure

    monkeypatch.setattr(subprocess, "run", run)
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(LocalRunError, match="--all-files"):
        await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path, all_files=False)
    assert runner.calls == []


# ---------------------------------------------------------------- a hostile repository


def test_a_hostile_repository_makes_git_run_its_command_without_footfalls_settings(
    tmp_path: Path,
) -> None:
    """The positive control: without the settings Footfall gives git, listing the hostile
    repository runs its command, so the test that Footfall's listing does not can fail."""
    marker = tmp_path / "control-marker"
    folder = tmp_path / "hostile"
    hostile_repository(folder, marker)
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    subprocess.run(
        [GIT, "ls-files", "-z", "--others", "--exclude-standard"],
        cwd=folder,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert marker.exists()


def craft_index(path: Path, names: Sequence[str]) -> None:
    """Write a git index by hand, naming paths git itself would never add."""
    empty = bytes.fromhex("e69de29bb2d1d6434b8b29ae775ad8c2e48c5391")
    entries = b""
    for name in sorted(n.encode() for n in names):
        entry = struct.pack(">10I", 0, 0, 0, 0, 0, 0, 0o100644, 0, 0, 0) + empty
        entry += struct.pack(">H", min(len(name), 0xFFF)) + name
        entry += b"\0" * (8 - len(entry) % 8)
        entries += entry
    body = b"DIRC" + struct.pack(">II", 2, len(names)) + entries
    path.write_bytes(body + hashlib.sha1(body, usedforsecurity=False).digest())


@pytest.mark.parametrize("spelling", [".git/config", ".GIT/config", ".g\u200cit/config"])
async def test_a_crafted_index_cannot_copy_the_git_folder(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]], spelling: str
) -> None:
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    git(folder, "config", "remote.origin.url", "https://token-not-real@example.com/app.git")
    names = [spelling, "footfall.toml", "footfall/briefs/default.md"]
    craft_index(folder / ".git" / "index", names)
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    # On a volume that folds case, .GIT is the git folder under another name than the disk
    # holds, and ruling R80 refuses it for that before the copy can.
    with pytest.raises(LocalRunError, match=r"git folder|differs from the name on disk"):
        await run_folder(folder, runner, connect[0], tmp_path, all_files=False)
    assert "prepare" not in runner.ops()


async def test_names_in_errors_are_quoted(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    nested = folder / "evil\x1b[2Jname"
    nested.mkdir()
    git(nested, "init", "-q")
    (nested / "x.js").write_text("1\n")
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    with pytest.raises(LocalRunError) as caught:
        await run_folder(folder, runner, connect[0], tmp_path, all_files=False, untracked=True)
    message = str(caught.value)
    assert "\x1b" not in message
    assert '"evil[2Jname"' in message
    assert "tracked file now replaced by a folder" in message


# ---------------------------------------------------------------- git folders in other places


async def refused_without_the_token(
    folder: Path, tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    copied: list[bytes] = []
    real_prepare = FakeRunner.prepare

    class Recording(FakeRunner):
        async def prepare(self, run_id: str, workspace: Path, *rest: Any) -> None:
            copied.extend(p.read_bytes() for p in workspace.rglob("*") if p.is_file())
            await real_prepare(self, run_id, workspace, *rest)

    runner = Recording(lambda copy: "127.0.0.1:9")
    with pytest.raises(LocalRunError, match="git folder"):
        await run_folder(folder, runner, connect[0], tmp_path, all_files=False, untracked=True)
    assert "prepare" not in runner.ops()
    assert not any(b"token-not-real" in data for data in copied)


async def test_a_git_folder_reached_through_a_git_file_is_never_copied(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    folder = two_pages(tmp_path)
    moved_git_folder(folder, "meta")
    await refused_without_the_token(folder, tmp_path, connect)


async def test_a_git_folder_whose_name_ends_in_a_space_is_never_copied(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    # git keeps the space in "gitdir: meta ", and a decoy called meta stands beside it.
    folder = two_pages(tmp_path)
    moved = moved_git_folder(folder, "meta ")
    (folder / "meta").mkdir()
    craft_index(moved / "index", ["footfall.toml", "meta /config"])
    await refused_without_the_token(folder, tmp_path, connect)


async def test_a_linked_worktrees_common_folder_is_never_copied(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    # The git folder is meta/worktrees/w, but the configuration is in meta, its common folder.
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    (folder / ".git").rename(folder / "meta")
    worktree = folder / "meta" / "worktrees" / "w"
    worktree.mkdir(parents=True)
    (worktree / "HEAD").write_text("ref: refs/heads/main\n")
    (worktree / "commondir").write_text("../..\n")
    (worktree / "gitdir").write_text(f"{folder / '.git'}\n")
    (folder / ".git").write_text("gitdir: meta/worktrees/w\n")
    (folder / ".gitignore").write_text("/meta/worktrees/\n")
    git(folder, "config", "remote.origin.url", TOKEN_URL)
    await refused_without_the_token(folder, tmp_path, connect)


async def test_a_folder_that_is_itself_the_git_folder_is_never_copied(
    tmp_path: Path, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    # Tested from inside the git folder, whose core.worktree is its parent: its config and
    # HEAD are listed at the top, where no folder above them is opened.
    top = tmp_path / "top"
    top.mkdir()
    git(top, "init", "-q")
    folder = top / "app"
    (top / ".git").rename(folder)
    subprocess.run([GIT, "--git-dir", str(folder), "config", "core.worktree", ".."], check=True)
    subprocess.run(
        [GIT, "--git-dir", str(folder), "config", "remote.origin.url", TOKEN_URL], check=True
    )
    app_files(folder)
    await refused_without_the_token(folder, tmp_path, connect)


async def test_all_files_never_copies_the_git_folder(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server)
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    git(folder, "config", "remote.origin.url", TOKEN_URL)
    other = tmp_path / "other"
    other.mkdir()
    moved_git_folder(other, "meta")
    (folder / "vendored").symlink_to(other)  # a link is copied as a link, never followed
    nested = folder / "lib"
    nested.mkdir()
    moved_git_folder(nested, "meta")  # a moved git folder, which only git can name
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    await run_folder(folder, runner, connect[0], tmp_path, all_files=True)
    assert not any(".git" in name.split("/") for name in runner.workspace_files)
    assert "lib/.git" not in runner.workspace_files
    assert not any(name.startswith(".git") for name in runner.workspace_files)


# ---------------------------------------------------------------- folders shaped like git folders


class Copying(FakeRunner):
    """Records every file the workspace holds when the runner is asked to prepare it."""

    def __init__(self, address: Callable[[str], str]) -> None:
        super().__init__(address)
        self.copied: list[bytes] = []

    async def prepare(self, run_id: str, workspace: Path, *rest: Any) -> None:
        self.copied.extend(p.read_bytes() for p in workspace.rglob("*") if p.is_file())
        await super().prepare(run_id, workspace, *rest)


@pytest.mark.parametrize("git_says", ["what it can", "nothing", "nothing it can read"])
async def test_all_files_leaves_out_every_folder_shaped_like_a_git_folder(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    git_says: str,
) -> None:
    serve_two_pages(app_server)
    folder = two_pages(tmp_path)
    outer = moved_git_folder(folder, "outer-meta")  # the repository's own, behind a .git file
    nested = folder / "lib"
    nested.mkdir()
    moved_git_folder(nested, "meta")  # a nested repository's, which the outer git never names
    if git_says == "nothing":
        monkeypatch.setattr(workspace, "_known_git_folders", lambda folder: frozenset())
    if git_says == "nothing it can read":
        with (outer / "config").open("a") as config:
            config.write("[core]\n\trepositoryformatversion = 99\n")
    runner = Copying(lambda copy: f"127.0.0.1:{app_server.port}")
    reports = await run_folder(folder, runner, connect[0], tmp_path, all_files=True)
    assert [r.status for r in reports] == ["finished"]
    assert not any(b"token-not-real" in data for data in runner.copied)
    files = runner.workspace_files
    assert not any(name.startswith(("lib/meta", "outer-meta")) for name in files), files
    assert "serve.py" in files


def outer_with_a_nested_repository(tmp_path: Path) -> Path:
    """An outer repository with a nested one whose git folder sits beside it, outside the
    nested folder: sub/.git names ../submeta, sub/ is ignored, and submeta/ is not."""
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    sub = folder / "sub"
    sub.mkdir()
    git(sub, "init", "-q")
    (sub / ".git").rename(folder / "submeta")
    (sub / ".git").write_text("gitdir: ../submeta\n")
    git(sub, "config", "remote.origin.url", TOKEN_URL)
    (folder / ".gitignore").write_text("sub/\n")
    return folder


async def test_an_untracked_git_folder_beside_its_worktree_is_left_out(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server)
    folder = outer_with_a_nested_repository(tmp_path)
    runner = Copying(lambda copy: f"127.0.0.1:{app_server.port}")
    reports = await run_folder(
        folder, runner, connect[0], tmp_path, all_files=False, untracked=True
    )
    assert [r.status for r in reports] == ["finished"]
    assert not any(b"token-not-real" in data for data in runner.copied)
    assert not any(name.startswith("submeta") for name in runner.workspace_files)
    assert "serve.py" in runner.workspace_files


async def test_a_tracked_git_fixture_is_still_copied(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    # A repository may commit a git folder as a test fixture; any clone would hold it.
    serve_two_pages(app_server)
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    fixture = folder / "fixtures" / "repo"
    (fixture / "objects").mkdir(parents=True)
    (fixture / "HEAD").write_text("ref: refs/heads/main\n")
    (fixture / "config").write_text("[core]\n\tbare = true\n")
    (fixture / "objects" / "README").write_text("empty\n")
    git(folder, "add", "fixtures")
    (fixture / "untracked-note").write_text("not committed\n")
    runner = Copying(lambda copy: f"127.0.0.1:{app_server.port}")
    await run_folder(folder, runner, connect[0], tmp_path, all_files=False, untracked=True)
    files = runner.workspace_files
    assert "fixtures/repo/HEAD" in files
    assert "fixtures/repo/config" in files
    assert "fixtures/repo/objects/README" in files
    assert "fixtures/repo/untracked-note" not in files  # untracked, inside a git-shaped folder


# ---------------------------------------------------------------- GitHub Actions


async def test_in_github_actions_the_orchestrator_writes_no_mask_command(
    tmp_path: Path,
    app_server: AppServer,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    # The orchestrator's output reaches a job log only through `docker compose logs`, which
    # prefixes each line, so a mask command written there would print the secret in clear.
    folder = two_pages(tmp_path, LOGIN_MANIFEST)

    class SeedFails(FakeRunner):
        async def prepare(self, run_id: str, workspace: Path, *rest: Any) -> None:
            self.envs.append(dict(rest[-1]))
            raise RunnerError("seed failed with exit code 1")

    async def unreachable(engine: str, endpoint: str) -> Browser:
        raise BrowserConnectError("never reached")

    caplog.set_level("DEBUG")
    runner = SeedFails(lambda copy: "127.0.0.1:9")
    row = await run_row(folder, runner, unreachable, tmp_path)
    assert (row.state, row.reason) == ("failed", "seed failed with exit code 1")
    password = runner.envs[0]["FOOTFALL_PASSWORD"]  # the seed step did get it
    captured = capfd.readouterr()  # what reaches the descriptors, which `sys.stdout` does too
    for text in (captured.out, captured.err):
        assert "::add-mask::" not in text
        assert password not in text
    assert "::add-mask::" not in caplog.text
    assert password not in caplog.text

    # The other secret the service makes, the browsers' endpoint path, is not masked either:
    # a run that reaches the browsers writes no mask command and no path.
    seen: list[str] = []

    async def never(engine: str, endpoint: str) -> Browser:
        seen.append(endpoint)
        raise BrowserConnectError("never reached")

    serve_two_pages(app_server)
    caplog.clear()
    second = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    await run_row(two_pages(tmp_path / "plain"), second, never, tmp_path)
    assert seen == [ENDPOINT]
    path = ENDPOINT.split("/", 3)[3]
    captured = capfd.readouterr()  # what reaches the descriptors, which `sys.stdout` does too
    for text in (captured.out, captured.err):
        assert "::add-mask::" not in text
        assert path not in text
    assert "::add-mask::" not in caplog.text
    assert path not in caplog.text


# ---------------------------------------------------------------- refusing a linked file


def refused_for(folder: Path, match: str) -> None:
    """The --all-files check, once a file with another name needs it, refuses the copy."""
    info = linked_file(folder)
    linked = workspace._known_linked(folder)
    with pytest.raises(LocalRunError, match=match) as caught:
        linked.holds(info)
    assert "--all-files" not in str(caught.value)  # advice that would not help


def test_a_commondir_that_is_a_fifo_is_refused_without_waiting(tmp_path: Path) -> None:
    folder = tmp_path / "source"
    app_files(folder)
    gitdir = folder / "g"
    shaped_folder(gitdir)
    (folder / ".git").write_text("gitdir: g\n")
    os.mkfifo(gitdir / "commondir")
    done: list[BaseException | None] = []

    def look() -> None:
        try:
            refused_for(folder, "not a plain file")
            done.append(None)
        except BaseException as error:  # noqa: BLE001  # reported below
            done.append(error)

    worker = threading.Thread(target=look, daemon=True)
    worker.start()
    worker.join(timeout=5)
    if worker.is_alive():  # free the reader that waits on the FIFO, then fail
        with contextlib.suppress(OSError):
            os.close(os.open(gitdir / "commondir", os.O_WRONLY | os.O_NONBLOCK))
        pytest.fail("discovery waited on a FIFO")
    assert done == [None], done


@pytest.mark.parametrize(
    ("make", "match"),
    [
        ("commondir-link", "not a plain file"),
        ("git-file-nul", "NUL"),
        ("gitdir-root", "not shaped like a git folder"),
        ("gitdir-elsewhere", "not shaped like a git folder"),
        ("no-gitdir-line", "cannot tell where"),
        # Not "link" alone: the advice's "the hard links" holds that whatever the reason.
        ("git-link", "is a link or another kind"),
        ("unreadable", "cannot read"),
        ("huge-line", "not shaped like a git folder"),
    ],
)
def test_a_git_entry_footfall_cannot_follow_refuses_a_linked_file(
    tmp_path: Path, make: str, match: str
) -> None:
    folder = tmp_path / "source"
    app_files(folder)
    git_file = folder / ".git"
    if make == "commondir-link":
        shaped_folder(folder / "g")
        git_file.write_text("gitdir: g\n")
        (folder / "g" / "commondir").symlink_to("/etc/hosts")
    elif make == "git-file-nul":
        git_file.write_bytes(b"gitdir: g\0h\n")
    elif make == "gitdir-root":
        git_file.write_text("gitdir: /\n")
    elif make == "gitdir-elsewhere":
        (folder / "plain").mkdir()
        git_file.write_text("gitdir: plain\n")
    elif make == "no-gitdir-line":
        git_file.write_text("not what git writes\n")
    elif make == "git-link":
        shaped_folder(folder / "real")
        git_file.symlink_to("real")
    elif make == "unreadable":
        git_file.write_text("gitdir: g\n")
        git_file.chmod(0)
    elif make == "huge-line":
        git_file.write_text("gitdir: " + "g" * 100_000)
    try:
        refused_for(folder, match)
    finally:
        if git_file.exists() and not git_file.is_symlink():
            git_file.chmod(0o644)


@pytest.mark.parametrize("own_setting", ["", "runc"])
async def test_a_runner_on_runc_has_footfall_test_say_so(
    tmp_path: Path,
    connect: tuple[Connect, list[tuple[str, str]]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    own_setting: str,
) -> None:
    """Audit N-15: the runner, not this process's environment, knows whether containers start
    without gVisor, so footfall test warns when the runner says so, and only once."""
    monkeypatch.setenv("FOOTFALL_RUNTIME", own_setting)
    folder = two_pages(tmp_path, LOGIN_MANIFEST)

    class OnRunc(FakeRunner):
        async def prepare(self, run_id: str, workspace: Path, *rest: Any) -> str:
            return "runc"

        async def start_app(self, *arguments: Any) -> str:
            raise RunnerError("start failed for this test")

    row = await run_row(folder, OnRunc(lambda copy: "127.0.0.1:9"), connect[0], tmp_path)
    assert (row.state, row.reason) == ("failed", "start failed for this test")
    err = capsys.readouterr().err
    # With FOOTFALL_RUNTIME=runc here too, the command has already said it, at its start.
    assert err.count(RUNC_WARNING) == (0 if own_setting == "runc" else 1)
