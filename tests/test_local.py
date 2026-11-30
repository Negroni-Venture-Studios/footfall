"""`test_folder`: one run of a local folder, from the manifest to the results, with fakes.

The runner is a fake that records each request. Most tests start every app copy as the same
`tests/app_server.py`; the sign-in tests run the demo app itself, seeded and served on
127.0.0.1 as the runner would run it in containers. The browsers are local Chromium with name
lookups switched off, and the model is a `FakeModel` or a scripted tester.
"""

import asyncio
import contextlib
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
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Browser, async_playwright

from footfall import local, workspace
from footfall.actions import MaskError
from footfall.browsers import BrowserConnectError, open_context
from footfall.local import (
    RUNC_WARNING,
    LocalRunError,
    NotReadyError,
    OutputError,
    format_table,
    new_run_id,
    test_folder,
    wait_ready,
)
from footfall.manifest import ManifestError
from footfall.personas import load_devices, load_personas, select
from footfall.runner.service import RunnerError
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
from tests.app_server import AppServer
from tests.conftest import MaskOutput

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo-app"
SCRIPTS = Path(__file__).parent / "fixtures" / "scripts"
FINISHES = f"fake:{SCRIPTS / 'finishes.json'}"
ENDPOINT = "ws://10.89.0.40:3000/bm90LWEtcmVhbC1wYXRoLWJ1dC1jbG9zZQ"
HOME = (
    "<!doctype html><title>Home</title><h1>Home</h1>"
    '<a href="/second" style="font-size:30px">Second</a>'
)
SECOND = "<!doctype html><title>Second</title><h1>Second page</h1>"
MANIFEST = """\
name = "Two pages"

[app]
runtime = "python3.13"
start = "python3 serve.py"
port = 8080
ready = "/healthz"
ready_timeout = 2
egress = ["api.example.com"]

[browser]
assets = ["fonts.example.com"]
"""
CHROMIUM_PERSONAS = ["low-vision", "one-handed"]  # both on Chromium devices, so one local browser


# ---------------------------------------------------------------- fakes


class FakeRunner:
    """Answers as the runner would, and records every request."""

    def __init__(self, address: Callable[[str], str]) -> None:
        self.address = address
        self.calls: list[tuple[Any, ...]] = []
        self.envs: list[dict[str, str]] = []
        self.log_text = ""
        self.fail: dict[str, Exception] = {}
        self.workspace_files: list[str] = []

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

    async def start_browsers(self, run_id: str, assets: Sequence[str]) -> str:
        self.calls.append(("start_browsers", run_id, tuple(assets)))
        self._maybe_fail("start_browsers")
        return ENDPOINT

    async def logs(self, run_id: str, copy: str) -> str:
        self.calls.append(("logs", run_id, copy))
        return self.log_text

    async def stop(self, run_id: str) -> None:
        self.calls.append(("stop", run_id))
        self._maybe_fail("stop")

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


def two_pages(tmp_path: Path, manifest: str = MANIFEST) -> Path:
    folder = tmp_path / "app"
    (folder / "footfall" / "briefs").mkdir(parents=True)
    (folder / "footfall.toml").write_text(manifest)
    (folder / "footfall" / "briefs" / "default.md").write_text("Look around both pages.\n")
    (folder / "serve.py").write_text("print('not run in these tests')\n")
    return folder


def serve_two_pages(app: AppServer) -> None:
    app.page("/", HOME)
    app.page("/second", SECOND)
    app.reply("/healthz", "ok", headers={"Content-Type": "text/plain"})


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
    out: Path | None = None,
) -> list[Any]:
    return await test_folder(
        folder,
        persona_ids=personas,
        brief_name=brief,
        focus=None,
        model_spec=model,
        out=out or tmp_path / "out",
        runner=runner,
        budget=budget or Budget(max_actions=8, max_seconds=120),
        connect_browser=connect_browser,
        workspaces=tmp_path / "workspaces",
        all_files=all_files,
        untracked=untracked,
    )


# ---------------------------------------------------------------- small parts


def test_new_run_id_matches_the_runners_rule() -> None:
    ids = {new_run_id() for _ in range(200)}
    assert len(ids) == 200
    assert all(re.fullmatch(r"r_[a-z2-7]{26}", run_id) for run_id in ids)


def test_test_folder_is_not_collected_as_a_test() -> None:
    assert test_folder.__test__ is False  # type: ignore[attr-defined]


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


# ---------------------------------------------------------------- whole runs


async def test_test_folder_writes_results(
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
    assert starts == [
        ("start_app", run_id, persona, "python3 serve.py", 8080, ("api.example.com",))
        for persona in CHROMIUM_PERSONAS
    ]
    assert ("start_browsers", run_id, ("fonts.example.com",)) in runner.calls
    assert runner.ops()[-1] == "stop"
    assert runner.ops().count("stop") == 1
    assert launches == [("chromium", ENDPOINT)]
    assert not workspace.exists()
    assert app_server.paths().count("/healthz") >= 2

    printed = capsys.readouterr().out
    assert re.split(r"\s{2,}", printed.splitlines()[0]) == [
        "persona",
        "status",
        "findings",
        "actions",
        "cost",
    ]
    assert re.split(r"\s{2,}", printed.splitlines()[1]) == [
        "low-vision",
        "finished",
        "1",
        "1",
        "$0.00",
    ]
    assert printed.splitlines()[-1] == OBSERVATIONS
    assert ENDPOINT not in printed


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

    async def recording_open(browser: Browser, persona: Any, device: Any, *rest: Any) -> Any:
        descriptors, origin, proxy = rest
        opened.append((persona.id, origin, proxy))
        return await real_open(browser, persona, device, descriptors, origin, proxy)

    def recording_executor(*args: Any, **options: Any) -> Any:
        executors.append(options["touch"])
        return real_executor(*args, **options)

    monkeypatch.setattr(local, "open_context", recording_open)
    monkeypatch.setattr(local, "Executor", recording_executor)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    reports = await test_folder(
        two_pages(tmp_path),
        persona_ids=["long-labels", "one-handed"],  # a laptop without touch, and a phone with it
        brief_name="default",
        focus=None,
        model_spec=FINISHES,
        out=tmp_path / "out",
        runner=runner,
        budget=Budget(max_actions=8, max_seconds=120),
        connect_browser=connect[0],
        workspaces=tmp_path / "workspaces",
        proxy_container="proxy-for-tests",
        all_files=True,
    )
    assert [r.status for r in reports] == ["finished", "finished"]
    origin = f"http://127.0.0.1:{app_server.port}"
    assert sorted(opened) == [
        ("long-labels", origin, "http://proxy-for-tests:3128"),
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
    with pytest.raises(NotReadyError) as caught:
        await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert time.monotonic() - started < 10
    assert "low-vision" in str(caught.value)
    assert "/healthz" in str(caught.value)
    assert "OSError: port in use" in caught.value.log_tail
    assert "\x1b" not in caught.value.log_tail  # no terminal escapes reach the operator
    assert ("logs", runner.calls[0][1], "low-vision") in runner.calls
    assert runner.ops()[-1] == "stop"
    assert "start_browsers" not in runner.ops()
    assert connect[1] == []
    assert list((tmp_path / "workspaces").iterdir()) == []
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
    with pytest.raises(RunnerError, match=f"{op} went wrong"):
        await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert runner.ops()[-1] == "stop"
    assert list((tmp_path / "workspaces").iterdir()) == []


async def test_stop_is_called_when_the_browsers_cannot_be_reached(
    tmp_path: Path, app_server: AppServer
) -> None:
    serve_two_pages(app_server)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")

    async def unreachable(engine: str, endpoint: str) -> Browser:
        raise BrowserConnectError("could not connect to the run's chromium browser")

    with pytest.raises(BrowserConnectError):
        await run_folder(two_pages(tmp_path), runner, unreachable, tmp_path)
    assert runner.ops()[-1] == "stop"


async def test_a_failed_stop_is_reported(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    runner.fail["stop"] = RunnerError("could not remove footfall-r_x-app-grace")
    with pytest.raises(RunnerError, match="could not remove"):
        await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert (tmp_path / "out" / "low-vision" / "report.json").exists()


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

    monkeypatch.setattr(local, "run_persona", kenji_breaks)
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
    assert runner.ops()[-1] == "stop"
    printed = capsys.readouterr().out
    assert re.split(r"\s{2,}", printed.splitlines()[2]) == [
        "one-handed",
        "failed",
        "0",
        "0",
        "$0.00",
    ]


async def forever(*arguments: Any, **options: Any) -> Any:
    """Stands in for a call to a browser container that keeps its connection and never answers."""
    await asyncio.Event().wait()


@pytest.mark.parametrize("part", ["open_context", "run_persona"])
async def test_a_persona_that_never_ends_is_stopped_at_its_hard_limit(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    part: str,
) -> None:
    serve_two_pages(app_server)
    monkeypatch.setattr(local, part, forever)
    monkeypatch.setattr(tester_loop, "MIN_TURN", 0.1)
    monkeypatch.setattr(local, "BROWSER_ALLOWANCE", 0.4)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    budget = Budget(max_seconds=0.5, grace_turns=0)  # a hard limit of 0.5 + 0.1 + 0.4 s
    started = time.monotonic()
    async with asyncio.timeout(15):  # a bound for this test, should the run keep none
        (report,) = await run_folder(
            two_pages(tmp_path), runner, connect[0], tmp_path, budget=budget
        )
    assert time.monotonic() - started < 10
    assert report.status == "failed"
    assert report.reason == (
        "the persona ran past its hard limit of 1 s, so Footfall stopped it; its actions are "
        "not counted, and its cost leaves out the model call it stopped"
    )
    written = json.loads((tmp_path / "out" / "low-vision" / "report.json").read_text())
    assert written["status"] == "failed"
    assert runner.ops()[-1] == "stop"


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
    """Every part of a persona that would use a browser, stood in for."""
    stand_in = NoBrowser()

    async def opened(*arguments: Any) -> NoBrowser:
        return stand_in

    async def connect_browser(engine: str, endpoint: str) -> Any:
        return stand_in

    monkeypatch.setattr(local, "open_context", opened)
    monkeypatch.setattr(local, "Guard", lambda origin, assets, **options: stand_in)
    monkeypatch.setattr(local, "Executor", lambda *arguments, **options: stand_in)
    return connect_browser


async def test_a_persona_stopped_at_its_hard_limit_reports_what_it_spent(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling R74: a persona stopped at its hard limit reported a cost of nothing, so the
    run's summary read low exactly when a run went wrong. It reports what its model calls
    cost before it was stopped, which the run's spend holds."""
    serve_two_pages(app_server)

    async def spends_then_hangs(**options: Any) -> Any:
        options["spend"].add(options["persona"].id, 0.75)
        await asyncio.Event().wait()

    connect_browser = without_a_browser(monkeypatch)
    monkeypatch.setattr(local, "run_persona", spends_then_hangs)
    monkeypatch.setattr(tester_loop, "MIN_TURN", 0.1)
    monkeypatch.setattr(local, "BROWSER_ALLOWANCE", 0.4)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    budget = Budget(max_seconds=0.5, grace_turns=0)  # a hard limit of 0.5 + 0.1 + 0.4 s
    async with asyncio.timeout(15):
        (report,) = await run_folder(
            two_pages(tmp_path), runner, connect_browser, tmp_path, budget=budget
        )
    assert report.status == "failed"
    assert "hard limit" in report.reason
    assert report.cost_usd == 0.75
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert summary["cost_usd"] == 0.75
    assert summary["personas"][0]["cost_usd"] == 0.75


async def test_every_persona_of_a_run_shares_its_cost_ceiling(
    tmp_path: Path, app_server: AppServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling R74: the operator's ceiling reaches each persona's loop as one spend, which the
    tested repository's manifest and brief have no say in."""
    serve_two_pages(app_server)
    spends: list[Any] = []

    async def records(**options: Any) -> Any:
        spends.append(options["spend"])
        raise CaptureError("no page here")

    connect_browser = without_a_browser(monkeypatch)
    monkeypatch.setattr(local, "run_persona", records)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    await test_folder(
        two_pages(tmp_path),
        persona_ids=CHROMIUM_PERSONAS,
        brief_name="default",
        focus=None,
        model_spec=FINISHES,
        out=tmp_path / "out",
        runner=runner,
        budget=Budget(),
        cost_ceiling_usd=4.25,
        connect_browser=connect_browser,
        workspaces=tmp_path / "workspaces",
        all_files=True,
    )
    assert len(spends) == 2
    assert spends[0] is spends[1]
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

    monkeypatch.setattr(local, "run_persona", fails)
    monkeypatch.setattr(local, "CLOSE_TIMEOUT", 0.2)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    task = asyncio.create_task(run_folder(two_pages(tmp_path), runner, connect_browser, tmp_path))
    done, _ = await asyncio.wait({task}, timeout=5)
    if not done:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        pytest.fail("the run was still waiting for its browser to close")
    (report,) = task.result()
    assert report.status == "failed"
    assert runner.ops()[-1] == "stop"


async def test_a_context_that_never_closes_closes_the_connection_to_the_browsers(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_two_pages(app_server)
    real_open = open_context
    browsers: list[Browser] = []

    async def never_closes(browser: Browser, *rest: Any) -> Any:
        context = await real_open(browser, *rest)
        browsers.append(browser)
        monkeypatch.setattr(context, "close", forever)
        return context

    monkeypatch.setattr(local, "open_context", never_closes)
    monkeypatch.setattr(local, "CLOSE_TIMEOUT", 0.5)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    started = time.monotonic()
    async with asyncio.timeout(15):  # a bound for this test, should the close keep none
        (report,) = await run_folder(two_pages(tmp_path), runner, connect[0], tmp_path)
    assert time.monotonic() - started < 10
    assert report.status == "finished"
    assert (tmp_path / "out" / "low-vision" / "report.json").exists()
    (browser,) = browsers
    assert not browser.is_connected()
    assert runner.ops()[-1] == "stop"


async def test_a_page_that_stops_answering_ends_only_its_persona(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_two_pages(app_server)
    closed: list[str] = []
    real_open = open_context

    async def tracking_open(browser: Browser, persona: Any, *rest: Any) -> Any:
        context = await real_open(browser, persona, *rest)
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
    monkeypatch.setattr(local, "open_context", tracking_open)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    reports = await run_folder(
        two_pages(tmp_path), runner, connect[0], tmp_path, personas=CHROMIUM_PERSONAS
    )
    assert [(r.persona, r.status) for r in reports] == [
        ("low-vision", "finished"),
        ("one-handed", "failed"),
    ]
    assert reports[1].reason == "the page stopped answering"
    assert sorted(closed) == CHROMIUM_PERSONAS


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
        await test_folder(
            top / "app",
            persona_ids=["low-vision"],
            brief_name="default",
            focus=None,
            model_spec=FINISHES,
            out=Path("x") / "results",
            runner=runner,
            budget=Budget(),
            connect_browser=no_browsers,
            workspaces=tmp_path / "workspaces",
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
    assert workspace._worktree_top(top / "app") == top.resolve()
    with pytest.raises(OutputError, match="is a link"):
        local._prepare_results(Path("x") / "results", [], workspace._worktree_top(top / "app"))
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
        await test_folder(
            top / "app",
            persona_ids=["low-vision"],
            brief_name="default",
            focus=None,
            model_spec=FINISHES,
            out=Path("x") / "results",
            runner=runner,
            budget=Budget(),
            connect_browser=no_browsers,
            workspaces=tmp_path / "workspaces",
            all_files=True,
        )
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
    folder = local._open_results(out, tested)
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
        local._open_results(tmp_path / "out-7140", two_pages(tmp_path))


@pytest.mark.usefixtures("no_umask")
def test_results_are_made_for_their_owner_alone(tmp_path: Path) -> None:
    (grace,) = select(load_personas(load_devices()), ["low-vision"])
    out = tmp_path / "new" / "out"
    results = local._prepare_results(out, [grace], two_pages(tmp_path))
    try:
        local._write_json(results.out, "summary.json", {"run": "r"}, None)
        # Each way `footfall test` writes in a persona's folder: the report, the trace's
        # lines, and the screenshots' folder and the screenshots in it (part B, Minor 9).
        persona = results.personas["low-vision"]
        local._write_json(persona, "report.json", {"persona": "low-vision"}, None)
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
    (grace,) = select(load_personas(load_devices()), ["low-vision"])
    out = tmp_path / "linked" / "deeper" / "out"
    local._prepare_results(out, [grace], two_pages(tmp_path)).close()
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
            local._write_json(folder, "report.json", {"summary": "s"}, None)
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


async def test_the_results_folder_is_left_out_of_the_copy(
    tmp_path: Path, app_server: AppServer, connect: tuple[Connect, list[tuple[str, str]]]
) -> None:
    serve_two_pages(app_server)
    folder = two_pages(tmp_path)
    (folder / "results" / "old").mkdir(parents=True)
    (folder / "results" / "old" / "report.json").write_text("{}")
    (folder / "link").symlink_to("/etc/hosts")
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    await test_folder(
        folder,
        persona_ids=["low-vision"],
        brief_name="default",
        focus=None,
        model_spec=FINISHES,
        out=folder / "results",
        runner=runner,
        budget=Budget(max_actions=8, max_seconds=120),
        connect_browser=connect[0],
        workspaces=tmp_path / "workspaces",
        all_files=True,
    )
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
    monkeypatch.setattr(local, "model_from_spec", lambda spec: tester)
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
    reports = await test_folder(
        demo_folder,
        persona_ids=["low-vision"],
        brief_name="default",
        focus=None,
        model_spec=f"fake:{script}",
        out=tmp_path / "out",
        runner=local_runner,
        budget=Budget(max_actions=8, max_seconds=120),
        connect_browser=connect[0],
        workspaces=tmp_path / "workspaces",
        all_files=True,
    )
    (report,) = reports
    assert report.status == "finished", report.reason
    password = local_runner.envs[0]["FOOTFALL_PASSWORD"]
    trace = (tmp_path / "out" / "low-vision" / "trace.jsonl").read_text()
    assert json.loads(trace.splitlines()[0])["path_before"] == "/"  # signed in, on the list
    assert password.encode() not in everything_written(tmp_path / "out")
    assert password not in capsys.readouterr().out


# ---------------------------------------------------------------- which files are copied


GIT = shutil.which("git") or "git"


def git(folder: Path, *arguments: str) -> None:
    subprocess.run([GIT, "-C", str(folder), *arguments], check=True, capture_output=True)


def git_output(folder: Path, *arguments: str) -> str:
    done = subprocess.run(
        [GIT, "-C", str(folder), *arguments], check=True, capture_output=True, text=True
    )
    return done.stdout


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
    await test_folder(
        folder,
        persona_ids=["low-vision"],
        brief_name="default",
        focus=None,
        model_spec=FINISHES,
        out=folder / "results",
        runner=runner,
        budget=Budget(max_actions=8, max_seconds=120),
        connect_browser=connect[0],
        workspaces=tmp_path / "workspaces",
        untracked=True,  # the results are untracked and not ignored, so git lists them
    )
    assert runner.workspace_files == ["footfall.toml", "footfall/briefs/default.md", "serve.py"]


F01_SECRET = ".env.f01-secret"
F01_PLAIN = "f01-notes-untracked.txt"


def tracked_two_pages(tmp_path: Path) -> Path:
    """The two-page app in a repository that tracks every file of it."""
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    git(folder, "add", ".")
    return folder


async def run_to_prepare(
    folder: Path, connect: Connect, tmp_path: Path, *, untracked: bool
) -> FakeRunner:
    """Run the folder in git's mode as far as preparing the app, which stops it there, with
    no browser needed, and return the runner, which saw the workspace."""
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    runner.fail["prepare"] = RunnerError("f01-stop-marker")
    with pytest.raises(RunnerError, match="f01-stop-marker"):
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
    with pytest.raises(ValueError, match="untracked and all_files"):
        await test_folder(
            two_pages(tmp_path),
            persona_ids=["low-vision"],
            brief_name="default",
            focus=None,
            model_spec=FINISHES,
            out=tmp_path / "out",
            runner=runner,
            budget=Budget(max_actions=8, max_seconds=120),
            workspaces=tmp_path / "workspaces",
            all_files=True,
            untracked=True,
        )
    assert runner.calls == []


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
    with pytest.raises(RunnerError, match="f07-stop-marker"):
        await run_folder(
            folder,
            runner,
            connect[0],
            tmp_path,
            all_files=mode == "all files",
            untracked=mode == "untracked",
        )
    assert runner.ops() == ["prepare", "stop"]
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
    with pytest.raises(RunnerError) as caught:
        await run_folder(folder, runner, connect[0], tmp_path)
    tail = caught.value.log_tail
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

    with pytest.raises(RunnerError) as caught:
        await run_folder(folder, StartFails(lambda copy: "127.0.0.1:9"), no_browsers, tmp_path)
    message = str(caught.value)
    assert "[password]" in message
    assert passwords[0] not in strip_invisible(clean_text(message, 10**9))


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
    with pytest.raises(NotReadyError) as caught:
        await run_folder(folder, runner, connect[0], tmp_path)
    assert_scrubbed(caught.value.log_tail, seen[0])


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
    real_write = local._write_json

    def write(folder: Folder, name: str, data: object, password: str | None) -> None:
        runner.calls.append(("written", folder.path.name, name))
        if folder.path.name == "one-handed":
            raise OSError(28, "No space left on device")
        real_write(folder, name, data, password)

    monkeypatch.setattr(local, "_write_json", write)
    reports = await run_folder(
        two_pages(tmp_path), runner, connect[0], tmp_path, personas=CHROMIUM_PERSONAS
    )
    assert [(r.persona, r.status) for r in reports] == [
        ("low-vision", "finished"),
        ("one-handed", "finished"),
    ]
    ops = [call[:2] for call in runner.calls]
    assert ops.index(("stop", ops[-1][1])) == len(ops) - 1
    assert ("written", "low-vision") in ops and ("written", "one-handed") in ops


async def test_every_persona_ends_before_a_failure_is_raised(
    tmp_path: Path,
    app_server: AppServer,
    connect: tuple[Connect, list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_two_pages(app_server)
    runner = FakeRunner(lambda copy: f"127.0.0.1:{app_server.port}")
    real_persona = local._Run.persona

    async def persona(self: Any, who: Any, *rest: Any) -> Any:
        if who.id == "one-handed":
            raise RuntimeError("one-handed's part broke at once")
        report = await real_persona(self, who, *rest)
        runner.calls.append(("ended", who.id))
        return report

    monkeypatch.setattr(local._Run, "persona", persona)
    with pytest.raises(RuntimeError, match="broke at once"):
        await run_folder(
            two_pages(tmp_path), runner, connect[0], tmp_path, personas=CHROMIUM_PERSONAS
        )
    ops = runner.ops()
    assert ops[-2:] == ["ended", "stop"]
    grace = json.loads((tmp_path / "out" / "low-vision" / "report.json").read_text())
    assert grace["status"] == "finished"  # not cut short when its browser was closed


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


def hostile_repository(folder: Path, marker: Path) -> None:
    """A repository whose listing would fetch a missing .gitignore lazily, through a promisor
    remote whose upload-pack command is a shell command of the repository's choosing."""
    folder.mkdir()
    git(folder, "init", "-q")
    (folder / "index.html").write_text("hi\n")
    git(folder, "add", "index.html")
    missing = "1234567890123456789012345678901234567890"
    git(folder, "update-index", "--add", "--cacheinfo", f"100644,{missing},.gitignore")
    git(folder, "update-index", "--skip-worktree", ".gitignore")
    git(folder, "config", "core.repositoryformatversion", "1")
    git(folder, "config", "extensions.partialClone", "origin")
    git(folder, "config", "remote.origin.url", str(folder))
    git(folder, "config", "remote.origin.promisor", "true")
    git(folder, "config", "remote.origin.uploadpack", f"touch {marker}; git-upload-pack")
    (folder / "notes.txt").write_text("untracked\n")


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

TOKEN_URL = "https://token-not-real@example.com/app.git"


def app_files(folder: Path) -> None:
    """The two-page app's own files, written into an existing folder."""
    (folder / "footfall" / "briefs").mkdir(parents=True)
    (folder / "footfall.toml").write_text(MANIFEST)
    (folder / "footfall" / "briefs" / "default.md").write_text("Look around both pages.\n")
    (folder / "serve.py").write_text("print('not run in these tests')\n")


def moved_git_folder(folder: Path, name: str) -> Path:
    """A repository whose git folder is `name`, reached through a .git file."""
    git(folder, "init", "-q")
    moved = folder / name
    (folder / ".git").rename(moved)
    (folder / ".git").write_text(f"gitdir: {name}\n")
    git(folder, "config", "remote.origin.url", TOKEN_URL)
    return moved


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


async def test_in_github_actions_the_password_is_masked_before_it_is_used(
    tmp_path: Path, mask_output: MaskOutput
) -> None:
    folder = two_pages(tmp_path, LOGIN_MANIFEST)
    printed: list[str] = []

    class SeedFails(FakeRunner):
        async def prepare(self, run_id: str, workspace: Path, *rest: Any) -> None:
            # The first use of the password: by now the mask must be in the log already.
            printed.append(mask_output.read())
            self.envs.append(dict(rest[-1]))
            raise RunnerError("seed failed with exit code 1")

    async def unreachable(engine: str, endpoint: str) -> Browser:
        raise BrowserConnectError("never reached")

    runner = SeedFails(lambda copy: "127.0.0.1:9")
    with pytest.raises(RunnerError):
        await run_folder(folder, runner, unreachable, tmp_path)
    password = runner.envs[0]["FOOTFALL_PASSWORD"]
    assert f"::add-mask::{password}\n" in printed[0]


async def test_outside_github_actions_nothing_is_masked(
    tmp_path: Path, mask_output: MaskOutput, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    folder = two_pages(tmp_path, LOGIN_MANIFEST)
    runner = FakeRunner(lambda copy: "127.0.0.1:9")
    runner.fail["prepare"] = RunnerError("seed failed with exit code 1")

    async def unreachable(engine: str, endpoint: str) -> Browser:
        raise BrowserConnectError("never reached")

    with pytest.raises(RunnerError):
        await run_folder(folder, runner, unreachable, tmp_path)
    assert mask_output.read() == ""


def shaped_folder(folder: Path, *names: str) -> Path:
    """A folder in the app shaped like a git folder, with the files named in it."""
    folder.mkdir(parents=True)
    (folder / "HEAD").write_text("ref: refs/heads/main\n")
    (folder / "objects").mkdir()
    for name in names:
        (folder / name).write_text(f"{name}\n")
    return folder


async def test_a_mask_that_cannot_be_written_stops_the_run_before_the_browsers_are_used(
    tmp_path: Path, app_server: AppServer
) -> None:
    """The browsers' path must not be used unmasked: a MaskError when it arrives stops the
    run, and the run is still stopped."""
    serve_two_pages(app_server)
    folder = two_pages(tmp_path)
    connected: list[str] = []

    class MaskFails(FakeRunner):
        async def start_browsers(self, run_id: str, assets: Sequence[str]) -> str:
            await super().start_browsers(run_id, assets)
            raise MaskError("the mask for a secret Footfall made could not be written")

    async def never(engine: str, endpoint: str) -> Browser:
        connected.append(endpoint)
        raise AssertionError("the browsers were used")

    runner = MaskFails(lambda copy: f"127.0.0.1:{app_server.port}")
    with pytest.raises(MaskError):
        await run_folder(folder, runner, never, tmp_path)
    assert connected == []
    assert runner.ops()[-1] == "stop"


def commit_all(folder: Path) -> None:
    git(folder, "add", "-A")
    git(
        folder,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "x",
    )


# ---------------------------------------------------------------- discovery, fix round 3


def linked_file(folder: Path) -> os.stat_result:
    """A file in the folder with a second name, so that the hard-link check must run."""
    os.link(folder / "serve.py", folder / "serve-again.py")
    return (folder / "serve-again.py").lstat()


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

    with pytest.raises(RunnerError):
        await run_folder(folder, OnRunc(lambda copy: "127.0.0.1:9"), connect[0], tmp_path)
    err = capsys.readouterr().err
    # With FOOTFALL_RUNTIME=runc here too, the command has already said it, at its start.
    assert err.count(RUNC_WARNING) == (0 if own_setting == "runc" else 1)
