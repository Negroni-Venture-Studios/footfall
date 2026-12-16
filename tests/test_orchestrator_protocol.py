"""The orchestrator's Unix socket: its five operations, through `serve` and
`OrchestratorClient`, and the service that serves them, `run_service`."""

import asyncio
import base64
import contextlib
import gc
import io
import json
import logging
import os
import socket
import stat
import tarfile
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.db import OperationalError, connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from footfall import anthropic_key
from footfall import audit as audit_module
from footfall import workspace as workspace_module
from footfall.accounts import WEBHOOK_SECRET, Accounts
from footfall.audit import record
from footfall.github import GitHub
from footfall.keyfiles import write_key
from footfall.manifest import MAX_NAME_LENGTH
from footfall.orchestrator import client as orchestrator_client
from footfall.orchestrator import client_documents, server
from footfall.orchestrator.approval import (
    DECLINED,
    NOT_AWAITING,
    NOT_YOURS_TO_APPROVE,
    ON_ITS_PAGE,
    UNAPPROVED,
    WAITS,
)
from footfall.orchestrator.checks import Deliveries
from footfall.orchestrator.client import (
    AppLine,
    AppsView,
    AuditEntry,
    Awaiting,
    ClientApproved,
    ClientDocument,
    FindingView,
    GroupView,
    HostsView,
    KeyView,
    OrchestratorClient,
    OrchestratorError,
    OrchestratorRefused,
    OrchestratorUnreachable,
    PersonAccess,
    PersonaChoice,
    PersonaLine,
    PersonasView,
    PersonSpend,
    RunListing,
    RunPage,
    RunSummary,
    SettingsView,
    SettingValue,
    SignIn,
    Started,
    TokenHolder,
    TokenRow,
    TokensView,
    submit_folder,
    wait_for,
)
from footfall.orchestrator.client_documents import BUSY_DOCUMENT
from footfall.orchestrator.doctor import Check
from footfall.orchestrator.from_github import SHORT_OF_DISK
from footfall.orchestrator.instance_settings import NAMES
from footfall.orchestrator.queue import RESTARTED, recover
from footfall.orchestrator.run import (
    CANCELLED,
    FAILED_FIRST,
    DatabaseOpenError,
    FetchFailed,
    execute,
)
from footfall.orchestrator.run_page import (
    NO_SUCH_SCREENSHOT,
    check_listed,
    describe,
    read_screenshot,
)
from footfall.orchestrator.server import (
    MAX_REQUEST,
    NO_KEY,
    OPERATIONS,
    UNUSABLE_DOCUMENT,
    WEB_OPERATIONS,
    PersonSpends,
    day_spend,
    default_callers,
    run_service,
    spent_by,
    spent_this_month,
)
from footfall.orchestrator.settings import Limits, LimitsError, load_limits
from footfall.orchestrator.visible import NO_ACCESS, NO_SUCH_RUN, NOT_YOURS
from footfall.peers import shared_group
from footfall.personas import Persona, load_devices, load_personas
from footfall.runner.service import RunnerError
from footfall.runs.models import (
    AgentToken,
    AuditEvent,
    Charge,
    Finding,
    FindingGroup,
    Instance,
    InstanceSettings,
    MonthSpend,
    Person,
    Readable,
    Run,
    RunPersona,
    Step,
)
from footfall.spend import DaySpend
from footfall.tester.model import DEFAULT_MODEL
from footfall.tester.report import OBSERVATIONS
from footfall.token_value import digest, new_value
from tests.folders import noise, two_pages
from tests.github_fake import FakeGitHub, client_for, github_fake, new_app, signature_for
from tests.orchestrator_fakes import (
    FINISHES,
    LIMITS,
    FakeExecute,
    Live,
    RecordingRunner,
    run_id,
    serving,
    start_fields,
    wait_for_socket,
    workspace_for,
)
from tests.test_client_documents import CALLBACK, PUBLIC, URL, Canned, answers, document, served

pytestmark = pytest.mark.usefixtures("async_database")


async def exchange(path: Path, data: bytes) -> dict[str, Any]:
    """Send raw bytes and return the decoded reply."""
    reader, writer = await asyncio.open_unix_connection(str(path))
    try:
        writer.write(data)
        writer.write_eof()
        await writer.drain()
        line = await reader.readline()
    finally:
        writer.close()
        await writer.wait_closed()
    reply: dict[str, Any] = json.loads(line)
    return reply


async def request(path: Path, op: str, /, **fields: Any) -> dict[str, Any]:
    return await exchange(path, json.dumps({"op": op, **fields}).encode() + b"\n")


async def settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


async def eventually(check: Any, seconds: float = 5.0) -> None:
    for _ in range(int(seconds / 0.01)):
        if await check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never became true")


async def row(run: str) -> Run:
    return await Run.objects.aget(id=run)


async def personas_of(run: str) -> dict[str, RunPersona]:
    return {p.persona: p async for p in RunPersona.objects.filter(run_id=run).order_by("pk")}


@pytest.fixture
def workspaces(tmp_path: Path) -> Path:
    folder = tmp_path / "workspaces"
    folder.mkdir()
    return folder


@pytest.fixture
async def live(workspaces: Path) -> AsyncIterator[Live]:
    async with serving(workspaces, FakeExecute(), serve_queue=False) as value:
        yield value


# ---------------------------------------------------------------- requests


async def test_a_request_with_an_unknown_field_is_refused_before_anything_runs(
    live: Live, workspaces: Path, tmp_path: Path
) -> None:
    run = run_id(1)
    workspace_for(workspaces, run, tmp_path)
    reply = await request(live.socket, "start", **start_fields(run), owner="someone")
    assert reply == {"ok": False, "error": "unexpected field: owner"}
    assert not await Run.objects.aexists()
    assert live.orchestrator.queue.place(run) is None


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (b"not json\n", "request is not valid JSON"),
        (b"[1, 2]\n", "request must be a JSON object"),
        (b'{"op": "drop_tables"}\n', "unknown op: 'drop_tables'"),
        (b'{"op": "status"}\n', "missing field: run_id"),
        (b'{"op": "status", "run_id": 7}\n', "run_id must be a run id"),
        (b'{"op": "status", "run_id": "r_../../etc"}\n', "run_id must be a run id"),
        (b'{"op": "runs", "limit": 5}\n', "unexpected field: limit"),
        (b'{"op": "status", "run_id": "r_abc"}', "request must end with a newline"),
    ],
)
async def test_a_malformed_request_is_refused(live: Live, data: bytes, error: str) -> None:
    reply = await exchange(live.socket, data)
    assert reply["ok"] is False
    assert reply["error"].startswith(error)


async def test_a_request_over_64_kib_is_refused(live: Live) -> None:
    padding = "x" * MAX_REQUEST
    reply = await exchange(
        live.socket, json.dumps({"op": "status", "run_id": padding}).encode() + b"\n"
    )
    assert reply == {"ok": False, "error": "request is larger than 64 KiB"}
    # The server is still there for the next.
    assert (await request(live.socket, "runs")) == {"ok": True, "result": []}


async def test_a_request_of_exactly_the_limit_is_read(live: Live) -> None:
    body = json.dumps({"op": "status", "run_id": ""}).encode()
    line = json.dumps({"op": "status", "run_id": "x" * (MAX_REQUEST - len(body))}).encode()
    assert len(line) == MAX_REQUEST
    reply = await exchange(live.socket, line + b"\n")
    # The line is read in full and refused for its run id, not for its size.
    assert reply["error"].startswith("run_id must be a run id")


# ---------------------------------------------------------------- start


async def test_start_makes_the_run_and_its_personas_and_queues_it(
    live: Live, workspaces: Path, tmp_path: Path
) -> None:
    first, second = run_id(2), run_id(3)
    workspace_for(workspaces, first, tmp_path)
    workspace_for(workspaces, second, tmp_path)
    started = await live.client.start(**start_fields(first))
    assert (started.run_id, started.place) == (first, 1)
    later = await live.client.start(**start_fields(second, personas=["one-handed"]))
    assert (later.run_id, later.place) == (second, 2)
    made = await row(first)
    assert (made.state, made.mode, made.app_name, made.source) == (
        "queued",
        "full",
        "Two pages",
        "/checkouts/two-pages",
    )
    assert (made.brief, made.focus, made.model) == ("default", "the second page", FINISHES)
    assert made.persona_ids == ["low-vision", "skims"]
    assert made.cost_ceiling_usd == Decimal("7.5")
    personas = await personas_of(first)
    assert {p: (r.device, r.status) for p, r in personas.items()} == {
        "low-vision": ("Pixel 7", "waiting"),
        "skims": ("Pixel 7", "waiting"),
    }
    assert live.orchestrator.queue.place(first) == 1
    assert live.orchestrator.queue.place(second) == 2


async def test_a_run_takes_the_instance_values_it_was_not_given(
    live: Live, workspaces: Path, tmp_path: Path
) -> None:
    await InstanceSettings.objects.acreate(
        model="claude-opus-5-5",
        run_ceiling_usd=Decimal("3"),
        default_personas=["one-handed", "skims"],
        max_actions=5,
    )
    run = run_id(20)
    workspace_for(workspaces, run, tmp_path)
    fields = start_fields(run, model=None, cost_ceiling_usd=None, personas=[])
    await live.client.start(**fields)
    made = await row(run)
    assert made.model == "claude-opus-5-5"
    assert made.cost_ceiling_usd == Decimal("3.00")
    assert made.persona_ids == ["one-handed", "skims"]
    assert made.max_actions == 5
    assert list(await personas_of(run)) == ["one-handed", "skims"]


async def test_a_run_that_names_its_values_keeps_them_over_the_instances(
    live: Live, workspaces: Path, tmp_path: Path
) -> None:
    await InstanceSettings.objects.acreate(
        model="claude-opus-5-5", run_ceiling_usd=Decimal("3"), default_personas=["skims"]
    )
    run = run_id(21)
    workspace_for(workspaces, run, tmp_path)
    await live.client.start(**start_fields(run))
    made = await row(run)
    assert (made.model, made.cost_ceiling_usd) == (FINISHES, Decimal("7.5"))
    assert made.persona_ids == ["low-vision", "skims"]


async def test_without_default_personas_a_run_naming_none_gets_the_first_few(
    workspaces: Path, tmp_path: Path
) -> None:
    limits = Limits(12, 12, 20, 50.0, 14)
    async with serving(workspaces, FakeExecute(), limits=limits, serve_queue=False) as live:
        await InstanceSettings.objects.acreate(personas_per_run=6)
        run = run_id(22)
        workspace_for(workspaces, run, tmp_path)
        await live.client.start(**start_fields(run, personas=[]))
        every = list(load_personas(load_devices()))
        assert (await row(run)).persona_ids == every[:6]


async def test_a_value_changed_in_settings_applies_to_the_next_run(
    workspaces: Path, tmp_path: Path
) -> None:
    limits = Limits(12, 12, 1, 50.0, 14)
    day = DaySpend(50.0, 0.0)
    async with serving(
        workspaces, FakeExecute(), limits=limits, serve_queue=False, day=day
    ) as live:
        first, second, third = run_id(23), run_id(24), run_id(25)
        for one in (first, second, third):
            workspace_for(workspaces, one, tmp_path)
        await live.client.start(**start_fields(first))
        with pytest.raises(OrchestratorRefused, match="queue already holds 1 runs"):
            await live.client.start(**start_fields(second))
        await InstanceSettings.objects.acreate(queued_runs=2, day_ceiling_usd=Decimal("5"))
        assert (await live.client.start(**start_fields(second))).place == 2
        assert day.ceiling_usd == 5.0
        await InstanceSettings.objects.filter(pk=1).aupdate(day_ceiling_usd=Decimal("9.5"))
        with pytest.raises(OrchestratorRefused, match="queue already holds 2 runs"):
            await live.client.start(**start_fields(third))
        assert day.ceiling_usd == 9.5


async def test_the_sweep_keeps_runs_for_the_days_in_settings(
    async_database: Path, tmp_path: Path
) -> None:
    results = tmp_path / "results"
    now = timezone.now()
    run = await Run.objects.acreate(
        mode="full",
        app_name="x",
        source="/x",
        brief="default",
        model=FINISHES,
        persona_ids=["skims"],
        cost_ceiling_usd=Decimal("1"),
        state="finished",
        finished_at=now - timedelta(days=2),
    )
    await server._sweep_once(LIMITS, results, lapse=no_lapse)
    assert await Run.objects.filter(id=run.id).aexists()  # 14 days by default
    await InstanceSettings.objects.acreate(retention_days=1)
    await server._sweep_once(LIMITS, results, lapse=no_lapse)
    assert not await Run.objects.filter(id=run.id).aexists()


async def test_a_full_run_takes_a_slot_for_each_persona_and_a_quick_run_one(
    live: Live, workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slots: dict[str, int] = {}
    real = live.orchestrator.queue.submit

    def submit(run: str, needed: int) -> int:
        slots[run] = needed
        return real(run, needed)

    monkeypatch.setattr(live.orchestrator.queue, "submit", submit)
    full, quick = run_id(4), run_id(5)
    three = ["low-vision", "skims", "one-handed"]
    for run in (full, quick):
        workspace_for(workspaces, run, tmp_path)
    await live.client.start(**start_fields(full, personas=three))
    await live.client.start(**start_fields(quick, personas=three, mode="quick"))
    assert slots == {full: 3, quick: 1}
    # A quick run runs no persona, so it has no persona rows.
    assert await personas_of(quick) == {}
    assert (await row(quick)).persona_ids == three


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"mode": "slow"}, "mode must be full or quick"),
        ({"personas": "low-vision"}, "personas must be a list of persona ids"),
        ({"personas": ["low-vision", 3]}, "personas must be a list of persona ids"),
        ({"personas": ["low-vision", "no-such-persona-7"]}, "'no-such-persona-7'"),
        ({"personas": ["skims", "skims"]}, "skims is named twice"),
        ({"model": "gpt-elsewhere"}, "cannot run model 'gpt-elsewhere'"),
        ({"model": "fake:/no/such/script-6.json"}, "cannot read the script"),
        ({"model": "fake:script.json"}, "model's fake: script must be given as an absolute path"),
        ({"model": "fake:./finishes.json"}, "must be given as an absolute path"),
        ({"cost_ceiling_usd": 0}, "cost_ceiling_usd must be a number of dollars"),
        ({"cost_ceiling_usd": 1000.01}, "cost_ceiling_usd must be a number of dollars"),
        ({"cost_ceiling_usd": 12.345}, "cost_ceiling_usd must be a number of dollars"),
        ({"cost_ceiling_usd": True}, "cost_ceiling_usd must be a number of dollars"),
        ({"cost_ceiling_usd": "12"}, "cost_ceiling_usd must be a number of dollars"),
        ({"cost_ceiling_usd": -3}, "cost_ceiling_usd must be a number of dollars"),
        ({"focus": 5}, "focus must be a string or null"),
        ({"source": None}, "source must be the tested folder's absolute path"),
        ({"source": "checkouts/app"}, "source must be the tested folder's absolute path"),
        ({"source": "/checkouts/a\u0000pp"}, "source must be the tested folder's absolute path"),
        ({"brief": "no-such-brief"}, "no-such-brief.md"),
        ({"brief": "../escape"}, "brief name '../escape'"),
    ],
)
async def test_start_checks_every_field_before_any_row_exists(
    live: Live, workspaces: Path, tmp_path: Path, changes: dict[str, Any], error: str
) -> None:
    run = run_id(6)
    workspace = workspace_for(workspaces, run, tmp_path)
    reply = await request(live.socket, "start", **start_fields(run, **changes))
    assert reply["ok"] is False
    assert error in reply["error"]
    assert not await Run.objects.aexists()
    assert live.orchestrator.queue.place(run) is None
    assert workspace.is_dir()  # the command line's to delete, not the orchestrator's


async def test_start_refuses_more_personas_than_a_run_may_have(
    workspaces: Path, tmp_path: Path
) -> None:
    limits = Limits(2, 12, 20, 50.0, 14)
    async with serving(workspaces, FakeExecute(), limits=limits, serve_queue=False) as live:
        run = run_id(7)
        workspace_for(workspaces, run, tmp_path)
        three = ["low-vision", "skims", "one-handed"]
        for mode in ("full", "quick"):
            with pytest.raises(OrchestratorRefused, match="at most 2 personas, not 3"):
                await live.client.start(**start_fields(run, personas=three, mode=mode))
        assert not await Run.objects.aexists()


async def test_the_limit_is_checked_before_the_duplicates_are_looked_for(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A request of 64 KiB holds thousands of ids; none is compared with another once there
    # are more than a run may have.
    limits = Limits(2, 12, 20, 50.0, 14)
    async with serving(workspaces, FakeExecute(), limits=limits, serve_queue=False) as live:
        run = run_id(11)
        workspace_for(workspaces, run, tmp_path)
        same = ["skims"] * 3
        with pytest.raises(OrchestratorRefused, match="at most 2 personas, not 3"):
            await live.client.start(**start_fields(run, personas=same))
        # Within the limit, a repeat is still named.
        with pytest.raises(OrchestratorRefused, match="skims is named twice"):
            await live.client.start(**start_fields(run, personas=["skims", "skims"]))
        # The check is linear, not quadratic, in the list's length.
        many = [f"p{n}" for n in range(5_000)]
        reply = await request(live.socket, "start", **start_fields(run, personas=many))
        assert reply["error"] == "a run may have at most 2 personas, not 5000"


async def test_start_refuses_a_run_id_whose_workspace_is_missing(live: Live) -> None:
    run = run_id(8)
    with pytest.raises(OrchestratorRefused, match=f"the workspace for {run}"):
        await live.client.start(**start_fields(run))
    assert not await Run.objects.aexists()
    assert live.orchestrator.queue.place(run) is None


@pytest.mark.parametrize("kind", ["link", "file"])
async def test_start_refuses_a_workspace_that_is_not_a_real_folder(
    live: Live, workspaces: Path, tmp_path: Path, kind: str
) -> None:
    run = run_id(9)
    real = workspace_for(workspaces, run_id(10), tmp_path)
    if kind == "link":
        (workspaces / run).symlink_to(real)
    else:
        (workspaces / run).write_text("not a folder")
    with pytest.raises(OrchestratorRefused, match="is not a folder"):
        await live.client.start(**start_fields(run))
    assert not await Run.objects.aexists()


async def test_start_refuses_a_run_id_that_already_has_a_row(
    live: Live, workspaces: Path, tmp_path: Path
) -> None:
    run = run_id(11)
    workspace_for(workspaces, run, tmp_path)
    await live.client.start(**start_fields(run))
    with pytest.raises(OrchestratorRefused, match=f"{run} already exists"):
        await live.client.start(**start_fields(run, personas=["one-handed"]))
    assert (await row(run)).persona_ids == ["low-vision", "skims"]
    assert live.orchestrator.queue.place(run) == 1


async def test_a_full_run_with_no_key_is_refused_and_leaves_nothing(
    workspaces: Path, tmp_path: Path
) -> None:
    run = run_id(14)
    workspace_for(workspaces, run, tmp_path)
    async with serving(workspaces, FakeExecute(), has_key=lambda: False) as live:
        with pytest.raises(OrchestratorRefused, match="no Anthropic API key") as caught:
            await live.client.start(**start_fields(run, model=DEFAULT_MODEL))
        assert str(caught.value) == NO_KEY
        assert not await Run.objects.filter(id=run).aexists()
        assert live.orchestrator.queue.place(run) is None


async def test_a_full_run_with_no_model_named_and_no_key_is_refused(
    workspaces: Path, tmp_path: Path
) -> None:
    """The null model becomes the instance's real model, which needs the key."""
    await InstanceSettings.objects.acreate(model="claude-opus-5-5")
    run = run_id(26)
    workspace_for(workspaces, run, tmp_path)
    async with serving(workspaces, FakeExecute(), has_key=lambda: False) as live:
        with pytest.raises(OrchestratorRefused, match="no Anthropic API key") as caught:
            await live.client.start(**start_fields(run, model=None))
        assert str(caught.value) == NO_KEY
        assert not await Run.objects.filter(id=run).aexists()
        # With the key's absence the only difference, a quick run takes the same null.
        quick = run_id(27)
        workspace_for(workspaces, quick, tmp_path)
        await live.client.start(**start_fields(quick, model=None, mode="quick"))
        assert (await row(quick)).model == "claude-opus-5-5"


async def test_a_run_naming_no_personas_on_an_instance_with_none_is_refused_clearly(
    live: Live, workspaces: Path, tmp_path: Path
) -> None:
    await InstanceSettings.objects.acreate(default_personas=[])
    run = run_id(28)
    workspace_for(workspaces, run, tmp_path)
    with pytest.raises(OrchestratorRefused) as caught:
        await live.client.start(**start_fields(run, personas=[]))
    assert str(caught.value) == "This instance has no default personas, and the run names none."
    assert not await Run.objects.aexists()


async def test_a_full_run_of_a_real_model_with_a_key_is_queued(
    workspaces: Path, tmp_path: Path
) -> None:
    run = run_id(15)
    workspace_for(workspaces, run, tmp_path)
    async with serving(workspaces, FakeExecute(), serve_queue=False) as live:
        await live.client.start(**start_fields(run, model=DEFAULT_MODEL))
        assert live.orchestrator.queue.place(run) == 1


async def test_with_no_key_a_quick_run_and_a_fake_model_still_start(
    workspaces: Path, tmp_path: Path
) -> None:
    quick, fake = run_id(16), run_id(17)
    for run in (quick, fake):
        workspace_for(workspaces, run, tmp_path)
    async with serving(workspaces, FakeExecute(), serve_queue=False, has_key=lambda: False) as live:
        await live.client.start(**start_fields(quick, mode="quick", model=DEFAULT_MODEL))
        await live.client.start(**start_fields(fake, model=FINISHES))
        assert live.orchestrator.queue.place(quick) == 1
        assert live.orchestrator.queue.place(fake) == 2


async def test_a_bad_model_is_refused_before_the_key_is_looked_for(
    workspaces: Path, tmp_path: Path
) -> None:
    run = run_id(18)
    workspace_for(workspaces, run, tmp_path)
    async with serving(workspaces, FakeExecute(), has_key=lambda: False) as live:
        with pytest.raises(OrchestratorRefused) as caught:
            await live.client.start(**start_fields(run, model="no-such-model"))
        assert str(caught.value) != NO_KEY


def test_the_default_check_reads_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key-7731")
    assert server._key_in_environment()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    assert not server._key_in_environment()
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert not server._key_in_environment()


async def test_a_full_queue_refuses_and_leaves_no_row(workspaces: Path, tmp_path: Path) -> None:
    limits = Limits(12, 12, 1, 50.0, 14)
    async with serving(workspaces, FakeExecute(), limits=limits, serve_queue=False) as live:
        first, second = run_id(12), run_id(13)
        for run in (first, second):
            workspace_for(workspaces, run, tmp_path)
        await live.client.start(**start_fields(first))
        with pytest.raises(OrchestratorRefused, match="the queue already holds 1 runs"):
            await live.client.start(**start_fields(second))
        assert [r.id async for r in Run.objects.all()] == [first]
        assert not await RunPersona.objects.filter(run_id=second).aexists()


async def test_a_cancel_while_a_refused_run_is_made_leaves_nothing_behind(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel can arrive while `start` is still making the run's rows, before the queue has
    the run. If the queue then refuses it, neither the run nor the cancel's event is left."""
    made = threading.Event()
    go_on = threading.Event()
    real = server._make

    def slow_make(fields: Any, checked: Any, max_actions: int) -> None:
        real(fields, checked, max_actions)
        made.set()
        go_on.wait(timeout=10)

    monkeypatch.setattr(server, "_make", slow_make)
    limits = Limits(12, 12, 0, 50.0, 14)  # a queue that takes nothing
    async with serving(workspaces, FakeExecute(), limits=limits, serve_queue=False) as live:
        run = run_id(30)
        workspace_for(workspaces, run, tmp_path)
        asked = asyncio.Event()
        real_cancel = live.orchestrator.queue.cancel

        def cancel(run: str) -> bool:
            # The cancel hands its read of the row to the async ORM's one thread in the same
            # step as this, so once this is called the read waits behind the rows being made.
            asked.set()
            return real_cancel(run)

        monkeypatch.setattr(live.orchestrator.queue, "cancel", cancel)
        starting = asyncio.create_task(live.client.start(**start_fields(run)))
        await asyncio.to_thread(made.wait, 10)
        cancelling = asyncio.create_task(live.client.cancel(run))
        await asked.wait()
        go_on.set()
        assert await cancelling == "queued"
        with pytest.raises(OrchestratorRefused, match="the queue already holds 0 runs"):
            await starting
        assert not await Run.objects.aexists()
        assert live.orchestrator.running() == []


# ---------------------------------------------------------------- status, results, runs


async def test_status_says_the_state_the_personas_the_spend_and_the_place(
    live: Live, workspaces: Path, tmp_path: Path
) -> None:
    first, second = run_id(14), run_id(15)
    for run in (first, second):
        workspace_for(workspaces, run, tmp_path)
    await live.client.start(**start_fields(first))
    await live.client.start(**start_fields(second))
    await RunPersona.objects.filter(run_id=second, persona="skims").aupdate(
        status="failed", reason="RuntimeError"
    )
    at = datetime.now(UTC)
    for usd in ("0.104", "0.2"):
        await Charge.objects.acreate(
            run_id=second,
            spender="skims",
            model="m",
            usd=Decimal(usd),
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cache_write_tokens=0,
            at=at,
        )
    status = await live.client.status(second)
    assert (status.run_id, status.state, status.reason, status.mode) == (
        second,
        "queued",
        "",
        "full",
    )
    assert status.place == 2
    assert status.merge_status == "not run"
    assert status.cost_usd == 0.30  # 0.304, to the cent
    assert [(p.persona, p.status, p.reason) for p in status.personas] == [
        ("low-vision", "waiting", ""),
        ("skims", "failed", "RuntimeError"),
    ]
    live.orchestrator.queue.cancel(first)
    await Run.objects.filter(id=second).aupdate(state="running", merge_status="merged")
    status = await live.client.status(second)
    assert (status.state, status.place, status.merge_status) == ("running", None, "merged")


async def test_an_unknown_run_is_refused_by_name(live: Live) -> None:
    run = run_id(16)
    for op in ("status", "results", "cancel"):
        reply = await request(live.socket, op, run_id=run)
        assert reply == {"ok": False, "error": f"there is no run {run}"}


async def test_results_are_the_runs_results_labelled_as_observations(
    live: Live, workspaces: Path, tmp_path: Path
) -> None:
    run = run_id(17)
    workspace_for(workspaces, run, tmp_path)
    await live.client.start(**start_fields(run))
    results = await live.client.results(run)
    assert next(iter(results.items())) == ("note", OBSERVATIONS)
    assert results["run"]["id"] == run
    assert [p["persona"] for p in results["personas"]] == ["low-vision", "skims"]


async def test_runs_lists_the_50_newest_newest_first(live: Live) -> None:
    made = []
    base = datetime(2026, 11, 1, tzinfo=UTC)
    for n in range(52):
        made.append(
            await Run.objects.acreate(
                mode="quick" if n % 2 else "full",
                app_name=f"App {n}",
                source="/s",
                brief="default",
                model=FINISHES,
                cost_ceiling_usd=Decimal(1),
            )
        )
        await Run.objects.filter(id=made[-1].id).aupdate(created_at=base + timedelta(hours=n))
    await Run.objects.filter(id=made[51].id).aupdate(
        state="finished", finished_at=base + timedelta(days=5)
    )
    listed = await live.client.runs()
    assert len(listed) == 50
    assert [line.run_id for line in listed] == [r.id for r in reversed(made[2:])]
    newest = listed[0]
    assert (newest.state, newest.mode, newest.app_name) == ("finished", "quick", "App 51")
    assert newest.created_at == (base + timedelta(hours=51)).isoformat()
    assert newest.finished_at == (base + timedelta(days=5)).isoformat()
    assert listed[1].finished_at is None


# ---------------------------------------------------------------- cancel


async def test_cancel_takes_a_queued_run_off_the_queue(
    live: Live, workspaces: Path, tmp_path: Path
) -> None:
    run = run_id(18)
    workspace = workspace_for(workspaces, run, tmp_path)
    await live.client.start(**start_fields(run))
    assert await live.client.cancel(run) == "cancelled"
    assert live.orchestrator.queue.place(run) is None
    cancelled = await row(run)
    assert (cancelled.state, cancelled.reason) == ("cancelled", CANCELLED)
    assert cancelled.finished_at is not None
    assert {p: (r.status, r.reason) for p, r in (await personas_of(run)).items()} == {
        "low-vision": ("failed", CANCELLED),
        "skims": ("failed", CANCELLED),
    }
    # Nothing will run it, so its workspace goes now.
    assert not workspace.exists()


async def test_cancel_sets_a_started_runs_event(workspaces: Path, tmp_path: Path) -> None:
    execute = FakeExecute()
    async with serving(workspaces, execute) as live:
        run = run_id(19)
        workspace_for(workspaces, run, tmp_path)
        await live.client.start(**start_fields(run))

        async def running() -> bool:
            return (await row(run)).state == "running"

        await eventually(running)
        assert not execute.events[run].is_set()
        assert await live.client.cancel(run) == "running"
        assert execute.events[run].is_set()

        async def ended() -> bool:
            return execute.ended == [run]

        await eventually(ended)
        assert (await row(run)).state == "cancelled"
        await settle()
        # The run has ended, so its event is forgotten.
        assert live.orchestrator.running() == []


async def test_a_cancel_that_read_queued_leaves_no_event_for_a_run_that_ended_meanwhile(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    execute = FakeExecute()
    async with serving(workspaces, execute) as live:
        run = run_id(31)
        workspace_for(workspaces, run, tmp_path)
        await live.client.start(**start_fields(run))
        execute.release.set()

        async def ended() -> bool:
            return execute.ended == [run] and live.orchestrator.running() == []

        await eventually(ended)
        real = server._state_of
        reads: list[str] = []

        def stale(run_id: str) -> str:
            # The cancel's first read is of the row as it was while the run was still queued;
            # by the time the cancel acts on it, the run has started and ended.
            reads.append(run_id)
            return "queued" if len(reads) == 1 else real(run_id)

        monkeypatch.setattr(server, "_state_of", stale)
        answer = await live.orchestrator.cancel(run)
        assert answer["state"] == "finished"  # as it read the row again
        await settle()
        assert live.orchestrator.running() == []
        assert (await row(run)).state == "finished"


async def test_cancel_changes_nothing_for_a_run_that_is_over(
    live: Live, workspaces: Path, tmp_path: Path
) -> None:
    for n, state in enumerate(("finished", "failed", "cancelled"), start=20):
        run = run_id(n)
        workspace_for(workspaces, run, tmp_path)
        await live.client.start(**start_fields(run))
        live.orchestrator.queue.cancel(run)
        await Run.objects.filter(id=run).aupdate(state=state, reason="as it was")
        assert await live.client.cancel(run) == state
        assert ((await row(run)).state, (await row(run)).reason) == (state, "as it was")


async def test_a_run_whose_execute_raises_is_failed_by_class_and_the_queue_goes_on(
    workspaces: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    execute = FakeExecute(fail=RuntimeError("secret-marker-in-a-message"))
    async with serving(workspaces, execute) as live:
        first, second = run_id(23), run_id(24)
        workspace = workspace_for(workspaces, first, tmp_path)
        workspace_for(workspaces, second, tmp_path)
        with caplog.at_level(logging.ERROR):
            await live.client.start(**start_fields(first, personas=list(_twelve())))

            async def failed() -> bool:
                return (await row(first)).state == "failed"

            await eventually(failed)
        failed_row = await row(first)
        assert failed_row.reason == "RuntimeError"
        assert failed_row.finished_at is not None
        assert {r.reason for r in (await personas_of(first)).values()} == {FAILED_FIRST}
        assert not workspace.exists()
        assert "RuntimeError" in caplog.text
        assert "secret-marker-in-a-message" not in caplog.text
        # Its twelve slots are free again, so the next run starts.
        execute.fail = None
        await live.client.start(**start_fields(second, personas=list(_twelve())))

        async def started() -> bool:
            return second in execute.started

        await eventually(started)
        assert live.orchestrator.running() == [second]


def _twelve() -> list[str]:
    return [
        "largest-text",
        "low-vision",
        "edge-cases",
        "right-to-left",
        "in-a-hurry",
        "first-visit",
        "one-handed",
        "tablet-layout",
        "skims",
        "less-motion",
        "long-labels",
        "unusual-text",
    ]


# ---------------------------------------------------------------- who is calling


async def test_a_user_it_does_not_know_is_refused_before_it_writes_anything(
    workspaces: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=server.LOG.name)
    callers = {os.getuid() + 1: OPERATIONS}
    async with serving(workspaces, FakeExecute(), serve_queue=False, callers=callers) as live:
        reader, writer = await asyncio.open_unix_connection(str(live.socket))
        try:
            async with asyncio.timeout(1):
                line = await reader.readline()
        finally:
            writer.close()
            await writer.wait_closed()
        assert json.loads(line) == {
            "ok": False,
            "error": f"this socket does not answer user {os.getuid()}",
        }
        assert live.orchestrator.running() == []
    assert [r.getMessage() for r in caplog.records] == [
        f"refused a connection from user {os.getuid()}"
    ]


async def test_a_caller_whose_user_cannot_be_read_is_refused(
    workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "peer_uid", lambda sock: None)
    async with serving(workspaces, FakeExecute(), serve_queue=False) as live:
        reader, writer = await asyncio.open_unix_connection(str(live.socket))
        try:
            async with asyncio.timeout(1):
                line = await reader.readline()
        finally:
            writer.close()
            await writer.wait_closed()
    assert json.loads(line) == {
        "ok": False,
        "error": "this socket does not answer an unknown user",
    }


async def row_count() -> int:
    return await Run.objects.acount()


async def test_the_web_user_may_not_cancel_or_read_runs_without_a_person(
    workspaces: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=server.LOG.name)
    await Person.objects.acreate(github_id=WALKER, login="octocat", allowed=True, checked_at=NOW)
    run = run_id(0)
    callers = {os.getuid(): WEB_OPERATIONS}
    async with serving(workspaces, FakeExecute(), serve_queue=False, callers=callers) as live:
        workspace_for(workspaces, run, tmp_path)
        start_reply = await request(live.socket, "start", **start_fields(run))
        assert live.orchestrator.queue.place(run) is None
        assert await row_count() == 0
        # A run the command line started, which the web user may not reach without a person.
        await live.orchestrator.start(start_fields(run))
        refused = {
            op: await request(live.socket, op, **fields)
            for op, fields in (
                ("cancel", {"run_id": run}),
                ("status", {"run_id": run}),
                ("results", {"run_id": run}),
                ("runs", {}),
            )
        }
        listed = await request(live.socket, "runs_for", by=WALKER)
        assert live.orchestrator.queue.place(run) == 1
        assert (await row(run)).state == "queued"
    assert start_reply == {"ok": False, "error": f"user {os.getuid()} may not ask for start"}
    for op, reply in refused.items():
        assert reply == {"ok": False, "error": f"user {os.getuid()} may not ask for {op}"}
    assert listed == {"ok": True, "result": []}  # octocat reads no repository
    assert [r.getMessage() for r in caplog.records] == [
        f"refused user {os.getuid()} the operation {op}"
        for op in ("start", "cancel", "status", "results", "runs")
    ]


def test_the_default_callers_are_the_orchestrators_own_user_and_the_web_process() -> None:
    assert default_callers() == {os.geteuid(): OPERATIONS, 10002: WEB_OPERATIONS}
    assert {
        "start",
        "start_from_github",
        "status",
        "results",
        "cancel",
        "runs",
        "runs_for",
        "kept_days",
        "run_page",
        "stop",
        "screenshot",
        "doctor",
        "github",
        "create_app",
        "install",
        "sign_in",
        "person",
        "audit",
        "deliver",
        "settings",
        "change_settings",
        "set_key",
        "set_person_ceiling",
        "audit_log",
        "tokens",
        "make_token",
        "revoke_token",
        "agent_token",
        "apps",
        "personas",
        "run_results",
        "approve",
        "drop",
        "oauth_person",
        "approve_client",
        "allowed_clients",
        "client_document",
        "revoke_client",
    } == OPERATIONS
    assert {
        "start_from_github",
        "runs_for",
        "kept_days",
        "run_page",
        "stop",
        "screenshot",
        "github",
        "create_app",
        "install",
        "sign_in",
        "person",
        "audit",
        "deliver",
        "settings",
        "change_settings",
        "set_key",
        "set_person_ceiling",
        "audit_log",
        "tokens",
        "make_token",
        "revoke_token",
        "agent_token",
        "apps",
        "personas",
        "run_results",
        "approve",
        "drop",
        "oauth_person",
        "approve_client",
        "allowed_clients",
        "client_document",
        "revoke_client",
    } == WEB_OPERATIONS
    assert len(OPERATIONS) == 38
    assert len(WEB_OPERATIONS) == 32


# ---------------------------------------------------------------- the GitHub operations

SECRET = "hook-c0de"
EVENT_REFUSAL = "event must be a GitHub event's name, up to 64 lower-case letters and _"
DELIVERY_REFUSAL = "delivery must be a delivery's id, up to 64 letters, digits and -"
SIGNATURE_REFUSAL = "signature must be sha256= and 64 lower-case hexadecimal digits"
BODY_REFUSAL = "body must be a delivery's body in base64, of at most 40 KiB"


class AskCounter:
    def __init__(self) -> None:
        self.asked = 0

    def ask(self) -> None:
        self.asked += 1


def deliveries_for(secret: str | None = SECRET) -> tuple[Deliveries, AskCounter]:
    counter = AskCounter()

    async def known() -> str | None:
        return secret

    async def revoke(person_id: int) -> bool:
        return False

    return Deliveries(secret=known, revoke=revoke, ask=counter.ask), counter


def delivery_fields(body: bytes, secret: str = SECRET) -> dict[str, Any]:
    return {
        "event": "installation",
        "delivery": "9f1c0e7a-5b1d-11ee-8c99",
        "signature": signature_for(secret, body),
        "body": base64.b64encode(body).decode(),
    }


async def test_the_largest_delivery_fits_on_the_socket(workspaces: Path) -> None:
    body = bytes(range(256)) * 160  # 40,960 bytes
    fields = {
        "event": "e" * 64,
        "delivery": "d" * 64,
        "signature": signature_for(SECRET, body),
        "body": base64.b64encode(body).decode(),
    }
    assert len(json.dumps({"op": "deliver", **fields}).encode()) + 1 <= MAX_REQUEST
    deliveries, counter = deliveries_for()
    callers = {os.getuid(): WEB_OPERATIONS}
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, callers=callers, deliveries=deliveries
    ) as live:
        reply = await request(live.socket, "deliver", **fields)
    assert reply == {"ok": True, "result": {"taken": True}}
    assert counter.asked == 1


@pytest.mark.parametrize("size", [40_961, 40_962, 40_963])
async def test_a_body_over_40_kib_is_refused_at_the_socket(live: Live, size: int) -> None:
    fields = delivery_fields(bytes(size))
    reply = await request(live.socket, "deliver", **fields)
    assert reply == {"ok": False, "error": BODY_REFUSAL}


@pytest.mark.parametrize(
    "field, value, error",
    [
        ("event", "Ping", EVENT_REFUSAL),
        ("event", "a-b", EVENT_REFUSAL),
        ("event", "e" * 65, EVENT_REFUSAL),
        ("delivery", "a/b", DELIVERY_REFUSAL),
        ("delivery", "d" * 65, DELIVERY_REFUSAL),
        ("signature", "sha1=" + "a" * 40, SIGNATURE_REFUSAL),
        ("signature", "sha256=" + "A" * 64, SIGNATURE_REFUSAL),
        ("signature", "sha256=" + "a" * 63, SIGNATURE_REFUSAL),
        ("body", "@@@@", BODY_REFUSAL),
        ("body", 7, BODY_REFUSAL),
    ],
)  # fmt: skip
async def test_a_delivery_of_the_wrong_shape_is_refused(
    live: Live, field: str, value: object, error: str
) -> None:
    fields = {**delivery_fields(b"{}"), field: value}
    reply = await request(live.socket, "deliver", **fields)
    assert reply == {"ok": False, "error": error}


async def test_deliver_needs_the_github_settings(live: Live) -> None:
    reply = await request(live.socket, "deliver", **delivery_fields(b"{}"))
    assert reply == {"ok": False, "error": "this orchestrator has no GitHub settings"}


async def test_a_delivery_goes_through_the_client(workspaces: Path) -> None:
    deliveries, counter = deliveries_for()
    body = b'{"action": "added"}'
    async with serving(workspaces, FakeExecute(), serve_queue=False, deliveries=deliveries) as live:
        assert await live.client.deliver("installation", "d-1", signature_for(SECRET, body), body)
        assert not await live.client.deliver(
            "installation", "d-2", signature_for("another", body), body
        )
    assert counter.asked == 1


async def test_a_code_with_a_slash_is_refused_at_the_socket(live: Live) -> None:
    reply = await request(live.socket, "create_app", code="a/../b")
    assert reply == {
        "ok": False,
        "error": "code must be letters, digits, - and _, up to 100 of them",
    }


@pytest.mark.parametrize("value", [True, 0, -1, 2**63, "7", 1.5, None])
async def test_an_installation_id_that_is_not_a_whole_id_is_refused(
    live: Live, value: object
) -> None:
    reply = await request(live.socket, "install", installation_id=value)
    assert reply == {
        "ok": False,
        "error": "installation_id must be a whole number from 1 to 9223372036854775807",
    }


async def test_the_github_operations_need_accounts(live: Live) -> None:
    for op, fields in (
        ("github", {}),
        ("create_app", {"code": "c0de"}),
        ("install", {"installation_id": 7}),
        ("sign_in", {"code": "c0de", "verifier": "v" * 43, "redirect_uri": "https://a.test/cb"}),
        ("person", {"id": 7}),
    ):
        reply = await request(live.socket, op, **fields)
        assert reply == {"ok": False, "error": "this orchestrator has no GitHub settings"}


async def test_the_web_may_create_and_install_the_app(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        fake.installations[77] = {
            "id": 77,
            "app_id": 4242,
            "account": {"id": 9001, "login": "Negroni-Venture-Studios"},
        }
        accounts = Accounts(client_for(fake), tmp_path / "keys")
        callers = {os.getuid(): WEB_OPERATIONS}
        async with serving(
            workspaces, FakeExecute(), serve_queue=False, callers=callers, accounts=accounts
        ) as live:
            assert (await live.client.github()).created is False
            made = await live.client.create_app("c0de")
            assert (made.created, made.installed, made.slug) == (True, False, "footfall-test")
            installed = await live.client.install(77)
            assert installed.installed is True
            assert installed.owner == "Negroni-Venture-Studios"
            with pytest.raises(OrchestratorRefused, match="installed already"):
                await live.client.install(77)
            assert (await live.client.github()) == installed


async def test_an_accounts_error_reaches_the_caller_as_its_message(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        accounts = Accounts(client_for(fake), tmp_path / "keys")
        async with serving(workspaces, FakeExecute(), serve_queue=False, accounts=accounts) as live:
            reply = await request(live.socket, "install", installation_id=5)
    assert reply == {"ok": False, "error": "There is no GitHub App yet."}


@pytest.mark.parametrize("verifier", ["v" * 42, "v" * 129, "v" * 42 + "/", "v" * 42 + " ", 7])
async def test_a_verifier_too_short_for_pkce_is_refused(live: Live, verifier: object) -> None:
    reply = await request(
        live.socket, "sign_in", code="c0de", verifier=verifier, redirect_uri="https://a.test/cb"
    )
    assert reply == {
        "ok": False,
        "error": "verifier must be 43 to 128 letters, digits, - . _ and ~",
    }


@pytest.mark.parametrize(
    "callback",
    [
        "http://a.test/cb",
        "https://a.test/c b",
        "https://a.test/\n",
        "ftp://a",
        "https://" + "a" * 2000,
        5,
    ],
)
async def test_a_callback_that_is_not_https_is_refused(live: Live, callback: object) -> None:
    reply = await request(
        live.socket, "sign_in", code="c0de", verifier="v" * 43, redirect_uri=callback
    )
    assert reply == {
        "ok": False,
        "error": "redirect_uri must be an https address of under 2,000 characters, without spaces",
    }


@pytest.mark.parametrize(("length", "accepted"), [(1999, True), (2000, False)])
async def test_a_callback_is_accepted_up_to_1999_characters(
    live: Live, length: int, accepted: bool
) -> None:
    callback = "https://" + "a" * (length - len("https://"))
    assert len(callback) == length
    reply = await request(
        live.socket, "sign_in", code="c0de", verifier="v" * 43, redirect_uri=callback
    )
    # Accepted means it got past the checks to an orchestrator that has no GitHub settings.
    expected = (
        "this orchestrator has no GitHub settings"
        if accepted
        else "redirect_uri must be an https address of under 2,000 characters, without spaces"
    )
    assert reply == {"ok": False, "error": expected}


async def test_a_person_id_that_is_not_a_whole_id_is_refused(live: Live) -> None:
    reply = await request(live.socket, "person", id=0)
    assert reply == {
        "ok": False,
        "error": "id must be a whole number from 1 to 9223372036854775807",
    }


async def test_sign_in_and_person_go_through_the_client(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=False)
        fake.installations[77] = {
            "id": 77,
            "app_id": 4242,
            "account": {"id": 583231, "login": "octocat"},
        }
        fake.users["sign1"] = (583231, "octocat")
        fake.repositories = ["octocat/hello"]
        fake.permissions[("octocat/hello", "octocat")] = "admin"
        accounts = Accounts(client_for(fake), tmp_path / "keys")
        callers = {os.getuid(): WEB_OPERATIONS}
        async with serving(
            workspaces, FakeExecute(), serve_queue=False, callers=callers, accounts=accounts
        ) as live:
            await live.client.create_app("c0de")
            await live.client.install(77)
            signed = await live.client.sign_in("sign1", "v" * 43, "https://a.test/cb")
            assert signed == SignIn(583231, "octocat", True, True, "")
            access = await live.client.person(583231)
            assert (access.id, access.login, access.allowed, access.admin) == (
                583231,
                "octocat",
                True,
                True,
            )
            assert access.repositories == ["octocat/hello"]
            assert datetime.fromisoformat(access.checked_at).tzinfo is not None
            with pytest.raises(OrchestratorRefused, match="There is no person 9"):
                await live.client.person(9)


async def test_the_web_may_add_only_its_own_events(live: Live) -> None:
    reply = await request(live.socket, "audit", action="signed_in")
    assert reply == {
        "ok": False,
        "error": "action must be one of setup_code_used, setup_code_wrong",
    }
    assert not await AuditEvent.objects.aexists()


async def test_an_event_from_the_web_carries_no_detail(live: Live) -> None:
    reply = await request(live.socket, "audit", action="setup_code_used", detail="free text")
    assert reply == {"ok": False, "error": "unexpected field: detail"}
    assert not await AuditEvent.objects.aexists()


async def test_an_event_from_the_web_is_recorded_through_the_client(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        accounts = Accounts(client_for(fake), tmp_path / "keys")
        callers = {os.getuid(): WEB_OPERATIONS}
        async with serving(
            workspaces, FakeExecute(), serve_queue=False, callers=callers, accounts=accounts
        ) as live:
            await live.client.audit("setup_code_wrong")
    event = await AuditEvent.objects.aget()
    assert (event.action, event.person_id, event.login, event.detail) == (
        "setup_code_wrong",
        None,
        "",
        "",
    )


# ---------------------------------------------------------------- the socket


async def test_the_socket_is_the_orchestrators_alone(workspaces: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="ff") as directory:
        folder = Path(directory) / "orchestrator"
        path = folder / "o.sock"
        orchestrator = server.Orchestrator(LIMITS, workspaces=workspaces, execute=FakeExecute())
        task = asyncio.create_task(server.serve(orchestrator, path))
        try:
            await wait_for_socket(path, task)
            assert stat.S_IMODE(folder.lstat().st_mode) == 0o700
            info = path.lstat()
            assert stat.S_ISSOCK(info.st_mode)
            assert stat.S_IMODE(info.st_mode) == 0o600
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        assert not path.exists()


async def test_a_socket_with_a_group_is_shared_with_that_group(workspaces: Path) -> None:
    others = [g for g in os.getgroups() if g != os.getegid()]
    if not others:
        pytest.skip("the test process is in no group but its own")
    orchestrator = server.Orchestrator(LIMITS, workspaces=workspaces, execute=FakeExecute())
    with tempfile.TemporaryDirectory(prefix="ff") as directory:
        path = Path(directory) / "orchestrator" / "o.sock"
        async with server.listening(orchestrator, path, group=others[0]):
            assert stat.S_IMODE(path.stat().st_mode) == 0o660
            assert path.stat().st_gid == others[0]
            assert stat.S_IMODE(path.parent.stat().st_mode) == 0o750
            assert path.parent.stat().st_gid == others[0]


async def test_a_socket_without_a_group_stays_the_orchestrators_alone(workspaces: Path) -> None:
    orchestrator = server.Orchestrator(LIMITS, workspaces=workspaces, execute=FakeExecute())
    with tempfile.TemporaryDirectory(prefix="ff") as directory:
        path = Path(directory) / "orchestrator" / "o.sock"
        async with server.listening(orchestrator, path):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_shared_group_is_10003_only_for_a_member(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "getgroups", lambda: [10001, 10003])
    assert shared_group() == 10003
    monkeypatch.setattr(os, "getgroups", lambda: [10001])
    assert shared_group() is None


@pytest.mark.usefixtures("no_umask")
def test_the_socket_folder_is_made_private_from_the_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[int] = []
    real = os.mkdir

    def mkdir(path: Any, mode: int = 0o777, **options: Any) -> None:
        if Path(path).name == "orchestrator":
            made.append(mode)
        real(path, mode, **options)

    monkeypatch.setattr(os, "mkdir", mkdir)
    with tempfile.TemporaryDirectory(prefix="ff") as directory:
        folder = Path(directory) / "orchestrator"
        sock = server._bind(folder / "o.sock")
        sock.close()
        assert stat.S_IMODE(folder.lstat().st_mode) == 0o700
    assert made == [0o700]  # never wider, even for a moment


async def test_serve_replaces_a_stale_socket_but_not_a_file(workspaces: Path) -> None:
    orchestrator = server.Orchestrator(LIMITS, workspaces=workspaces, execute=FakeExecute())
    with tempfile.TemporaryDirectory(prefix="ff") as directory:
        path = Path(directory) / "o.sock"
        path.write_text("someone's file")
        with pytest.raises(FileExistsError):
            await server.serve(orchestrator, path)
        assert path.read_text() == "someone's file"
        path.unlink()
        stale = socket.socket(socket.AF_UNIX)
        stale.bind(str(path))
        stale.close()
        task = asyncio.create_task(server.serve(orchestrator, path))
        try:
            await settle()
            client = OrchestratorClient(path)
            assert await client.runs() == []
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def test_the_client_says_the_orchestrator_is_not_running() -> None:
    with tempfile.TemporaryDirectory(prefix="ff") as directory:
        path = Path(directory) / "nobody.sock"
        with pytest.raises(OrchestratorUnreachable) as caught:
            await OrchestratorClient(path).runs()
        assert str(caught.value) == f"the orchestrator is not running: nothing answers at {path}"


@pytest.mark.parametrize(
    "data",
    [b"not json\n", b"[]\n", b'{"ok": "yes"}\n', b'{"ok": true, "result": {"place": 1}}\n'],
)
async def test_the_client_refuses_a_reply_it_does_not_understand(data: bytes) -> None:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readline()
        writer.write(data)
        await writer.drain()
        writer.close()

    with tempfile.TemporaryDirectory(prefix="ff") as directory:
        path = Path(directory) / "o.sock"
        listening = await asyncio.start_unix_server(answer, str(path))
        async with listening:
            with pytest.raises(OrchestratorError, match="reply"):
                await OrchestratorClient(path).start(**start_fields(run_id(25)))


# ---------------------------------------------------------------- the day's spend


async def test_the_day_starts_from_todays_charges() -> None:
    now = datetime(2026, 12, 2, 9, 30, tzinfo=UTC)
    run = await Run.objects.acreate(
        mode="full",
        app_name="a",
        source="/s",
        brief="default",
        model=FINISHES,
        cost_ceiling_usd=Decimal(1),
    )
    for usd, at in (
        ("1.25", datetime(2026, 12, 2, 0, 0, tzinfo=UTC)),  # today, at midnight
        ("2.5", datetime(2026, 12, 2, 9, 0, tzinfo=UTC)),
        ("40", datetime(2026, 12, 1, 23, 59, 59, tzinfo=UTC)),  # yesterday
    ):
        await Charge.objects.acreate(
            run=run,
            spender="p",
            model="m",
            usd=Decimal(usd),
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cache_write_tokens=0,
            at=at,
        )
    day = await day_spend(5.0, clock=lambda: now)
    assert day.ceiling_usd == 5.0
    assert day.spent_usd == 3.75
    assert not day.reached()
    day.add(1.25)
    assert day.reached()


# ---------------------------------------------------------------- each person's day


NOW = datetime(2026, 12, 2, 9, 30, tzinfo=UTC)


async def charged(usd: str, at: datetime, *, by: int | None) -> Run:
    run = await Run.objects.acreate(
        mode="full",
        app_name="a",
        source="/s",
        brief="default",
        model=FINISHES,
        cost_ceiling_usd=Decimal(1),
        started_by=by,
    )
    await Charge.objects.acreate(
        run=run,
        spender="p",
        model="m",
        usd=Decimal(usd),
        input_tokens=1,
        output_tokens=1,
        cache_read_tokens=0,
        cache_write_tokens=0,
        at=at,
    )
    return run


async def a_person(github_id: int, ceiling: str | None) -> Person:
    return await Person.objects.acreate(
        github_id=github_id,
        login=f"person-{github_id}",
        allowed=True,
        checked_at=NOW,
        day_ceiling_usd=None if ceiling is None else Decimal(ceiling),
    )


async def test_spent_by_counts_only_that_persons_runs_since_the_time_given() -> None:
    midnight = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
    first = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    await charged("1.25", midnight, by=7)  # at midnight: counted
    await charged("0.5", datetime(2026, 12, 2, 8, 0, tzinfo=UTC), by=7)
    await charged("40", datetime(2026, 12, 1, 23, 59, 59, tzinfo=UTC), by=7)  # yesterday
    await charged("3", datetime(2026, 11, 30, 12, 0, tzinfo=UTC), by=7)  # last month
    await charged("9", datetime(2026, 12, 2, 8, 0, tzinfo=UTC), by=8)  # someone else
    await charged("11", datetime(2026, 12, 2, 8, 0, tzinfo=UTC), by=None)  # the command line
    assert await sync_to_async(spent_by)(7, midnight) == Decimal("1.75")
    assert await sync_to_async(spent_by)(7, first) == Decimal("41.75")
    assert await sync_to_async(spent_by)(8, midnight) == Decimal(9)
    assert await sync_to_async(spent_by)(99, midnight) == Decimal(0)


async def test_spent_this_month_adds_the_months_swept_total_to_the_runs_still_kept() -> None:
    await charged("1.25", datetime(2026, 12, 1, 0, 0, tzinfo=UTC), by=7)  # the month's start
    await charged("0.5", NOW, by=7)
    await charged("3", datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC), by=7)  # last month
    await MonthSpend.objects.acreate(person=7, month=date(2026, 12, 1), usd=Decimal("30"))
    await MonthSpend.objects.acreate(person=7, month=date(2026, 11, 1), usd=Decimal("100"))
    await MonthSpend.objects.acreate(person=8, month=date(2026, 12, 1), usd=Decimal("50"))
    assert await sync_to_async(spent_this_month)(7, NOW) == Decimal("31.75")
    assert await sync_to_async(spent_this_month)(8, NOW) == Decimal(50)
    assert await sync_to_async(spent_this_month)(99, NOW) == Decimal(0)


async def test_a_person_stops_at_their_own_ceiling_from_what_they_spent_today() -> None:
    await a_person(7, "2.00")
    await charged("1.50", datetime(2026, 12, 2, 8, 0, tzinfo=UTC), by=7)
    await charged("40", datetime(2026, 12, 1, 23, 0, tzinfo=UTC), by=7)
    run = await charged("0", datetime(2026, 12, 2, 9, 0, tzinfo=UTC), by=7)
    spends = PersonSpends(clock=lambda: NOW)
    person = await spends.of(run.id)
    assert person is not None
    assert (person.ceiling_usd, person.spent_usd) == (2.0, 1.5)
    assert not person.reached()
    person.add(0.5)
    assert person.reached()
    assert person.reason.startswith("this person's daily ceiling of $2.00")


async def test_a_person_without_a_ceiling_of_their_own_has_25_dollars() -> None:
    await a_person(7, None)
    known = await charged("0", NOW, by=7)
    unknown = await charged("0", NOW, by=12)  # no row for them at all
    spends = PersonSpends(clock=lambda: NOW)
    for run in (known, unknown):
        person = await spends.of(run.id)
        assert person is not None
        assert person.ceiling_usd == 25.0


async def test_a_run_from_the_command_line_has_no_person_ceiling() -> None:
    run = await charged("30", NOW, by=None)
    assert await PersonSpends(clock=lambda: NOW).of(run.id) is None


async def test_each_of_a_persons_runs_shares_one_spend_and_reads_their_ceiling_again() -> None:
    person_row = await a_person(7, "2.00")
    first = await charged("1", NOW, by=7)
    second = await charged("0", NOW, by=7)
    spends = PersonSpends(clock=lambda: NOW)
    one = await spends.of(first.id)
    assert one is not None
    one.add(0.75)
    person_row.day_ceiling_usd = Decimal("3.50")
    await person_row.asave()
    two = await spends.of(second.id)
    assert two is one
    assert (two.ceiling_usd, two.spent_usd) == (3.5, 1.75)


# ---------------------------------------------------------------- the service


class StopRecorder:
    """A runner that records each run it is asked to stop, and whether the orchestrator's
    socket was there yet."""

    def __init__(self, address: Path) -> None:
        self.address = address
        self.stopped: list[tuple[str, bool]] = []

    async def stop(self, run: str) -> None:
        self.stopped.append((run, self.address.exists()))


@pytest.fixture
def short() -> Iterator[Path]:
    """A folder with a short path, since a Unix socket's path has a small limit."""
    with tempfile.TemporaryDirectory(prefix="ff") as directory:
        yield Path(directory)


def service_options(tmp_path: Path, address: Path, **changes: Any) -> dict[str, Any]:
    options: dict[str, Any] = {
        "socket_path": address,
        "database": tmp_path / "service.sqlite3",
        "environ": {},
        "runner": StopRecorder(address),
        "results": tmp_path / "results",
        "workspaces": tmp_path / "workspaces",
        "proxy_container": "proxy-7731",
        "keys": tmp_path / "keys",
    }
    options.update(changes)
    return options


@contextlib.asynccontextmanager
async def service(
    tmp_path: Path, address: Path, **changes: Any
) -> AsyncIterator[asyncio.Task[None]]:
    task = asyncio.create_task(run_service(**service_options(tmp_path, address, **changes)))
    try:
        await wait_for_socket(address, task)
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_the_service_opens_its_database_and_recovers_before_it_answers(
    tmp_path: Path, async_database: Path, short: Path
) -> None:
    left, queued = run_id(26), run_id(27)
    for run, state in ((left, "running"), (queued, "queued")):
        await Run.objects.acreate(
            id=run,
            state=state,
            mode="quick",
            app_name="a",
            source="/s",
            brief="default",
            model=FINISHES,
            cost_ceiling_usd=Decimal(1),
        )
    address = short / "o.sock"
    runner = StopRecorder(address)
    calls: list[dict[str, Any]] = []
    left_behind = tmp_path / "workspaces" / left
    left_behind.mkdir(parents=True)

    async def execute(run: str, **options: Any) -> None:
        calls.append({"run": run, **options})
        await Run.objects.filter(id=run).aupdate(state="finished", finished_at=datetime.now(UTC))

    async with service(tmp_path, address, database=async_database, runner=runner, execute=execute):

        async def ran() -> bool:
            return len(calls) == 1

        await eventually(ran)
    # The run left in progress was stopped before the socket answered anything.
    assert runner.stopped == [(left, False)]
    assert ((await row(left)).state, (await row(left)).reason) == ("failed", RESTARTED)
    assert not left_behind.exists()
    (call,) = calls
    assert call["run"] == queued
    assert call["runner"] is runner
    assert call["results"] == tmp_path / "results"
    assert call["workspaces"] == tmp_path / "workspaces"
    assert call["proxy_container"] == "proxy-7731"
    assert call["day"].ceiling_usd == 50.0
    # `execute` finds the spend of whoever started the run: here a person with a ceiling of
    # their own, and a person already at it.
    await a_person(41, "3.75")
    await Run.objects.filter(id=queued).aupdate(started_by=41)
    await charged("3.75", datetime.now(UTC), by=41)
    person = await call["people"](queued)
    assert person is not None
    assert (person.ceiling_usd, person.reached()) == (3.75, True)
    assert isinstance(call["cancelled"], asyncio.Event)


@pytest.mark.parametrize("environ", [{}, {"ANTHROPIC_API_KEY": "not-a-real-key-7731"}])
async def test_the_service_has_a_key_when_its_environment_has_one(
    tmp_path: Path, async_database: Path, short: Path, environ: dict[str, str]
) -> None:
    run = run_id(28)
    address = short / "o.sock"
    async with service(tmp_path, address, database=async_database, environ=environ):
        # After the service starts, which clears the folder of workspaces no run owns.
        workspace_for(tmp_path / "workspaces", run, tmp_path)
        start = OrchestratorClient(address).start(**start_fields(run, model=DEFAULT_MODEL))
        if environ:
            assert (await start).run_id == run
        else:
            with pytest.raises(OrchestratorRefused, match="no Anthropic API key"):
                await start


async def test_the_service_has_a_key_when_the_key_file_has_one(
    tmp_path: Path, async_database: Path, short: Path
) -> None:
    run = run_id(29)
    address = short / "o.sock"
    anthropic_key.save(tmp_path / "keys", "sk-ant-test-abcdefghijklmnopqrstuvwxyz")
    async with service(tmp_path, address, database=async_database):
        workspace_for(tmp_path / "workspaces", run, tmp_path)
        started = await OrchestratorClient(address).start(**start_fields(run, model=DEFAULT_MODEL))
        assert started.run_id == run


async def test_a_database_that_cannot_be_opened_stops_the_service(
    tmp_path: Path, short: Path
) -> None:
    path = short / "o.sock"
    options = service_options(tmp_path, path, database=tmp_path / "no-such" / "f.sqlite3")
    with pytest.raises(DatabaseOpenError) as caught:
        await run_service(**options)
    assert isinstance(caught.value.__cause__, OperationalError)
    assert not path.exists()


async def test_a_limit_that_cannot_be_used_stops_the_service(
    tmp_path: Path, async_database: Path, short: Path
) -> None:
    path = short / "o.sock"
    options = service_options(
        tmp_path, path, database=async_database, environ={"FOOTFALL_MAX_QUEUED_RUNS": "lots"}
    )
    with pytest.raises(LimitsError, match="FOOTFALL_MAX_QUEUED_RUNS"):
        await run_service(**options)
    assert not path.exists()


async def test_the_service_sweeps_at_start_and_every_hour_and_a_failed_sweep_waits(
    tmp_path: Path,
    async_database: Path,
    short: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    address = short / "o.sock"
    swept: list[Path] = []
    answering: list[bool] = []

    async def sweep(retention_days: int, results: Path, now: datetime) -> int:
        assert retention_days == 9
        swept.append(results)
        answering.append(address.exists())
        if len(swept) == 2:
            raise OperationalError("database is locked at /var/lib/secret-path-marker")
        return 0

    monkeypatch.setattr(server, "sweep", sweep)
    monkeypatch.setattr(server, "SWEEP_EVERY", 0.05)
    environ = {"FOOTFALL_RETENTION_DAYS": "9"}
    with caplog.at_level(logging.WARNING):
        async with service(tmp_path, address, database=async_database, environ=environ):

            async def thrice() -> bool:
                return len(swept) >= 3

            await eventually(thrice)
    assert swept[:3] == [tmp_path / "results"] * 3
    # Once before the socket answers, then every hour, the one that failed included.
    assert answering[:3] == [False, True, True]
    assert "the sweep failed (OperationalError)" in caplog.text
    assert "secret-path-marker" not in caplog.text


async def test_an_hourly_sweep_that_fails_for_any_reason_leaves_the_service_serving(
    tmp_path: Path,
    async_database: Path,
    short: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    address = short / "o.sock"
    calls: list[int] = []
    message = "denied at /var/lib/secret-" + "path-marker"  # not whole in any source line

    async def sweep(retention_days: int, results: Path, now: datetime) -> int:
        calls.append(1)
        if len(calls) == 2:
            raise PermissionError(13, message)
        return 0

    monkeypatch.setattr(server, "sweep", sweep)
    monkeypatch.setattr(server, "SWEEP_EVERY", 0.05)
    with caplog.at_level(logging.WARNING):
        async with service(tmp_path, address, database=async_database):

            async def thrice() -> bool:
                return len(calls) >= 3

            await eventually(thrice)
            assert await OrchestratorClient(address).runs() == []
    assert "the sweep failed (PermissionError)" in caplog.text
    assert "_sweep_guarded" in caplog.text and "_sweep_once" in caplog.text  # the frames
    assert "secret-path-marker" not in caplog.text


async def test_a_first_sweep_that_fails_does_not_stop_the_service_starting(
    tmp_path: Path,
    async_database: Path,
    short: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    address = short / "o.sock"
    message = "overflow at /var/lib/secret-" + "path-marker"

    async def sweep(retention_days: int, results: Path, now: datetime) -> int:
        raise OverflowError(message)

    monkeypatch.setattr(server, "sweep", sweep)
    with caplog.at_level(logging.WARNING):
        async with service(tmp_path, address, database=async_database):
            assert await OrchestratorClient(address).runs() == []
    assert "the sweep failed (OverflowError)" in caplog.text
    assert "secret-path-marker" not in caplog.text


class CountingAccounts:
    """Stands in for `Accounts`, for the service's runs of the access check."""

    def __init__(self) -> None:
        self.fresh: list[bool] = []
        self.closed = False
        self.order: list[str] = []
        self.revoking = asyncio.Event()
        self.gate = asyncio.Event()  # a revocation ends when the test opens this

    async def check_open_sessions(self, *, fresh: bool = False) -> bool:
        self.fresh.append(fresh)
        return True

    async def webhook_secret(self) -> str | None:
        return SECRET

    async def revoke(self, person_id: int) -> bool:
        self.revoking.set()
        await self.gate.wait()
        self.order.append("revoked")
        return True

    def close(self) -> None:
        self.closed = True
        self.order.append("closed")


class RecordingLoop:
    """Stands in for `CheckLoop`: keeps the check it was given and runs until cancelled."""

    def __init__(self, check: Any) -> None:
        self.check = check
        self.asked = 0
        self.running = asyncio.Event()

    def ask(self) -> None:
        self.asked += 1

    async def run(self) -> None:
        self.running.set()
        await asyncio.Event().wait()


async def test_the_service_runs_one_check_loop_on_the_accounts_check(
    tmp_path: Path, async_database: Path, short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    address = short / "o.sock"
    accounts = CountingAccounts()
    loops: list[RecordingLoop] = []

    def make(check: Any) -> RecordingLoop:
        loops.append(RecordingLoop(check))
        return loops[-1]

    monkeypatch.setattr(server, "Accounts", lambda *args, **kwargs: accounts)
    monkeypatch.setattr(server, "CheckLoop", make)
    async with service(tmp_path, address, database=async_database):
        assert len(loops) == 1
        async with asyncio.timeout(5):
            await loops[0].running.wait()
        await loops[0].check(True)
        assert accounts.fresh == [True]
        await loops[0].check(False)
        assert accounts.fresh == [True, False]


async def test_a_delivery_to_the_service_asks_the_loop_for_a_check(
    tmp_path: Path, async_database: Path, short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    address = short / "o.sock"
    loops: list[RecordingLoop] = []

    def make(check: Any) -> RecordingLoop:
        loops.append(RecordingLoop(check))
        return loops[-1]

    monkeypatch.setattr(server, "Accounts", lambda *args, **kwargs: CountingAccounts())
    monkeypatch.setattr(server, "CheckLoop", make)
    body = b'{"action": "removed"}'
    async with service(tmp_path, address, database=async_database):
        taken = await OrchestratorClient(address).deliver(
            "installation_repositories", "d-1", signature_for(SECRET, body), body
        )
        assert taken is True
        assert loops[0].asked == 1


async def test_a_revocation_under_way_ends_before_the_accounts_close(
    tmp_path: Path, async_database: Path, short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    address = short / "o.sock"
    accounts = CountingAccounts()
    monkeypatch.setattr(server, "Accounts", lambda *args, **kwargs: accounts)
    monkeypatch.setattr(server, "CheckLoop", RecordingLoop)
    body = b'{"action": "revoked", "sender": {"id": 583231}}'
    async with service(tmp_path, address, database=async_database) as task:
        assert await OrchestratorClient(address).deliver(
            "github_app_authorization", "d-1", signature_for(SECRET, body), body
        )
        async with asyncio.timeout(5):
            await accounts.revoking.wait()
        task.cancel()

        async def open_gate_when_stopped() -> None:
            # Counted in loop turns, not seconds: a service that closes its accounts without
            # waiting for the revocation records "closed" within these.
            for _ in range(100):
                if accounts.order:
                    break
                await asyncio.sleep(0)
            accounts.gate.set()

        await asyncio.gather(task, open_gate_when_stopped(), return_exceptions=True)
    assert accounts.order == ["revoked", "closed"]


async def test_the_access_checks_threads_stop_with_the_service(
    tmp_path: Path, async_database: Path, short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    address = short / "o.sock"
    accounts = CountingAccounts()
    monkeypatch.setattr(server, "Accounts", lambda *args, **kwargs: accounts)
    async with service(tmp_path, address, database=async_database):
        assert accounts.closed is False
    assert accounts.closed is True


async def test_the_service_stops_cleanly(tmp_path: Path, async_database: Path, short: Path) -> None:
    execute = FakeExecute()

    async def go(run: str, **options: Any) -> None:
        await execute(run, options["cancelled"])

    path = short / "o.sock"
    workspaces = tmp_path / "workspaces"
    workspaces.mkdir()
    async with service(tmp_path, path, database=async_database, execute=go) as task:
        run = run_id(28)
        queued = run_id(29)
        workspace_for(workspaces, run, tmp_path)
        workspace_for(workspaces, queued, tmp_path)
        await OrchestratorClient(path).start(**start_fields(run, personas=_twelve()))
        await OrchestratorClient(path).start(**start_fields(queued))

        async def running() -> bool:
            return (await row(run)).state == "running"

        await eventually(running)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        # The run under way was stopped with the service, the queued one keeps its place
        # for the next start, the socket is gone, and nothing answers.
        assert execute.stopped == [run]
        assert (await row(queued)).state == "queued"
        assert not os.path.lexists(path)
        with pytest.raises(OrchestratorUnreachable):
            await OrchestratorClient(path).runs()


async def test_the_service_answers_on_the_socket_path_it_is_given(
    tmp_path: Path, async_database: Path, short: Path
) -> None:
    path = short / "o.sock"
    async with service(tmp_path, path, database=async_database):
        assert stat.S_IMODE(path.lstat().st_mode) == 0o600
        assert await OrchestratorClient(path).runs() == []
    assert not os.path.lexists(path)


# ---------------------------------------------------------------- the command line's side


class Answers(OrchestratorClient):
    """A client whose `start` fails as the test says, and which records each cancel."""

    def __init__(
        self, start: BaseException, cancel: BaseException | None, *later: BaseException | None
    ) -> None:
        super().__init__(Path("/nowhere/o.sock"))
        self.failure = start
        # What each cancel in turn does; the last one's answer is every later cancel's.
        self.cancel_failures = [cancel, *later]
        self.cancelled: list[str] = []
        self.started: list[str] = []

    async def start(self, **fields: Any) -> Any:
        self.started.append(fields["run_id"])
        raise self.failure

    async def cancel(self, run_id: str) -> str:
        self.cancelled.append(run_id)
        failure = self.cancel_failures[min(len(self.cancelled), len(self.cancel_failures)) - 1]
        if failure is not None:
            raise failure
        return "cancelled"


async def submit(
    client: OrchestratorClient, tmp_path: Path, workspaces: Path, *, wait: bool = True
) -> None:
    await submit_folder(
        client,
        two_pages(tmp_path),
        persona_ids=["low-vision"],
        brief_name="default",
        focus=None,
        model_spec=FINISHES,
        cost_ceiling_usd=12.0,
        workspaces=workspaces,
        results=tmp_path / "results",
        all_files=True,
        wait=wait,
    )


@pytest.fixture(autouse=True)
def _no_wait_between_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orchestrator_client, "RETRY_SECONDS", 0.0)


@pytest.mark.parametrize(
    ("start", "cancel", "kept"),
    [
        # Interrupted while it waited for the reply: the orchestrator says it has no such run,
        # so the copy goes; or it cancels the run it has, whose end deletes the copy.
        (asyncio.CancelledError(), OrchestratorRefused("there is no run"), False),
        (asyncio.CancelledError(), None, True),
        (asyncio.CancelledError(), OrchestratorUnreachable("not running"), False),
        # The reply was lost: the orchestrator may have the run, so its copy stays for it.
        (OrchestratorError("the orchestrator closed the connection without a reply"), None, True),
        # Refused, or nobody there: the copy goes.
        (OrchestratorRefused("the queue already holds 20 runs"), None, False),
        (OrchestratorUnreachable("the orchestrator is not running"), None, False),
    ],
)
async def test_a_start_that_does_not_go_ahead_keeps_the_copy_only_if_the_run_may_exist(
    tmp_path: Path,
    workspaces: Path,
    start: BaseException,
    cancel: BaseException | None,
    kept: bool,
) -> None:
    client = Answers(start, cancel)
    with pytest.raises(type(start)):
        await submit(client, tmp_path, workspaces)
    (run,) = client.started
    assert (workspaces / run).is_dir() is kept
    asked = 0
    if isinstance(start, asyncio.CancelledError):
        # A first "no such run" is asked again before the copy goes.
        asked = 2 if isinstance(cancel, OrchestratorRefused) else 1
    assert client.cancelled == [run] * asked


async def test_an_interrupted_copy_is_finished_before_the_workspace_is_deleted(
    tmp_path: Path, workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inside = threading.Event()
    release = threading.Event()

    def slow_copy(folder: Path, workspace: Path, *rest: Any) -> None:
        # A copy part way: the thread cannot be stopped, and writes after the interrupt.
        (workspace / "early").write_text("written before the interrupt")
        inside.set()
        assert release.wait(10)
        (workspace / "late").write_text("written after the interrupt")

    monkeypatch.setattr(workspace_module, "_copy_folder", slow_copy)
    client = Answers(OrchestratorError("never sent"), None)
    task = asyncio.ensure_future(submit(client, tmp_path, workspaces))
    while not inside.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done()  # it waits for the copy to end
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.started == [] and client.cancelled == []  # the orchestrator was never asked
    assert list(workspaces.iterdir()) == []


def files_in(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())


async def test_a_copy_under_way_as_the_orchestrator_starts_keeps_every_file(
    live: Live, tmp_path: Path, workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A script that starts the stack and runs `footfall run` at once can still be copying when
    # the orchestrator starts. As it starts, the orchestrator deletes the workspace of every
    # run it does not have, and it has this one only once the copy ends.
    real_copy = workspace_module._copy_folder
    copying = threading.Event()
    release = threading.Event()

    def copy_then_wait(folder: Path, workspace: Path, *rest: Any) -> None:
        real_copy(folder, workspace, *rest)
        copying.set()
        assert release.wait(10)

    monkeypatch.setattr(workspace_module, "_copy_folder", copy_then_wait)
    task = asyncio.ensure_future(submit(live.client, tmp_path, workspaces, wait=False))
    while not copying.is_set():
        await asyncio.sleep(0.01)
    await recover(live.orchestrator.queue, RecordingRunner(), workspaces)
    release.set()
    await task
    (copy,) = workspaces.iterdir()
    assert files_in(copy) == files_in(tmp_path / "app")
    assert "footfall.toml" in files_in(copy)


async def test_a_hold_that_fails_leaves_no_workspace(
    tmp_path: Path, workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def made_then_refused(workspace: Path) -> int:
        workspace.mkdir()
        raise OSError("no locks on this disk")

    monkeypatch.setattr(orchestrator_client, "hold_workspace", made_then_refused)
    client = Answers(OrchestratorError("never sent"), None)
    with pytest.raises(OSError, match="no locks on this disk"):
        await submit(client, tmp_path, workspaces)
    assert client.started == []
    assert list(workspaces.iterdir()) == []


async def test_a_copy_that_fails_as_it_is_interrupted_leaves_nothing_and_no_warning(
    tmp_path: Path,
    workspaces: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    inside = threading.Event()
    release = threading.Event()

    def failing_copy(folder: Path, workspace: Path, *rest: Any) -> None:
        (workspace / "early").write_text("part of a copy")
        inside.set()
        assert release.wait(10)
        raise OSError("disk full at /var/lib/secret-" + "path-marker")

    unretrieved: list[dict[str, Any]] = []
    asyncio.get_running_loop().set_exception_handler(
        lambda loop, context: unretrieved.append(context)
    )
    monkeypatch.setattr(workspace_module, "_copy_folder", failing_copy)
    client = Answers(OrchestratorError("never sent"), None)
    task = asyncio.ensure_future(submit(client, tmp_path, workspaces))
    while not inside.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    release.set()
    with caplog.at_level(logging.WARNING), pytest.raises(asyncio.CancelledError):
        await task
    assert list(workspaces.iterdir()) == []
    assert "the copy failed as it was interrupted (OSError)" in caplog.text
    assert "secret-path-marker" not in caplog.text
    del task
    gc.collect()
    assert unretrieved == []  # no "Task exception was never retrieved"


async def test_a_second_interrupt_while_the_copy_ends_still_removes_the_workspace(
    tmp_path: Path, workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inside = threading.Event()
    release = threading.Event()

    def slow_copy(folder: Path, workspace: Path, *rest: Any) -> None:
        inside.set()
        assert release.wait(10)
        (workspace / "late").write_text("written after both interrupts")

    monkeypatch.setattr(workspace_module, "_copy_folder", slow_copy)
    client = Answers(OrchestratorError("never sent"), None)
    task = asyncio.ensure_future(submit(client, tmp_path, workspaces))
    while not inside.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.sleep(0.05)
    task.cancel()  # again, while the copy is being waited for
    await asyncio.sleep(0.05)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert list(workspaces.iterdir()) == []


async def test_a_run_the_orchestrator_finds_on_the_second_cancel_keeps_its_copy(
    tmp_path: Path, workspaces: Path
) -> None:
    # The server was still handling the start the first time it was asked.
    client = Answers(asyncio.CancelledError(), OrchestratorRefused("there is no run r_x"), None)
    with pytest.raises(asyncio.CancelledError):
        await submit(client, tmp_path, workspaces)
    (run,) = client.started
    assert client.cancelled == [run, run]
    assert (workspaces / run).is_dir()  # the run's cancel deletes it, not the command line


async def test_the_second_no_such_run_deletes_the_copy_after_a_wait(
    tmp_path: Path, workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []
    real = asyncio.sleep

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        await real(0)

    monkeypatch.setattr(orchestrator_client, "RETRY_SECONDS", 1.0)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    refused = OrchestratorRefused("there is no run")
    client = Answers(asyncio.CancelledError(), refused, refused)
    with pytest.raises(asyncio.CancelledError):
        await submit(client, tmp_path, workspaces)
    (run,) = client.started
    assert client.cancelled == [run, run]
    assert waits == [1.0]
    assert not (workspaces / run).exists()


async def test_results_go_to_a_folder_only_for_a_run_waited_for(
    tmp_path: Path, workspaces: Path
) -> None:
    with pytest.raises(ValueError, match="once the run is waited for"):
        await submit_folder(
            Answers(OrchestratorError("unused"), None),
            two_pages(tmp_path),
            persona_ids=[],
            brief_name="default",
            focus=None,
            model_spec=FINISHES,
            cost_ceiling_usd=12.0,
            workspaces=workspaces,
            results=tmp_path / "results",
            wait=False,
            out=tmp_path / "out",
        )
    assert list(workspaces.iterdir()) == []


async def test_waiting_for_a_run_that_is_interrupted_cancels_it(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(orchestrator_client, "POLL_SECONDS", 0.01)
    execute = FakeExecute()
    async with serving(workspaces, execute) as live:
        run = run_id(31)
        workspace_for(workspaces, run, tmp_path)
        await live.client.start(**start_fields(run))
        seen: list[str] = []
        waiting = asyncio.create_task(
            wait_for(live.client, run, said=lambda status: seen.append(status.state))
        )

        async def running() -> bool:
            return "running" in seen

        await eventually(running)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting

        async def cancelled() -> bool:
            return (await row(run)).state == "cancelled"

        await eventually(cancelled)
        assert execute.events[run].is_set()


async def test_the_orchestrator_has_no_setup_code_to_give(workspaces: Path) -> None:
    """The web container issues the code into the web database: the orchestrator neither
    makes one nor knows the operation."""
    async with serving(workspaces, FakeExecute(), serve_queue=False) as live:
        reply = await request(live.socket, "setup_code")
    assert reply == {"ok": False, "error": "unknown op: 'setup_code'"}
    assert not hasattr(live.client, "setup_code")


# ---------------------------------------------------------------- doctor

DOCTOR_CHECKS = [
    Check("The first", True, "all well"),
    Check("The second", False, "a limit was missing"),
]
RUN_UNDER_WAY = "a run is under way. Run footfall doctor when it ends."


async def fake_doctor() -> list[Check]:
    return DOCTOR_CHECKS


async def test_the_orchestrators_own_user_gets_the_checks_as_json(workspaces: Path) -> None:
    async with serving(workspaces, FakeExecute(), serve_queue=False, doctor=fake_doctor) as live:
        reply = await request(live.socket, "doctor")
        checks = await live.client.doctor()
    assert reply == {
        "ok": True,
        "result": [
            {"name": "The first", "passed": True, "detail": "all well"},
            {"name": "The second", "passed": False, "detail": "a limit was missing"},
        ],
    }
    assert checks == DOCTOR_CHECKS


WEBHOOK_CHECK_NAME = "The orchestrator has the GitHub App's webhook secret"


async def _doctor_with_app(
    workspaces: Path, tmp_path: Path, *, secret: str | bool | None = True, mode: int = 0o600
) -> list[dict[str, Any]]:
    """The doctor's reply from an orchestrator whose App was made with `secret` as its webhook
    secret: `True` for the fake's own, `None` for an App that has none, or text to write."""
    with github_fake() as fake:
        made = new_app("c0de", organisation=True)
        if secret is None:
            made = {**made, "webhook_secret": None}
        fake.apps["c0de"] = made
        accounts = Accounts(client_for(fake), tmp_path / "keys")
        async with serving(
            workspaces, FakeExecute(), serve_queue=False, doctor=fake_doctor, accounts=accounts
        ) as live:
            await live.client.create_app("c0de")
            if isinstance(secret, str):
                write_key(tmp_path / "keys", WEBHOOK_SECRET, secret)
            if (tmp_path / "keys" / WEBHOOK_SECRET).exists():
                (tmp_path / "keys" / WEBHOOK_SECRET).chmod(mode)
            reply = await request(live.socket, "doctor")
    assert reply["ok"] is True
    result: list[dict[str, Any]] = reply["result"]
    return result


def _as_json(checks: list[Check]) -> list[dict[str, Any]]:
    return [{"name": c.name, "passed": c.passed, "detail": c.detail} for c in checks]


async def test_the_doctor_says_the_orchestrator_has_the_webhook_secret(
    workspaces: Path, tmp_path: Path
) -> None:
    result = await _doctor_with_app(workspaces, tmp_path)
    assert result == [
        *_as_json(DOCTOR_CHECKS),
        {
            "name": "The orchestrator has the GitHub App's webhook secret",
            "passed": True,
            "detail": "GitHub's deliveries are checked against it",
        },
    ]


async def test_the_doctor_fails_without_a_webhook_secret(workspaces: Path, tmp_path: Path) -> None:
    result = await _doctor_with_app(workspaces, tmp_path, secret=None)
    assert result[:2] == _as_json(DOCTOR_CHECKS)
    assert result[2]["name"] == WEBHOOK_CHECK_NAME
    assert result[2]["passed"] is False
    assert result[2]["detail"] == (
        "there is none, so Footfall refuses GitHub's deliveries and sees a change on GitHub only "
        "at the hourly check. An App made before Footfall had a webhook has none. Delete that "
        "App on GitHub and set Footfall up again from empty volumes"
    )


async def test_the_doctor_names_a_webhook_secret_it_cannot_use(
    workspaces: Path, tmp_path: Path
) -> None:
    result = await _doctor_with_app(workspaces, tmp_path, mode=0o644)
    assert result[2]["name"] == WEBHOOK_CHECK_NAME
    assert result[2]["passed"] is False
    assert "mode 0600" in result[2]["detail"]
    assert "hook-c0de" not in result[2]["detail"]


@pytest.mark.parametrize("held", ["", " \n\t "])
async def test_the_doctor_fails_a_webhook_secret_that_is_empty(
    held: str, workspaces: Path, tmp_path: Path
) -> None:
    result = await _doctor_with_app(workspaces, tmp_path, secret=held)
    assert result[2]["passed"] is False
    assert "is empty" in result[2]["detail"]
    assert WEBHOOK_SECRET in result[2]["detail"]


async def test_the_doctor_keeps_its_other_checks_when_the_webhooks_cannot_be_read(
    workspaces: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    marker = "marker-5150 the database is locked"
    with github_fake() as fake:
        accounts = Accounts(client_for(fake), tmp_path / "keys")

        async def broken() -> tuple[bool, str] | None:
            raise OperationalError(marker)

        accounts.webhook_state = broken  # type: ignore[method-assign]
        async with serving(
            workspaces, FakeExecute(), serve_queue=False, doctor=fake_doctor, accounts=accounts
        ) as live:
            reply = await request(live.socket, "doctor")
    assert reply == {
        "ok": True,
        "result": [
            *_as_json(DOCTOR_CHECKS),
            {
                "name": WEBHOOK_CHECK_NAME,
                "passed": False,
                "detail": "the orchestrator could not read its database (OperationalError)",
            },
        ],
    }
    assert "OperationalError" in caplog.text
    assert "marker-5150" not in caplog.text


async def test_the_doctor_says_nothing_of_the_webhook_before_the_app_exists(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        accounts = Accounts(client_for(fake), tmp_path / "keys")
        async with serving(
            workspaces, FakeExecute(), serve_queue=False, doctor=fake_doctor, accounts=accounts
        ) as live:
            reply = await request(live.socket, "doctor")
    assert reply == {"ok": True, "result": _as_json(DOCTOR_CHECKS)}


async def test_the_web_user_may_not_ask_for_the_doctor(workspaces: Path) -> None:
    called: list[str] = []

    async def doctor() -> list[Check]:
        called.append("doctor")
        return []

    callers = {os.getuid(): WEB_OPERATIONS}
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, callers=callers, doctor=doctor
    ) as live:
        reply = await request(live.socket, "doctor")
    assert reply == {"ok": False, "error": f"user {os.getuid()} may not ask for doctor"}
    assert called == []
    assert "doctor" not in WEB_OPERATIONS
    assert default_callers()[10002] == WEB_OPERATIONS


async def test_the_doctor_takes_no_fields(workspaces: Path) -> None:
    async with serving(workspaces, FakeExecute(), serve_queue=False, doctor=fake_doctor) as live:
        reply = await request(live.socket, "doctor", run_id=run_id(0))
    assert reply == {"ok": False, "error": "unexpected field: run_id"}


async def test_the_doctor_is_refused_while_a_run_is_running_and_runs_after_it(
    workspaces: Path, tmp_path: Path
) -> None:
    called: list[str] = []

    async def doctor() -> list[Check]:
        called.append("doctor")
        return DOCTOR_CHECKS

    execute = FakeExecute()
    async with serving(workspaces, execute, doctor=doctor) as live:
        run = run_id(40)
        workspace_for(workspaces, run, tmp_path)
        await live.client.start(**start_fields(run))

        async def running() -> bool:
            return live.orchestrator.running() == [run]

        await eventually(running)
        refused = await request(live.socket, "doctor")
        assert refused == {"ok": False, "error": RUN_UNDER_WAY}
        assert called == []
        execute.release.set()

        async def over() -> bool:
            return live.orchestrator.running() == []

        await eventually(over)
        assert await live.client.doctor() == DOCTOR_CHECKS
    assert called == ["doctor"]


async def test_a_second_doctor_is_refused_while_one_is_under_way(workspaces: Path) -> None:
    gate = asyncio.Event()
    entered = asyncio.Event()

    async def slow() -> list[Check]:
        entered.set()
        await gate.wait()
        return DOCTOR_CHECKS

    async with serving(workspaces, FakeExecute(), serve_queue=False, doctor=slow) as live:
        first = asyncio.create_task(request(live.socket, "doctor"))
        await entered.wait()
        second = await request(live.socket, "doctor")
        assert second == {
            "ok": False,
            "error": "footfall doctor is already running. Wait for it to end.",
        }
        gate.set()
        assert (await first)["ok"] is True
        # The refusal does not keep a later doctor out.
        assert (await request(live.socket, "doctor"))["ok"] is True


async def test_a_doctor_that_fails_leaves_the_next_one_free_to_run(workspaces: Path) -> None:
    calls: list[int] = []

    async def broken() -> list[Check]:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("it broke")
        return DOCTOR_CHECKS

    async with serving(workspaces, FakeExecute(), serve_queue=False, doctor=broken) as live:
        first = await request(live.socket, "doctor")
        second = await request(live.socket, "doctor")
    assert first["ok"] is False
    assert second["ok"] is True


async def test_a_run_submitted_during_the_doctor_waits_and_starts_after_it(
    workspaces: Path, tmp_path: Path
) -> None:
    gate = asyncio.Event()
    entered = asyncio.Event()

    async def slow() -> list[Check]:
        entered.set()
        await gate.wait()
        return DOCTOR_CHECKS

    execute = FakeExecute()
    async with serving(workspaces, execute, doctor=slow) as live:
        doctoring = asyncio.create_task(request(live.socket, "doctor"))
        await entered.wait()
        run = run_id(41)
        workspace_for(workspaces, run, tmp_path)
        await live.client.start(**start_fields(run))
        await settle()
        assert execute.started == []
        assert live.orchestrator.queue.place(run) == 1
        gate.set()
        assert (await doctoring)["ok"] is True

        async def started() -> bool:
            return execute.started == [run]

        await eventually(started)


async def test_the_hold_ends_when_the_doctor_raises(workspaces: Path, tmp_path: Path) -> None:
    async def broken() -> list[Check]:
        raise RuntimeError("it broke")

    execute = FakeExecute()
    async with serving(workspaces, execute, doctor=broken) as live:
        assert (await request(live.socket, "doctor"))["ok"] is False
        run = run_id(42)
        workspace_for(workspaces, run, tmp_path)
        await live.client.start(**start_fields(run))

        async def started() -> bool:
            return execute.started == [run]

        await eventually(started)


async def test_the_sweep_prunes_the_audit_log(
    tmp_path: Path, async_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = timezone.now()
    await sync_to_async(record)(
        AuditEvent.Action.SIGNED_IN, at=now - timedelta(days=367), login="old"
    )
    await sync_to_async(record)(AuditEvent.Action.SIGNED_IN, at=now, login="new")

    async def sweep(retention_days: int, results: Path, now: datetime) -> int:
        return 0

    monkeypatch.setattr(server, "sweep", sweep)
    await server._sweep_once(load_limits({}), tmp_path / "results", lapse=no_lapse)
    logins = [login async for login in AuditEvent.objects.values_list("login", flat=True)]
    assert logins == ["new"]


async def test_a_failing_sweep_still_prunes_the_audit_log(
    tmp_path: Path,
    async_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await sync_to_async(record)(
        AuditEvent.Action.SIGNED_IN, at=timezone.now() - timedelta(days=367), login="old"
    )

    async def sweep(retention_days: int, results: Path, now: datetime) -> int:
        raise OperationalError("database is locked")

    monkeypatch.setattr(server, "sweep", sweep)
    with caplog.at_level(logging.WARNING):
        await server._sweep_once(load_limits({}), tmp_path / "results", lapse=no_lapse)
    assert await AuditEvent.objects.acount() == 0
    assert "the sweep failed (OperationalError)" in caplog.text


async def test_a_failing_prune_still_logs_what_the_sweep_deleted(
    tmp_path: Path,
    async_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def sweep(retention_days: int, results: Path, now: datetime) -> int:
        return 4

    def prune(now: datetime) -> int:
        raise OperationalError("database is locked at /var/lib/secret-path-marker")

    monkeypatch.setattr(server, "sweep", sweep)
    monkeypatch.setattr(server, "prune", prune)
    with caplog.at_level(logging.INFO):
        await server._sweep_once(load_limits({}), tmp_path / "results", lapse=no_lapse)
    assert "the sweep deleted 4 old runs" in caplog.text
    assert "the audit prune failed (OperationalError)" in caplog.text
    assert "secret-path-marker" not in caplog.text


async def test_the_sweep_drops_expired_tokens(
    tmp_path: Path,
    async_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = timezone.now()
    await Person.objects.acreate(github_id=2, login="octocat", allowed=True, checked_at=now)
    for name, expires_at in (
        ("expired", now - timedelta(minutes=1)),
        ("kept", now + timedelta(days=1)),
        ("forever", None),
    ):
        await AgentToken.objects.acreate(
            person_id=2,
            name=name,
            digest=name.ljust(64, "0").encode().hex()[:64],
            scope="read",
            made_at=now - timedelta(days=31),
            expires_at=expires_at,
        )

    async def sweep(retention_days: int, results: Path, now: datetime) -> int:
        return 0

    monkeypatch.setattr(server, "sweep", sweep)
    with caplog.at_level(logging.INFO):
        await server._sweep_once(load_limits({}), tmp_path / "results", lapse=no_lapse)
    names = [
        name async for name in AgentToken.objects.order_by("name").values_list("name", flat=True)
    ]
    assert names == ["forever", "kept"]
    assert "the token sweep deleted 1 expired agent tokens" in caplog.text
    assert not await AuditEvent.objects.aexists()


async def test_a_failing_token_sweep_still_sweeps_and_prunes(
    tmp_path: Path,
    async_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def sweep(retention_days: int, results: Path, now: datetime) -> int:
        return 4

    def drop_expired(now: datetime) -> int:
        raise OperationalError("database is locked at /var/lib/secret-path-marker")

    monkeypatch.setattr(server, "sweep", sweep)
    monkeypatch.setattr(server, "drop_expired", drop_expired)
    with caplog.at_level(logging.INFO):
        await server._sweep_once(load_limits({}), tmp_path / "results", lapse=no_lapse)
    assert "the sweep deleted 4 old runs" in caplog.text
    assert "the token sweep failed (OperationalError)" in caplog.text
    assert "secret-path-marker" not in caplog.text


# ---------------------------------------------------------------- Settings and the audit log

ADMIN_ONLY = {"ok": False, "error": "Only an admin can do that."}
A_KEY = "sk-ant-test-SECRETMIDDLEpart-wxyz"


async def an_admin_and_others() -> None:
    """Person 1 is an admin; 2, octocat, is allowed and no admin; 3 is an admin who is no
    longer allowed. Nobody has 4."""
    for github_id, login, allowed, admin in (
        (1, "root", True, True),
        (2, "octocat", True, False),
        (3, "gone", False, True),
    ):
        await Person.objects.acreate(
            github_id=github_id, login=login, allowed=allowed, admin=admin, checked_at=NOW
        )


@pytest.fixture
async def admin_live(workspaces: Path, tmp_path: Path) -> AsyncIterator[Live]:
    await an_admin_and_others()
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, keys=tmp_path / "keys", clock=lambda: NOW
    ) as value:
        yield value


async def audit_rows() -> list[tuple[str, int | None, str, str]]:
    return [
        (e.action, e.person_id, e.login, e.detail) async for e in AuditEvent.objects.order_by("id")
    ]


@pytest.mark.parametrize("by", [2, 3, 4], ids=["not an admin", "no longer allowed", "unknown"])
@pytest.mark.parametrize(
    ("op", "fields"),
    [
        ("settings", {}),
        ("change_settings", {"values": {"queued_runs": "7"}}),
        ("set_key", {"key": A_KEY}),
        ("set_person_ceiling", {"person": 2, "usd": "3"}),
        ("audit_log", {"before": None}),
    ],
)
async def test_a_person_who_is_not_an_admin_is_refused_every_operation(
    admin_live: Live, tmp_path: Path, op: str, fields: dict[str, Any], by: int
) -> None:
    assert await request(admin_live.socket, op, by=by, **fields) == ADMIN_ONLY
    assert not await InstanceSettings.objects.aexists()
    assert not await AuditEvent.objects.aexists()
    assert not (tmp_path / "keys").exists()
    assert (await Person.objects.aget(github_id=2)).day_ceiling_usd is None


async def test_an_admin_reads_where_each_value_comes_from(workspaces: Path, tmp_path: Path) -> None:
    await an_admin_and_others()
    await InstanceSettings.objects.acreate(id=1, queued_runs=7, run_ceiling_usd=Decimal("3.5"))
    await Instance.objects.acreate(
        app_id=1,
        slug="footfall-x",
        client_id="c",
        owner_id=1,
        owner_login="root",
        organisation=True,
        created_at=NOW,
        team="testers",
    )
    anthropic_key.save(tmp_path / "keys", A_KEY)
    limits = replace(LIMITS, from_environment=frozenset({"retention_days"}))
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, limits=limits, keys=tmp_path / "keys"
    ) as live:
        reply = await request(live.socket, "settings", by=1)
    assert reply["ok"] is True
    result = reply["result"]
    assert result["values"]["queued_runs"] == {"value": "7", "set": "7", "source": "settings"}
    assert result["values"]["run_ceiling_usd"] == {
        "value": "3.50",
        "set": "3.50",
        "source": "settings",
    }
    assert result["values"]["retention_days"] == {
        "value": "14",
        "set": "",
        "source": "environment",
    }
    assert result["values"]["day_ceiling_usd"] == {
        "value": "50.00",
        "set": "",
        "source": "default",
    }
    assert result["values"]["team"] == {"value": "testers", "set": "testers", "source": "settings"}
    assert result["values"]["model"] == {"value": DEFAULT_MODEL, "set": "", "source": "default"}
    every = list(load_personas(load_devices()))
    assert result["values"]["default_personas"] == {
        "value": ", ".join(every),
        "set": "",
        "source": "default",
    }
    assert result["personas"] == every
    assert set(result["values"]) == set(NAMES)
    assert result["organisation"] is True
    assert result["key"] == {"last4": "wxyz", "source": "settings"}


async def test_the_key_comes_from_the_environment_or_is_none(
    workspaces: Path, tmp_path: Path
) -> None:
    await an_admin_and_others()
    async with serving(workspaces, FakeExecute(), serve_queue=False, keys=tmp_path / "k") as live:
        reply = await request(live.socket, "settings", by=1)
        assert reply["result"]["key"] is None
        assert reply["result"]["organisation"] is False
    async with serving(
        workspaces,
        FakeExecute(),
        serve_queue=False,
        keys=tmp_path / "k",
        environ={"ANTHROPIC_API_KEY": "sk-ant-from-the-environment-1234"},
    ) as live:
        reply = await request(live.socket, "settings", by=1)
        assert reply["result"]["key"] == {"last4": "1234", "source": "environment"}


async def test_each_persons_spend_today_and_this_month(admin_live: Live) -> None:
    await Person.objects.filter(github_id=2).aupdate(day_ceiling_usd=Decimal("2"))
    await Person.objects.acreate(
        github_id=5, login="abe", allowed=True, checked_at=NOW
    )  # allowed, with nothing spent
    await charged("1.50", datetime(2026, 12, 2, 0, 0, tzinfo=UTC), by=2)  # at midnight: today
    await charged("40", datetime(2026, 12, 1, 23, 59, 59, tzinfo=UTC), by=2)  # this month only
    await charged("3", datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC), by=2)  # last month
    await charged("9", NOW, by=1)
    await charged("11", NOW, by=3)
    # What the sweep kept of runs it deleted: this month's counts, last month's does not.
    await MonthSpend.objects.acreate(person=2, month=date(2026, 12, 1), usd=Decimal("100"))
    await MonthSpend.objects.acreate(person=2, month=date(2026, 11, 1), usd=Decimal("7"))
    await MonthSpend.objects.acreate(person=5, month=date(2026, 12, 1), usd=Decimal("0.25"))
    reply = await request(admin_live.socket, "settings", by=1)
    assert reply["result"]["people"] == [
        {
            "id": 5,
            "login": "abe",
            "ceiling_usd": "25.00",
            "ceiling_set": "",
            "today_usd": "0.00",
            "month_usd": "0.25",
        },
        {
            "id": 2,
            "login": "octocat",
            "ceiling_usd": "2.00",
            "ceiling_set": "2.00",
            "today_usd": "1.50",
            "month_usd": "141.50",
        },
        {
            "id": 1,
            "login": "root",
            "ceiling_usd": "25.00",
            "ceiling_set": "",
            "today_usd": "9.00",
            "month_usd": "9.00",
        },
    ]  # allowed people only, by login: "gone" is not allowed


async def test_change_settings_refuses_an_unknown_name_and_a_refused_value_with_its_message(
    admin_live: Live,
) -> None:
    unknown = await request(admin_live.socket, "change_settings", by=1, values={"nope": "1"})
    assert unknown["ok"] is False
    assert unknown["error"].startswith("values must be")
    too_long = await request(
        admin_live.socket, "change_settings", by=1, values={"team": "a" * 2001}
    )
    assert too_long["ok"] is False
    assert too_long["error"].startswith("values must be")
    refused = await request(
        admin_live.socket, "change_settings", by=1, values={"queued_runs": "0", "max_actions": "9"}
    )
    assert refused == {
        "ok": False,
        "error": "Runs waiting in the queue must be a whole number from 1 to 999999999, not '0'.",
    }
    assert not await InstanceSettings.objects.aexists()
    assert not await AuditEvent.objects.aexists()


async def test_change_settings_saves_the_values_and_audits_each_in_the_admins_name(
    admin_live: Live,
) -> None:
    reply = await request(
        admin_live.socket,
        "change_settings",
        by=1,
        values={"queued_runs": "7", "max_actions": "44", "retention_days": ""},
    )
    assert reply == {"ok": True, "result": {"changed": ["queued_runs", "max_actions"]}}
    saved = await InstanceSettings.objects.aget(pk=1)
    assert (saved.queued_runs, saved.max_actions) == (7, 44)
    assert await audit_rows() == [
        ("setting_changed", 1, "root", "Runs waiting in the queue: 20 to 7"),
        ("setting_changed", 1, "root", "Actions for each persona: 30 to 44"),
    ]
    again = await request(admin_live.socket, "change_settings", by=1, values={"queued_runs": "7"})
    assert again == {"ok": True, "result": {"changed": []}}


async def test_raising_personas_running_at_once_starts_a_waiting_run_at_once(
    workspaces: Path, tmp_path: Path
) -> None:
    await an_admin_and_others()
    execute = FakeExecute()
    limits = Limits(1, 1, 20, 50.0, 14)
    async with serving(workspaces, execute, limits=limits) as live:
        first, second = run_id(1), run_id(2)
        for one in (first, second):
            workspace_for(workspaces, one, tmp_path)
            await live.client.start(**start_fields(one, mode="quick", personas=["skims"]))

        async def first_runs() -> bool:
            return execute.started == [first]

        await eventually(first_runs)
        await asyncio.sleep(0.05)
        assert execute.started == [first]  # the second waits: one persona at a time
        await live.client.change_settings(1, {"personas_at_once": "2"})

        async def both_run() -> bool:
            return execute.started == [first, second]

        await eventually(both_run)


async def test_lowering_personas_running_at_once_fails_a_waiting_run_that_could_never_start(
    workspaces: Path, tmp_path: Path
) -> None:
    await an_admin_and_others()
    execute = FakeExecute()
    limits = Limits(3, 3, 20, 50.0, 14)
    async with serving(workspaces, execute, limits=limits) as live:
        first, second = run_id(3), run_id(4)
        for one in (first, second):
            workspace_for(workspaces, one, tmp_path)
        await live.client.start(**start_fields(first, mode="quick"))
        await live.client.start(
            **start_fields(second, personas=["low-vision", "skims", "edge-cases"])
        )
        await live.client.change_settings(1, {"personas_per_run": "1", "personas_at_once": "1"})

        async def second_failed() -> bool:
            return (await row(second)).state == "failed"

        await eventually(second_failed)
        assert "Personas running at once is now 1" in (await row(second)).reason


async def test_lowering_the_days_ceiling_below_the_spend_applies_to_runs_under_way(
    workspaces: Path, tmp_path: Path
) -> None:
    await an_admin_and_others()
    execute = FakeExecute()
    day = DaySpend(50.0, 4.0)
    async with serving(workspaces, execute, day=day) as live:
        run = run_id(5)
        workspace_for(workspaces, run, tmp_path)
        await live.client.start(**start_fields(run, mode="quick"))

        async def running() -> bool:
            return execute.started == [run]

        await eventually(running)
        assert not day.reached()
        await live.client.change_settings(1, {"day_ceiling_usd": "3"})
        assert day.ceiling_usd == 3.0
        assert day.reached()  # the testers stop at their next turn


async def test_set_key_records_only_the_last_four_characters(
    admin_live: Live, tmp_path: Path
) -> None:
    reply = await request(admin_live.socket, "set_key", by=1, key=f"  {A_KEY}\n")
    assert reply == {"ok": True, "result": {"last4": "wxyz"}}
    assert await audit_rows() == [("key_changed", 1, "root", "ends in wxyz")]
    assert anthropic_key.read(tmp_path / "keys", {}) == (A_KEY, "settings")


async def test_set_key_refuses_a_key_of_the_wrong_shape_and_writes_nothing(
    admin_live: Live, tmp_path: Path
) -> None:
    reply = await request(admin_live.socket, "set_key", by=1, key="not a key at all, with spaces")
    assert reply == {
        "ok": False,
        "error": "An Anthropic key is 20 to 256 letters, digits, hyphens, and underscores.",
    }
    too_long = await request(admin_live.socket, "set_key", by=1, key="k" * 301)
    assert too_long["ok"] is False
    assert not await AuditEvent.objects.aexists()
    assert anthropic_key.read(tmp_path / "keys", {}) is None


async def test_set_key_says_when_the_key_folder_cannot_be_used(
    workspaces: Path, tmp_path: Path
) -> None:
    await an_admin_and_others()
    (tmp_path / "keys").write_text("a file, not a folder")
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, keys=tmp_path / "keys"
    ) as live:
        reply = await request(live.socket, "set_key", by=1, key=A_KEY)
    assert reply["ok"] is False
    assert reply["error"].startswith("The key could not be saved: ")
    assert "SECRETMIDDLE" not in reply["error"]
    assert not await AuditEvent.objects.aexists()


async def test_a_key_saved_whose_audit_entry_fails_is_logged_and_still_a_failure(
    admin_live: Live,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(*args: object, **fields: object) -> None:
        raise OperationalError(f"database is locked: {A_KEY}")

    monkeypatch.setattr(audit_module, "record", broken)
    with caplog.at_level(logging.DEBUG):
        reply = await request(admin_live.socket, "set_key", by=1, key=A_KEY)
    assert reply == {"ok": False, "error": "the run database failed (OperationalError)"}
    assert (
        "the Anthropic key ending in wxyz was saved but its audit entry could not be written"
        in caplog.text
    )
    assert "(OperationalError)" in caplog.text
    assert "SECRETMIDDLE" not in caplog.text
    assert "SECRETMIDDLE" not in json.dumps(reply)
    assert not await AuditEvent.objects.aexists()


async def test_set_key_needs_a_key_folder(workspaces: Path) -> None:
    await an_admin_and_others()
    async with serving(workspaces, FakeExecute(), serve_queue=False) as live:
        reply = await request(live.socket, "set_key", by=1, key=A_KEY)
    assert reply == {"ok": False, "error": "this orchestrator has no folder for a key"}


async def test_the_key_appears_in_no_log_reply_or_audit_entry(
    admin_live: Live, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        replies = [
            await request(admin_live.socket, "set_key", by=1, key="bad key SECRETMIDDLEpart!"),
            await request(admin_live.socket, "set_key", by=1, key=A_KEY),
            await request(admin_live.socket, "settings", by=1),
            await request(admin_live.socket, "audit_log", by=1, before=None),
            await request(admin_live.socket, "set_key", by=2, key=A_KEY),
        ]
    assert "SECRETMIDDLE" not in caplog.text
    assert "SECRETMIDDLE" not in json.dumps(replies)
    async for event in AuditEvent.objects.all():
        assert "SECRETMIDDLE" not in f"{event.action}{event.login}{event.detail}"
    assert replies[2]["result"]["key"] == {"last4": "wxyz", "source": "settings"}


async def test_the_audit_log_pages_back_fifty_at_a_time(admin_live: Live) -> None:
    await AuditEvent.objects.abulk_create(
        AuditEvent(
            at=NOW + timedelta(minutes=n),
            action="signed_in",
            person_id=2,
            login="octocat",
            detail=f"entry {n}",
        )
        for n in range(120)
    )
    newest = [e.id async for e in AuditEvent.objects.order_by("-id")]
    first = (await request(admin_live.socket, "audit_log", by=1, before=None))["result"]
    assert [e["id"] for e in first["entries"]] == newest[:50]
    assert first["more"] is True
    assert first["entries"][0] == {
        "id": newest[0],
        "at": "2026-12-02T11:29:00+00:00",
        "action": "signed_in",
        "login": "octocat",
        "detail": "entry 119",
    }
    second = (await request(admin_live.socket, "audit_log", by=1, before=newest[49]))["result"]
    assert [e["id"] for e in second["entries"]] == newest[50:100]
    assert second["more"] is True
    third = (await request(admin_live.socket, "audit_log", by=1, before=newest[99]))["result"]
    assert [e["id"] for e in third["entries"]] == newest[100:]
    assert third["more"] is False
    last = (await request(admin_live.socket, "audit_log", by=1, before=newest[-1]))["result"]
    assert last == {"entries": [], "more": False}


async def test_exactly_fifty_entries_are_one_page_with_no_more(admin_live: Live) -> None:
    await AuditEvent.objects.abulk_create(
        AuditEvent(at=NOW, action="signed_in", detail=str(n)) for n in range(50)
    )
    page = (await request(admin_live.socket, "audit_log", by=1, before=None))["result"]
    assert (len(page["entries"]), page["more"]) == (50, False)


@pytest.mark.parametrize(
    ("op", "fields", "rule"),
    [
        ("settings", {"by": 0}, "by must be a whole number from 1 to 9223372036854775807"),
        ("settings", {"by": True}, "by must be a whole number from 1 to 9223372036854775807"),
        ("audit_log", {"by": 1, "before": 0}, "before must be a whole number"),
        ("audit_log", {"by": 1, "before": "9"}, "before must be a whole number"),
        ("set_person_ceiling", {"by": 1, "person": "2", "usd": ""}, "person must be a whole"),
        ("set_person_ceiling", {"by": 1, "person": 2, "usd": 3}, "usd must be a string"),
        ("set_key", {"by": 1, "key": 7}, "key must be a string of at most 300 characters"),
        ("change_settings", {"by": 1, "values": []}, "values must be"),
        ("change_settings", {"by": 1, "values": {"team": 5}}, "values must be"),
    ],
)
async def test_the_admin_operations_check_the_shape_of_their_fields(
    admin_live: Live, op: str, fields: dict[str, Any], rule: str
) -> None:
    reply = await request(admin_live.socket, op, **fields)
    assert reply["ok"] is False
    assert reply["error"].startswith(rule)


async def test_set_person_ceiling_records_the_change(admin_live: Live) -> None:
    reply = await request(admin_live.socket, "set_person_ceiling", by=1, person=2, usd=" 10 ")
    assert reply == {"ok": True, "result": {}}
    assert (await Person.objects.aget(github_id=2)).day_ceiling_usd == Decimal("10.00")
    cleared = await request(admin_live.socket, "set_person_ceiling", by=1, person=2, usd="")
    assert cleared == {"ok": True, "result": {}}
    assert (await Person.objects.aget(github_id=2)).day_ceiling_usd is None
    assert await audit_rows() == [
        ("setting_changed", 1, "root", "ceiling for octocat: $25.00 to $10.00"),
        ("setting_changed", 1, "root", "ceiling for octocat: $10.00 to $25.00"),
    ]


async def test_set_person_ceiling_records_nothing_when_nothing_changes(admin_live: Live) -> None:
    await request(admin_live.socket, "set_person_ceiling", by=1, person=2, usd="")
    await request(admin_live.socket, "set_person_ceiling", by=1, person=2, usd="4.5")
    await request(admin_live.socket, "set_person_ceiling", by=1, person=2, usd="4.50")
    assert [row[3] for row in await audit_rows()] == ["ceiling for octocat: $25.00 to $4.50"]


@pytest.mark.parametrize("usd", ["abc", "0", "-1", "1e3", "0.001", "100000000", "1,5"])
async def test_set_person_ceiling_refuses_an_amount_settings_would_refuse(
    admin_live: Live, usd: str
) -> None:
    reply = await request(admin_live.socket, "set_person_ceiling", by=1, person=2, usd=usd)
    assert reply == {
        "ok": False,
        "error": f"A person's daily ceiling must be a number of dollars above 0, such as 25, "
        f"not {usd!r}.",
    }
    assert (await Person.objects.aget(github_id=2)).day_ceiling_usd is None
    assert not await AuditEvent.objects.aexists()


@pytest.mark.parametrize("person", [3, 4])
async def test_set_person_ceiling_refuses_someone_who_is_not_an_allowed_person(
    admin_live: Live, person: int
) -> None:
    reply = await request(admin_live.socket, "set_person_ceiling", by=1, person=person, usd="5")
    assert reply == {"ok": False, "error": "That person is not allowed on this instance."}
    assert not await AuditEvent.objects.aexists()


async def test_the_five_operations_go_through_the_client(workspaces: Path, tmp_path: Path) -> None:
    await an_admin_and_others()
    callers = {os.getuid(): WEB_OPERATIONS}
    async with serving(
        workspaces,
        FakeExecute(),
        serve_queue=False,
        callers=callers,
        keys=tmp_path / "keys",
        clock=lambda: NOW,
    ) as live:
        assert await live.client.change_settings(1, {"queued_runs": "7"}) == ["queued_runs"]
        assert await live.client.set_key(1, A_KEY) == "wxyz"
        await live.client.set_person_ceiling(1, 2, "10")
        view = await live.client.settings(1)
        page = await live.client.audit_log(1)
        with pytest.raises(OrchestratorRefused, match=r"Only an admin can do that\."):
            await live.client.audit_log(2)
    assert view == SettingsView(
        values=view.values,
        key=KeyView(last4="wxyz", source="settings"),
        people=[
            PersonSpend(2, "octocat", "10.00", "10.00", "0.00", "0.00"),
            PersonSpend(1, "root", "25.00", "", "0.00", "0.00"),
        ],
        personas=list(load_personas(load_devices())),
        organisation=False,
    )
    assert view.values["queued_runs"] == SettingValue("7", "7", "settings")
    # Newest first: the ceiling, the key, then the setting.
    assert [e.action for e in page.entries] == ["setting_changed", "key_changed", "setting_changed"]
    assert page.more is False
    key_entry = next(e for e in page.entries if e.action == "key_changed")
    assert key_entry == AuditEntry(
        id=key_entry.id,
        at="2026-12-02T09:30:00+00:00",
        action="key_changed",
        login="root",
        detail="ends in wxyz",
    )


# ---------------------------------------------------------------- Runs from GitHub

SHOP = "Negroni-Venture-Studios/shop"
SHOP_HEAD = "7c2e91d0a4b8365f1e0d9c7b2a4856f3e1d0c9b8"
SHOP_MANIFEST = b"""name = "Corner Shop"

[app]
runtime = "python3.13"
start = "python3 serve.py 8080"
port = 8080

[test]
personas = ["skims", "low-vision"]
"""
SHOP_BRIEF = b"Wander about the shop and buy something.\n"
WALKER = 7


async def on_github(
    fake: FakeGitHub, tmp_path: Path, clock: Callable[[], datetime] = lambda: NOW
) -> Accounts:
    """The App created and installed on the fake, `SHOP` with a manifest and a brief at
    `SHOP_HEAD` on its default branch `trunk`, and `octocat` (person 7) able to read it."""
    fake.apps["c0de"] = new_app("c0de", organisation=True)
    fake.installations[77] = {
        "id": 77,
        "app_id": 4242,
        "account": {"id": 9001, "login": "Negroni-Venture-Studios"},
    }
    accounts = Accounts(client_for(fake), tmp_path / "keys", clock=clock)
    await accounts.create_app("c0de")
    await accounts.install(77)
    fake.default_branches[SHOP] = "trunk"
    fake.refs[(SHOP, "refs/heads/trunk")] = SHOP_HEAD
    fake.files[(SHOP, SHOP_HEAD, "footfall.toml")] = SHOP_MANIFEST
    fake.files[(SHOP, SHOP_HEAD, "footfall/briefs/default.md")] = SHOP_BRIEF
    fake.permissions[(SHOP, "octocat")] = "write"
    await Person.objects.acreate(github_id=WALKER, login="octocat", allowed=True, checked_at=NOW)
    return accounts


def from_github(**changes: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "by": WALKER,
        "repository": SHOP,
        "ref": "",
        "mode": "full",
        "brief": "default",
        "focus": "the basket",
        "personas": [],
        "model": None,
        "request_key": None,
        "token": None,
        "client": None,
        "allowance": None,
        "within": None,
    }
    fields.update(changes)
    return fields


@contextlib.asynccontextmanager
async def github_live(
    workspaces: Path, tmp_path: Path, fake: FakeGitHub, **options: Any
) -> AsyncIterator[Live]:
    accounts = await on_github(fake, tmp_path)
    async with serving(
        workspaces,
        FakeExecute(),
        serve_queue=False,
        accounts=accounts,
        clock=lambda: NOW,
        **options,
    ) as live:
        yield live


async def refusal_of(live: Live, **changes: Any) -> str:
    reply = await request(live.socket, "start_from_github", **from_github(**changes))
    assert reply["ok"] is False
    assert not await Run.objects.aexists()
    assert not await AuditEvent.objects.filter(action="run_started").aexists()
    return str(reply["error"])


def issued(fake: FakeGitHub) -> list[str]:
    """The installation tokens the fake has handed out, which must appear nowhere."""
    tokens = fake.issued_tokens()
    assert tokens
    return tokens


async def test_a_person_starts_a_run_from_github(
    workspaces: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            fake.refs[(SHOP, "refs/heads/feature/x")] = SHOP_HEAD[::-1]
            fake.files[(SHOP, SHOP_HEAD[::-1], "footfall.toml")] = SHOP_MANIFEST
            fake.files[(SHOP, SHOP_HEAD[::-1], "footfall/briefs/default.md")] = SHOP_BRIEF
            reply = await request(
                live.socket, "start_from_github", **from_github(ref="feature/x", focus=None)
            )
            assert reply["ok"] is True
            placed = reply["result"]
            assert placed["place"] == 1
            run = await Run.objects.aget(id=placed["run_id"])
            assert (run.repository, run.ref, run.commit) == (SHOP, "feature/x", SHOP_HEAD[::-1])
            assert (run.started_by, run.app_name, run.source, run.brief) == (
                WALKER,
                "Corner Shop",
                "",
                "default",
            )
            assert (run.mode, run.persona_ids, run.state) == (
                "full",
                ["skims", "low-vision"],
                "queued",
            )
            assert run.focus is None
            assert sorted([p.persona async for p in RunPersona.objects.filter(run=run)]) == [
                "low-vision",
                "skims",
            ]
            assert not any(workspaces.iterdir())
            started = [e async for e in AuditEvent.objects.filter(action="run_started")]
            assert [(e.at, e.person_id, e.login, e.detail) for e in started] == [
                (
                    NOW,
                    WALKER,
                    "octocat",
                    f"{SHOP} at {SHOP_HEAD[::-1][:7]} (feature/x), run {run.id}",
                )
            ]
            # Nothing of any token is kept where the rows or the log reach.
            kept = repr([r.__dict__ async for r in Run.objects.all()])
            kept += repr([e.detail async for e in AuditEvent.objects.all()])
            for token in issued(fake):
                assert token not in kept
                assert token not in caplog.text


async def test_a_run_of_the_default_branch_has_no_ref_and_a_quick_run_no_persona_rows(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await live.client.start_from_github(
                by=WALKER, repository=SHOP, ref="", mode="quick", brief="default", focus=None
            )
            run = await Run.objects.aget(id=started.run_id)
            assert (run.ref, run.commit, run.mode) == ("trunk", SHOP_HEAD, "quick")
            assert not await RunPersona.objects.aexists()
            entry = await AuditEvent.objects.aget(action="run_started")
            assert entry.detail == f"{SHOP} at {SHOP_HEAD[:7]} (trunk), run {started.run_id}"


async def test_a_run_of_a_commit_has_an_empty_ref_and_no_ref_in_its_audit_detail(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            fake.refs[(SHOP, SHOP_HEAD[:9])] = SHOP_HEAD
            fake.branch_list[SHOP] = [("trunk", SHOP_HEAD)]
            started = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP,
                ref=SHOP_HEAD[:9],
                mode="full",
                brief="default",
                focus=None,
            )
            run = await Run.objects.aget(id=started.run_id)
            assert (run.ref, run.commit) == ("", SHOP_HEAD)
            entry = await AuditEvent.objects.aget(action="run_started")
            assert entry.detail == f"{SHOP} at {SHOP_HEAD[:7]}, run {started.run_id}"


async def test_the_longest_start_s_audit_detail_still_names_the_run(
    workspaces: Path, tmp_path: Path
) -> None:
    longest = "feature/" + "x" * 247
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            fake.refs[(SHOP, f"refs/heads/{longest}")] = SHOP_HEAD
            started = await live.client.start_from_github(
                by=WALKER, repository=SHOP, ref=longest, mode="quick", brief="default", focus=None
            )
            assert (await Run.objects.aget(id=started.run_id)).ref == longest
            entry = await AuditEvent.objects.aget(action="run_started")
            assert len(entry.detail) == audit_module.DETAIL_MOST
            assert entry.detail.startswith(f"{SHOP} at {SHOP_HEAD[:7]} (feature/xxx")
            assert entry.detail.endswith(f"x..., run {started.run_id}")


async def test_a_run_started_with_a_token_keeps_its_name(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP,
                ref="",
                mode="quick",
                brief="default",
                focus=None,
                token="ci-checks",
            )
            run = await Run.objects.aget(id=started.run_id)
            assert run.token_name == "ci-checks"
            entry = await AuditEvent.objects.aget(action="run_started")
            assert entry.detail == (
                f"{SHOP} at {SHOP_HEAD[:7]} (trunk), run {started.run_id}, with the token ci-checks"
            )


async def test_a_long_source_is_cut_before_the_token_is(workspaces: Path, tmp_path: Path) -> None:
    longest = "feature/" + "x" * 247
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            fake.refs[(SHOP, f"refs/heads/{longest}")] = SHOP_HEAD
            started = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP,
                ref=longest,
                mode="quick",
                brief="default",
                focus=None,
                token="ci-checks",
            )
            entry = await AuditEvent.objects.aget(action="run_started")
            assert len(entry.detail) == audit_module.DETAIL_MOST
            assert entry.detail.endswith(f"x..., run {started.run_id}, with the token ci-checks")


# ---------------------------------------------------------------- runs that wait for approval

ALL_PERSONAS = list(load_personas(load_devices()))


async def start_with(live: Live, personas: int, allowance: str | None, **more: Any) -> Any:
    """A start by `octocat` with the token ci-checks, of the first `personas` personas."""
    return await live.client.start_from_github(
        by=WALKER,
        repository=SHOP,
        ref="",
        mode=more.pop("mode", "full"),
        brief="default",
        focus=None,
        personas=ALL_PERSONAS[:personas],
        token=more.pop("token", "ci-checks"),
        allowance=allowance,
        **more,
    )


async def test_a_start_over_its_allowance_waits_for_approval(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            assert started == Started(
                started.run_id,
                0,
                "awaiting_approval",
                Awaiting("5.00", "4.00", (NOW + timedelta(days=1)).isoformat()),
            )
            run = await Run.objects.aget(id=started.run_id)
            assert (run.state, run.allowance_usd) == ("awaiting_approval", Decimal("4.00"))
            assert run.created_at == NOW
            assert live.orchestrator.queue.place(started.run_id) is None
            assert live.orchestrator.queue.take_awaiting(started.run_id) == 5
            entry = await AuditEvent.objects.aget(action="run_started")
            assert entry.detail.endswith(
                f", run {started.run_id}, with the token ci-checks, awaiting approval"
            )


async def test_a_start_at_its_allowance_is_queued(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 4, "4.00")
            assert (started.state, started.place, started.awaiting) == ("queued", 1, None)
            run = await Run.objects.aget(id=started.run_id)
            assert (run.state, run.allowance_usd) == ("queued", Decimal("4.00"))
            entry = await AuditEvent.objects.aget(action="run_started")
            assert entry.detail.endswith(", with the token ci-checks")


async def test_a_quick_start_never_waits(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 12, "0", mode="quick")
            assert (started.state, started.place) == ("queued", 1)


async def test_a_start_with_no_token_never_waits(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 12, None, token=None)
            assert (started.state, started.place) == ("queued", 1)
            assert (await Run.objects.aget(id=started.run_id)).allowance_usd is None


async def test_a_token_start_with_no_allowance_is_judged_against_nothing(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 1, None)
            assert started.state == "awaiting_approval"
            assert started.awaiting is not None
            assert started.awaiting.allowance_usd == "0.00"


async def test_an_allowance_above_the_cap_is_judged_at_the_cap(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            await InstanceSettings.objects.acreate(id=1, allowance_cap_usd=Decimal("4.00"))
            started = await start_with(live, 5, "9.00")
            assert started.awaiting is not None
            assert started.awaiting.allowance_usd == "4.00"
            assert (await Run.objects.aget(id=started.run_id)).allowance_usd == Decimal("4.00")


@pytest.mark.parametrize("bad", ["-1", "1.234", "1000.01", "1e3", 5])
async def test_a_start_refuses_an_allowance_that_is_not_dollars(
    workspaces: Path, tmp_path: Path, bad: object
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            reply = await request(
                live.socket, "start_from_github", **from_github(token="ci-checks", allowance=bad)
            )
            assert reply == {
                "ok": False,
                "error": "allowance must be dollars from 0 to 1000 with at most two decimal "
                "places, or null",
            }
            assert not await Run.objects.aexists()


async def test_a_held_request_key_answers_a_run_awaiting_approval_as_its_start_did(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            first = await start_with(live, 5, "4.00", request_key="k-wait")
            second = await start_with(live, 5, "4.00", request_key="k-wait")
            assert second == first
            assert second.state == "awaiting_approval"
            assert await Run.objects.acount() == 1


async def test_a_start_that_would_wait_is_refused_when_the_queue_is_full(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(
            workspaces, tmp_path, fake, limits=Limits(12, 12, 1, 50.0, 14)
        ) as live:
            await start_with(live, 5, "4.00")
            with pytest.raises(OrchestratorRefused, match="the queue already holds 1 runs"):
                await start_with(live, 6, "4.00")
            assert await Run.objects.acount() == 1


def test_the_audit_actions_include_approval_decline_and_lapse() -> None:
    assert {"run_approved", "run_declined", "run_lapsed"} <= set(AuditEvent.Action.values)


async def no_lapse(now: datetime) -> int:
    return 0


class Ticking:
    """A clock the test moves."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@contextlib.asynccontextmanager
async def waiting_live(
    workspaces: Path, tmp_path: Path, fake: FakeGitHub, clock: Ticking | None = None, **options: Any
) -> AsyncIterator[Live]:
    """The GitHub live, with octocat (7) who starts runs, boss (8) an admin, and reader (9),
    each but boss able to read `SHOP`."""
    clock = clock or Ticking()
    accounts = await on_github(fake, tmp_path, clock)
    await Person.objects.acreate(
        github_id=8, login="boss", allowed=True, admin=True, checked_at=NOW
    )
    await Person.objects.acreate(github_id=9, login="reader", allowed=True, checked_at=NOW)
    for reader in (WALKER, 9):
        await Readable.objects.acreate(person_id=reader, repository=SHOP)
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, accounts=accounts, clock=clock, **options
    ) as live:
        yield live


async def answer(live: Live, op: str, run_id: str, by: int = WALKER, **more: Any) -> dict[str, Any]:
    fields = {"by": by, "run_id": run_id, "within": None, "through": None, **more}
    return await request(live.socket, op, **fields)


async def entries(action: str) -> list[AuditEvent]:
    return [one async for one in AuditEvent.objects.filter(action=action).order_by("id")]


async def test_the_person_who_started_a_run_approves_it(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            reply = await answer(live, "approve", started.run_id)
            assert reply == {
                "ok": True,
                "result": {"run_id": started.run_id, "state": "queued", "place": 1},
            }
            assert (await Run.objects.aget(id=started.run_id)).state == "queued"
            assert live.orchestrator.queue.place(started.run_id) == 1
            [entry] = await entries("run_approved")
            assert (entry.person_id, entry.login) == (WALKER, "octocat")
            assert entry.detail.endswith(
                f", run {started.run_id}, with the token ci-checks, on its page"
            )
            assert not await entries("run_declined")


async def test_an_approved_run_joins_the_back_of_the_queue(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            waiting = await start_with(live, 5, "4.00")
            first = await start_with(live, 1, "4.00")
            second = await start_with(live, 1, "4.00")
            assert (first.place, second.place) == (1, 2)
            reply = await answer(live, "approve", waiting.run_id)
            assert reply["result"]["place"] == 3


async def test_dropping_a_run_cancels_it_as_declined(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            reply = await answer(live, "drop", started.run_id)
            assert reply == {
                "ok": True,
                "result": {"run_id": started.run_id, "state": "cancelled"},
            }
            run = await Run.objects.aget(id=started.run_id)
            assert (run.state, run.reason) == ("cancelled", DECLINED)
            assert run.finished_at is not None
            [entry] = await entries("run_declined")
            assert (entry.person_id, entry.login) == (WALKER, "octocat")
            assert entry.detail.endswith(
                f", run {started.run_id}, with the token ci-checks, on its page"
            )
            assert not await entries("run_approved")
            assert live.orchestrator.queue.take_awaiting(started.run_id) is None
            # The count it held is free: with the limit at 20 nothing shows it, so check the queue.
            assert live.orchestrator.queue.cancel(started.run_id) is False


async def test_an_answer_through_a_client_names_it(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            one = await start_with(live, 5, "4.00", token=None, client="Claude")
            two = await start_with(live, 6, "4.00", token=None, client="Claude")
            await answer(live, "approve", one.run_id, through="desk")
            await answer(live, "drop", two.run_id, through="desk")
            [approved] = await entries("run_approved")
            [declined] = await entries("run_declined")
            assert approved.detail.endswith(", with the client Claude, through desk")
            assert declined.detail.endswith(", with the client Claude, through desk")


async def test_a_client_start_over_its_allowance_waits(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "3.25", token=None, client="Claude")
            assert started.state == "awaiting_approval"
            assert started.awaiting is not None
            assert started.awaiting.allowance_usd == "3.25"
            run = await Run.objects.aget(id=started.run_id)
            assert (run.client_name, run.token_name) == ("Claude", "")
            entry = await AuditEvent.objects.aget(action="run_started")
            assert entry.detail.endswith(
                f", run {started.run_id}, with the client Claude, awaiting approval"
            )


async def test_a_client_start_with_no_allowance_is_judged_against_nothing(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 1, None, token=None, client="Claude")
            assert started.state == "awaiting_approval"
            assert started.awaiting is not None
            assert started.awaiting.allowance_usd == "0.00"


async def test_a_start_names_a_token_or_a_client_not_both(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            assert await refusal_of(live, token="ci-checks", client="Claude") == (
                "A run is started with a token or through a client, not both."
            )
            for bad in ("", "x" * 65, "two\nlines"):
                reply = await request(live.socket, "start_from_github", **from_github(client=bad))
                assert reply == {
                    "ok": False,
                    "error": "client must be 1 to 64 characters naming the client that "
                    "started the run, or null",
                }


async def test_a_client_cannot_answer_for_a_run_a_token_started(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            for op in ("approve", "drop"):
                reply = await answer(live, op, started.run_id, through="Claude")
                assert reply == {"ok": False, "error": ON_ITS_PAGE}
            assert (await Run.objects.aget(id=started.run_id)).state == "awaiting_approval"
            assert not await entries("run_approved")
            assert not await entries("run_declined")
            reply = await answer(live, "approve", started.run_id, through=None)
            assert reply["ok"] is True


async def test_a_client_answers_for_a_run_a_client_started(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00", token=None, client="Claude")
            reply = await answer(live, "approve", started.run_id, through="Claude")
            assert reply["ok"] is True
            assert (await Run.objects.aget(id=started.run_id)).state == "queued"


async def test_only_the_person_who_started_a_run_may_answer_it(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            for op in ("approve", "drop"):
                for by in (8, 9):
                    reply = await answer(live, op, started.run_id, by=by)
                    assert reply == {"ok": False, "error": NOT_YOURS_TO_APPROVE}
            assert (await Run.objects.aget(id=started.run_id)).state == "awaiting_approval"
            assert live.orchestrator.queue.take_awaiting(started.run_id) == 5
            for action in ("run_approved", "run_declined"):
                assert not await entries(action)


async def test_an_answer_outside_within_is_refused_as_unknown(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            for op in ("approve", "drop"):
                reply = await answer(live, op, started.run_id, within=["octo/other"])
                assert reply == {"ok": False, "error": NO_SUCH_RUN.format(run_id=started.run_id)}
            assert (await Run.objects.aget(id=started.run_id)).state == "awaiting_approval"


async def test_a_run_not_awaiting_approval_cannot_be_answered(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 2, "4.00")
            assert started.state == "queued"
            for op in ("approve", "drop"):
                reply = await answer(live, op, started.run_id)
                assert reply == {"ok": False, "error": NOT_AWAITING}
            assert not await AuditEvent.objects.filter(
                action__in=["run_approved", "run_declined"]
            ).aexists()


async def test_an_approval_after_the_persons_ceiling_fails_the_run(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            await Person.objects.filter(github_id=WALKER).aupdate(day_ceiling_usd=Decimal("3.25"))
            # The start made the person's spend; a charge since is added to it as it is made.
            (await live.orchestrator._people.of_person(WALKER)).add(3.25)
            reply = await answer(live, "approve", started.run_id)
            assert reply["result"]["state"] == "failed"
            run = await Run.objects.aget(id=started.run_id)
            assert (run.state, run.reason) == (
                "failed",
                "this person's daily ceiling of $3.25 had been reached before the run started",
            )
            assert run.finished_at is not None
            assert len(await entries("run_approved")) == 1
            assert live.orchestrator.queue.place(started.run_id) is None
            assert live.orchestrator.queue.take_awaiting(started.run_id) is None


async def test_an_approval_after_the_days_ceiling_fails_the_run(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            live.orchestrator._day = DaySpend(50.0, 61.5, clock=lambda: NOW)
            reply = await answer(live, "approve", started.run_id)
            assert reply["result"]["state"] == "failed"
            run = await Run.objects.aget(id=started.run_id)
            assert (run.state, run.reason) == (
                "failed",
                "the day's spend ceiling of $50.00 had been reached before the run started",
            )
            assert len(await entries("run_approved")) == 1
            assert live.orchestrator.queue.place(started.run_id) is None


async def test_approve_and_drop_at_once_give_one_answer(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            replies = await asyncio.gather(
                answer(live, "approve", started.run_id),
                answer(live, "drop", started.run_id),
            )
            assert sorted(one["ok"] for one in replies) == [False, True]
            [failed] = [one for one in replies if not one["ok"]]
            assert failed["error"] == NOT_AWAITING
            approved, declined = await entries("run_approved"), await entries("run_declined")
            assert len(approved) + len(declined) == 1
            run = await Run.objects.aget(id=started.run_id)
            assert run.state == ("queued" if approved else "cancelled")


async def test_an_approval_and_the_lapse_at_once_give_one_answer(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            lapsed, replied = await asyncio.gather(
                live.orchestrator.lapse(NOW + WAITS),
                answer(live, "approve", started.run_id),
            )
            run = await Run.objects.aget(id=started.run_id)
            approved, ran_out = await entries("run_approved"), await entries("run_lapsed")
            if replied["ok"]:
                assert (lapsed, run.state, len(approved), len(ran_out)) == (0, "queued", 1, 0)
            else:
                assert replied["error"] == NOT_AWAITING
                assert (lapsed, run.state, run.reason) == (1, "cancelled", UNAPPROVED)
                assert (len(approved), len(ran_out)) == (0, 1)


async def test_a_run_nobody_approves_lapses_a_day_after_it_was_made(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            assert await live.orchestrator.lapse(NOW + WAITS - timedelta(seconds=1)) == 0
            assert (await Run.objects.aget(id=started.run_id)).state == "awaiting_approval"
            assert await live.orchestrator.lapse(NOW + WAITS) == 1
            run = await Run.objects.aget(id=started.run_id)
            assert (run.state, run.reason) == ("cancelled", UNAPPROVED)
            assert run.finished_at is not None
            [entry] = await entries("run_lapsed")
            assert (entry.person_id, entry.login) == (None, "")
            assert entry.detail.startswith(f"{SHOP} at {SHOP_HEAD[:7]}")
            assert entry.detail.endswith(f", run {started.run_id}, with the token ci-checks")
            assert live.orchestrator.queue.take_awaiting(started.run_id) is None
            assert await live.orchestrator.lapse(NOW + WAITS) == 0
            assert len(await entries("run_lapsed")) == 1


async def test_a_run_held_again_after_a_restart_still_lapses(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            live.orchestrator.queue.take_awaiting(started.run_id)  # the restart empties it
            await recover(live.orchestrator.queue, RecordingRunner(), workspaces)
            assert live.orchestrator.queue.place(started.run_id) is None
            assert await live.orchestrator.lapse(NOW + WAITS) == 1
            run = await Run.objects.aget(id=started.run_id)
            assert (run.state, run.reason) == ("cancelled", UNAPPROVED)


async def test_an_approval_after_the_run_lapsed_is_refused(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            live.orchestrator._clock = Ticking(NOW + WAITS)
            reply = await answer(live, "approve", started.run_id)
            assert reply == {"ok": False, "error": NOT_AWAITING}
            run = await Run.objects.aget(id=started.run_id)
            assert (run.state, run.reason) == ("cancelled", UNAPPROVED)
            assert not await entries("run_approved")
            assert len(await entries("run_lapsed")) == 1


async def test_a_page_read_after_the_lapse_shows_the_run_cancelled(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        clock = Ticking()
        async with waiting_live(workspaces, tmp_path, fake, clock) as live:
            started = await start_with(live, 5, "4.00")
            clock.now = NOW + WAITS
            page = await live.client.run_page(WALKER, started.run_id, within=None)
            assert page.run.state == "cancelled"
            assert page.run.reason == UNAPPROVED
            assert page.run.awaiting is None


async def test_the_runs_list_after_the_lapse_shows_the_run_cancelled(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        clock = Ticking()
        async with waiting_live(workspaces, tmp_path, fake, clock) as live:
            started = await start_with(live, 5, "4.00")
            [before] = await live.client.runs_for(WALKER)
            assert before.state == "awaiting_approval"
            clock.now = NOW + WAITS
            [after] = await live.client.runs_for(WALKER)
            assert (after.id, after.state) == (started.run_id, "cancelled")


async def test_stopping_a_run_awaiting_approval_cancels_it(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            reply = await request(live.socket, "stop", by=8, run_id=started.run_id, within=None)
            assert reply == {"ok": True, "result": {"run_id": started.run_id, "state": "cancelled"}}
            run = await Run.objects.aget(id=started.run_id)
            assert (run.state, run.reason) == ("cancelled", CANCELLED)
            assert len(await entries("run_stopped")) == 1
            assert not await entries("run_declined")
            assert live.orchestrator.queue.take_awaiting(started.run_id) is None
            later = await answer(live, "approve", started.run_id)
            assert later == {"ok": False, "error": NOT_AWAITING}
            assert not await entries("run_approved")


async def test_a_stopped_run_awaiting_approval_frees_its_count_in_the_queue(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(
            workspaces, tmp_path, fake, limits=Limits(12, 12, 1, 50.0, 14)
        ) as live:
            started = await start_with(live, 5, "4.00")
            with pytest.raises(OrchestratorRefused, match="the queue already holds 1 runs"):
                await start_with(live, 1, "4.00")
            await request(live.socket, "stop", by=8, run_id=started.run_id, within=None)
            assert (await Run.objects.aget(id=started.run_id)).state == "cancelled"
            again = await start_with(live, 1, "4.00")
            assert again.state == "queued"


async def test_a_run_awaiting_approval_shows_its_estimate_allowance_and_lapse(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            spent = await charged("1.85", NOW - timedelta(hours=1), by=WALKER)
            await Run.objects.filter(id=spent.id).aupdate(state="finished")
            starter = await live.client.run_page(WALKER, started.run_id, within=None)
            assert starter.run.awaiting == Awaiting(
                "5.00", "4.00", (NOW + timedelta(days=1)).isoformat()
            )
            assert (starter.run.may_approve, starter.run.may_stop) == (True, False)
            assert starter.run.spent_today_usd == "1.85"
            assert starter.run.place is None
            boss = await live.client.run_page(8, started.run_id, within=None)
            assert boss.run.awaiting == starter.run.awaiting
            assert (boss.run.may_approve, boss.run.may_stop) == (False, True)
            assert boss.run.spent_today_usd is None
            reader = await live.client.run_page(9, started.run_id, within=None)
            assert (reader.run.may_approve, reader.run.may_stop) == (False, False)
            assert reader.run.spent_today_usd is None


async def test_the_sweep_lapses_runs(
    tmp_path: Path, async_database: Path, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[datetime] = []

    async def lapse(now: datetime) -> int:
        seen.append(now)
        return 0

    await server._sweep_once(LIMITS, tmp_path / "results", lapse=lapse)
    assert len(seen) == 1
    assert abs((datetime.now(UTC) - seen[0]).total_seconds()) < 60

    async def broken(now: datetime) -> int:
        raise OperationalError("database is locked: /var/secret-marker")

    old = await Run.objects.acreate(
        mode="full",
        app_name="x",
        source="/x",
        brief="default",
        model=FINISHES,
        persona_ids=["skims"],
        cost_ceiling_usd=Decimal("1"),
        state="finished",
        finished_at=datetime.now(UTC) - timedelta(days=40),
    )
    with caplog.at_level(logging.WARNING):
        await server._sweep_once(LIMITS, tmp_path / "results", lapse=broken)
    assert "the lapse failed (OperationalError)" in caplog.text
    assert "secret-marker" not in caplog.text
    assert not await Run.objects.filter(id=old.id).aexists()  # the other steps still ran


def fails_once(monkeypatch: pytest.MonkeyPatch, name: str) -> list[str]:
    """Make the named row update of the server raise a database error on its first call only,
    as SQLite does when the database is locked. Returns the ids it failed for."""
    real = getattr(server, name)
    failed: list[str] = []

    def update(run_id: str, *args: Any) -> Any:
        if not failed:
            failed.append(run_id)
            raise OperationalError("database is locked: /var/secret-marker")
        return real(run_id, *args)

    monkeypatch.setattr(server, name, update)
    return failed


async def test_a_lapse_whose_update_fails_holds_the_run_and_carries_on(
    workspaces: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            one = await start_with(live, 5, "4.00")
            two = await start_with(live, 6, "4.00")
            failed = fails_once(monkeypatch, "_cancel_queued")
            with caplog.at_level(logging.ERROR):
                assert await live.orchestrator.lapse(NOW + WAITS) == 1
            assert "OperationalError" in caplog.text
            assert "secret-marker" not in caplog.text
            (broken,) = failed
            other = two.run_id if broken == one.run_id else one.run_id
            states = {r.id: r.state async for r in Run.objects.all()}
            assert states == {broken: "awaiting_approval", other: "cancelled"}
            # Still held, so the next lapse takes it.
            assert await live.orchestrator.lapse(NOW + WAITS) == 1
            assert (await Run.objects.aget(id=broken)).state == "cancelled"


async def test_a_drop_whose_update_fails_leaves_the_run_answerable(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            fails_once(monkeypatch, "_cancel_queued")
            with pytest.raises(OperationalError):
                await live.orchestrator.drop(
                    {"by": WALKER, "run_id": started.run_id, "within": None, "through": None}
                )
            assert not await entries("run_declined")
            reply = await answer(live, "drop", started.run_id)
            assert reply["ok"] is True
            assert (await Run.objects.aget(id=started.run_id)).state == "cancelled"


async def test_an_approval_whose_update_fails_leaves_the_run_answerable(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00")
            fails_once(monkeypatch, "_set_state")
            with pytest.raises(OperationalError):
                await live.orchestrator.approve(
                    {"by": WALKER, "run_id": started.run_id, "within": None, "through": None}
                )
            assert live.orchestrator.queue.place(started.run_id) is None
            assert not await entries("run_approved")
            reply = await answer(live, "approve", started.run_id)
            assert reply["result"]["state"] == "queued"


async def test_a_retried_start_after_a_drop_reports_the_real_state(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with waiting_live(workspaces, tmp_path, fake) as live:
            started = await start_with(live, 5, "4.00", request_key="k-drop")
            await answer(live, "drop", started.run_id)
            again = await start_with(live, 5, "4.00", request_key="k-drop")
            assert (again.run_id, again.state, again.awaiting) == (
                started.run_id,
                "cancelled",
                None,
            )
            assert again.reason == DECLINED


async def test_a_retried_start_after_a_lapse_reports_the_real_state(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        clock = Ticking()
        async with waiting_live(workspaces, tmp_path, fake, clock) as live:
            started = await start_with(live, 5, "4.00", request_key="k-lapse")
            await live.orchestrator.lapse(NOW + WAITS)
            again = await start_with(live, 5, "4.00", request_key="k-lapse")
            assert (again.state, again.reason) == ("cancelled", UNAPPROVED)
            assert again.run_id == started.run_id


async def test_a_second_start_with_the_same_request_key_gives_the_first_run(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            first = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP,
                ref="",
                mode="quick",
                brief="default",
                focus=None,
                request_key="k-1",
            )
            asked = len(fake.requests)
            second = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP,
                ref="",
                mode="quick",
                brief="default",
                focus=None,
                request_key="k-1",
            )
            assert second == first
            # The second asks GitHub where the ref points now.
            assert len(fake.requests) > asked
            assert await Run.objects.acount() == 1
            assert await AuditEvent.objects.filter(action="run_started").acount() == 1
            # Once the run has left the queue its place is 0.
            live.orchestrator.queue.cancel(first.run_id)
            third = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP,
                ref="",
                mode="quick",
                brief="default",
                focus=None,
                request_key="k-1",
            )
            assert (third.run_id, third.place) == (first.run_id, 0)


async def test_two_starts_with_the_same_request_key_at_once_make_one_run(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:

            def start() -> Any:
                return live.client.start_from_github(
                    by=WALKER,
                    repository=SHOP,
                    ref="",
                    mode="quick",
                    brief="default",
                    focus=None,
                    request_key="k-1",
                )

            one, two = await asyncio.gather(start(), start())
            assert one.run_id == two.run_id
            assert await Run.objects.acount() == 1
            assert await AuditEvent.objects.filter(action="run_started").acount() == 1


@pytest.mark.parametrize(
    "changed",
    [
        {"mode": "full"},
        {"focus": "the basket"},
        {"personas": ["edge-cases"]},
        {"model": "claude-opus-5-5"},
        {"ref": "feature/x"},
    ],
    ids=["mode", "focus", "personas", "model", "ref"],
)
async def test_a_held_request_key_sent_with_other_arguments_is_refused(
    workspaces: Path, tmp_path: Path, changed: dict[str, Any]
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            # Another name for the same commit, so that only the ref's name differs.
            fake.refs[(SHOP, "refs/heads/feature/x")] = SHOP_HEAD
            asked: dict[str, Any] = {
                "by": WALKER,
                "repository": SHOP,
                "ref": "",
                "mode": "quick",
                "brief": "default",
                "focus": None,
                "request_key": "k-1",
            }
            first = await live.client.start_from_github(**asked)
            with pytest.raises(OrchestratorRefused) as refused:
                await live.client.start_from_github(**(asked | changed))
            assert str(refused.value) == (
                f"That request key started run {first.run_id} with other arguments. "
                "Use a new key for a new run."
            )
            assert await Run.objects.acount() == 1


async def test_a_held_request_key_is_refused_once_its_branch_has_moved(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            asked: dict[str, Any] = {
                "by": WALKER,
                "repository": SHOP,
                "ref": "",
                "mode": "quick",
                "brief": "default",
                "focus": None,
                "request_key": "k-1",
            }
            first = await live.client.start_from_github(**asked)
            moved = SHOP_HEAD[::-1]
            fake.refs[(SHOP, "refs/heads/trunk")] = moved
            fake.files[(SHOP, moved, "footfall.toml")] = SHOP_MANIFEST
            fake.files[(SHOP, moved, "footfall/briefs/default.md")] = SHOP_BRIEF
            with pytest.raises(OrchestratorRefused) as refused:
                await live.client.start_from_github(**asked)
            assert str(refused.value) == (
                f"trunk is now at {moved[:7]}. That request key started run {first.run_id} "
                f"at {SHOP_HEAD[:7]}. Use a new key to test {moved[:7]}."
            )
            assert await Run.objects.acount() == 1


async def test_the_same_request_key_from_another_person_starts_another_run(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            fake.permissions[(SHOP, "reader")] = "read"
            await Person.objects.acreate(github_id=9, login="reader", allowed=True, checked_at=NOW)
            ids = set()
            for by in (WALKER, 9):
                started = await live.client.start_from_github(
                    by=by,
                    repository=SHOP,
                    ref="",
                    mode="quick",
                    brief="default",
                    focus=None,
                    request_key="k-1",
                )
                ids.add(started.run_id)
            assert len(ids) == 2


async def test_a_start_takes_its_personas_and_model(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP,
                ref="",
                mode="full",
                brief="default",
                focus=None,
                personas=["low-vision", "edge-cases"],
                model="claude-opus-5-5",
            )
            run = await Run.objects.aget(id=started.run_id)
            assert run.persona_ids == ["low-vision", "edge-cases"]
            assert run.model == "claude-opus-5-5"
            assert sorted([p.persona async for p in RunPersona.objects.filter(run=run)]) == [
                "edge-cases",
                "low-vision",
            ]


async def test_a_start_with_no_model_takes_the_instances(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await live.client.start_from_github(
                by=WALKER, repository=SHOP, ref="", mode="quick", brief="default", focus=None
            )
            run = await Run.objects.aget(id=started.run_id)
            assert run.model == DEFAULT_MODEL
            assert run.persona_ids == ["skims", "low-vision"]


async def test_a_start_refuses_more_personas_than_the_instance_allows(
    workspaces: Path, tmp_path: Path
) -> None:
    limits = Limits(2, 12, 5, 50.0, 14)
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake, limits=limits) as live:
            asked = ["skims", "low-vision", "edge-cases"]
            assert "at most 2 personas, not 3" in await refusal_of(live, personas=asked)


async def test_a_start_refuses_an_unknown_persona(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            assert "no-such-persona" in await refusal_of(live, personas=["no-such-persona"])


async def test_a_start_refuses_a_model_footfall_does_not_ask_for(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            assert await refusal_of(live, model="claude-opus-5") == (
                "model must be claude-sonnet-5-5, claude-opus-5-5, or null"
            )


@pytest.mark.parametrize(
    "change",
    [
        {"request_key": ""},
        {"request_key": "x" * 65},
        {"request_key": "a b"},
        {"token": "a b"},
        {"token": ""},
        {"within": "octo/app"},
        {"within": ["shop"]},
        {"within": ["a/b"] * 101},
        {"personas": "skims"},
    ],
)
async def test_a_start_with_a_bad_new_field_is_refused(
    workspaces: Path, tmp_path: Path, change: dict[str, Any]
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            reply = await request(live.socket, "start_from_github", **from_github(**change))
            assert reply["ok"] is False
            assert not await Run.objects.aexists()


async def test_a_start_outside_within_is_refused(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            expected = f"You cannot read {SHOP} on GitHub."
            assert await refusal_of(live, within=["octo/other"]) == expected
            assert await refusal_of(live, within=[]) == expected
            started = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP,
                ref="",
                mode="quick",
                brief="default",
                focus=None,
                within=[SHOP.upper()],
            )
            assert started.place == 1


async def test_a_held_request_key_sent_with_another_repository_is_refused(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            first = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP,
                ref="",
                mode="quick",
                brief="default",
                focus=None,
                request_key="k-1",
            )
            asked = len(fake.requests)
            with pytest.raises(OrchestratorRefused) as refused:
                await live.client.start_from_github(
                    by=WALKER,
                    repository="Negroni-Venture-Studios/elsewhere",
                    ref="",
                    mode="quick",
                    brief="default",
                    focus=None,
                    request_key="k-1",
                )
            assert str(refused.value) == "That request key belongs to another run. Use a new one."
            assert first.run_id not in str(refused.value)
            assert len(fake.requests) == asked
            # The same repository in another case is the same run.
            same = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP.upper(),
                ref="",
                mode="quick",
                brief="default",
                focus=None,
                request_key="k-1",
            )
            assert same.run_id == first.run_id
            assert await Run.objects.acount() == 1


async def test_a_held_request_key_outside_within_is_refused(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            first = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP,
                ref="",
                mode="quick",
                brief="default",
                focus=None,
                request_key="k-1",
            )
            # The same key for a repository the token reaches: the held run is outside it.
            other = "Negroni-Venture-Studios/elsewhere"
            with pytest.raises(OrchestratorRefused) as refused:
                await live.client.start_from_github(
                    by=WALKER,
                    repository=other,
                    ref="",
                    mode="quick",
                    brief="default",
                    focus=None,
                    request_key="k-1",
                    within=[other],
                )
            assert str(refused.value) == "That request key belongs to another run. Use a new one."
            assert first.run_id not in str(refused.value)


async def test_the_web_process_may_start_a_run_from_github() -> None:
    assert "start_from_github" in WEB_OPERATIONS
    assert "start_from_github" in OPERATIONS
    assert "start" not in WEB_OPERATIONS


@pytest.mark.parametrize(
    "change",
    [
        {"by": 0},
        {"by": "7"},
        {"repository": "shop"},
        {"repository": "-x/shop"},
        {"repository": "a/b/c"},
        {"repository": f"{'a' * 40}/shop"},
        {"repository": "a/" + "b" * 101},
        {"ref": "x" * 256},
        {"ref": None},
        {"mode": "slow"},
        {"brief": "Default"},
        {"focus": 3},
    ],
)
async def test_a_request_from_github_with_a_bad_field_is_refused(
    workspaces: Path, tmp_path: Path, change: dict[str, Any]
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            reply = await request(live.socket, "start_from_github", **from_github(**change))
            assert reply["ok"] is False
            assert not await Run.objects.aexists()


@pytest.mark.parametrize("name", [".", ".."])
async def test_a_repository_named_dot_or_dotdot_is_a_bad_field_and_not_a_github_outage(
    workspaces: Path, tmp_path: Path, name: str
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            before = len(fake.requests)
            reply = await request(
                live.socket, "start_from_github", **from_github(repository=f"octo/{name}")
            )
            assert reply["ok"] is False
            assert "must be a repository's owner and name" in reply["error"]
            assert len(fake.requests) == before


async def test_a_refused_person_and_a_repository_they_cannot_read_are_refused(
    workspaces: Path, tmp_path: Path
) -> None:
    copy = f"You cannot read {SHOP} on GitHub."
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            await Person.objects.acreate(github_id=8, login="gone", allowed=False, checked_at=NOW)
            fake.permissions[(SHOP, "reader")] = "none"
            await Person.objects.acreate(github_id=9, login="reader", allowed=True, checked_at=NOW)
            assert await refusal_of(live, by=8) == copy  # no longer allowed
            assert await refusal_of(live, by=10) == copy  # unknown
            before = len(fake.requests)
            assert await refusal_of(live, by=9) == copy  # allowed, and GitHub says none
            asked = [r.path for r in fake.requests[before:]]
            assert not any("/commits/" in p or "/contents/" in p for p in asked)


async def test_a_repository_without_the_app_is_refused(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            other = "Negroni-Venture-Studios/elsewhere"
            fake.permissions[(other, "octocat")] = "read"
            reply = await refusal_of(live, repository=other)
            assert reply == f"Footfall's GitHub App is not installed on {other}."


async def test_a_ref_refusal_reaches_the_caller(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            fake.refs[(SHOP, "refs/pull/1/head")] = SHOP_HEAD
            assert await refusal_of(live, ref="refs/pull/1/head") == (
                f"Footfall does not run pull request refs. Give a branch, a tag, or a commit "
                f"of {SHOP}."
            )
            assert await refusal_of(live, ref="nowhere") == (
                f"{SHOP} has no branch, tag, or commit called nowhere."
            )
            assert await refusal_of(live, brief="missing") == (
                f"{SHOP} has no brief called missing at {SHOP_HEAD[:7]}."
            )
            fake.files[(SHOP, SHOP_HEAD, "footfall.toml")] = b'name = "x"\n[test]\nbogus = 1\n'
            reply = await request(live.socket, "start_from_github", **from_github())
            assert reply["ok"] is False
            assert "bogus" in reply["error"]
            assert not await Run.objects.aexists()


@pytest.mark.parametrize("status", [503, 403, 409])
async def test_github_not_answering_is_refused(
    workspaces: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture, status: int
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            fake.fail[f"/repos/{SHOP}/collaborators/octocat/permission"] = (status, {})
            with caplog.at_level(logging.DEBUG):
                assert await refusal_of(live) == "GitHub did not answer. Try again in a minute."
            assert "GitHub failed for a run of a repository (GitHub" in caplog.text
            for token in issued(fake):
                assert token not in caplog.text


async def test_an_app_that_is_no_longer_installed_is_refused(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            fake.installations.clear()
            fake.revoke_installation_tokens()
            fake.fail[f"/repos/{SHOP}"] = (401, {})
            assert await refusal_of(live) == f"Footfall's GitHub App is not installed on {SHOP}."


async def test_a_full_run_is_refused_at_a_reached_ceiling_and_a_quick_run_is_not(
    workspaces: Path, tmp_path: Path
) -> None:
    day = DaySpend(50.0, 61.5, clock=lambda: NOW)
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake, day=day) as live:
            await Person.objects.filter(github_id=WALKER).aupdate(day_ceiling_usd=Decimal("2.25"))
            spent = await charged("3.10", NOW - timedelta(hours=1), by=WALKER)
            await Run.objects.filter(id=spent.id).aupdate(state="finished")
            reply = await request(live.socket, "start_from_github", **from_github())
            assert reply == {
                "ok": False,
                "error": (
                    "the day's spend ceiling of $50.00 had been reached before the run started"
                ),
            }
            quick = await live.client.start_from_github(
                by=WALKER, repository=SHOP, ref="", mode="quick", brief="default", focus=None
            )
            assert quick.place == 1
            live.orchestrator._day = DaySpend(50.0, 0.0, clock=lambda: NOW)  # a new day's spend
            reply = await request(live.socket, "start_from_github", **from_github())
            assert reply == {
                "ok": False,
                "error": (
                    "this person's daily ceiling of $2.25 had been reached before the run started"
                ),
            }
            assert [r.id async for r in Run.objects.exclude(id=spent.id)] == [quick.run_id]
            again = await live.client.start_from_github(
                by=WALKER, repository=SHOP, ref="", mode="quick", brief="default", focus=None
            )
            assert again.place == 2


async def test_a_full_queue_leaves_no_row(workspaces: Path, tmp_path: Path) -> None:
    limits = Limits(12, 12, 1, 50.0, 14)
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake, limits=limits) as live:
            first = await live.client.start_from_github(
                by=WALKER, repository=SHOP, ref="", mode="quick", brief="default", focus=None
            )
            assert first.place == 1
            assert "queue already holds 1 runs" in await refusal_of_second(live)
            assert await Run.objects.acount() == 1
            assert await AuditEvent.objects.filter(action="run_started").acount() == 1


async def refusal_of_second(live: Live) -> str:
    reply = await request(live.socket, "start_from_github", **from_github(mode="quick"))
    assert reply["ok"] is False
    return str(reply["error"])


async def test_the_client_starts_a_run_from_github(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with github_live(workspaces, tmp_path, fake) as live:
            started = await live.client.start_from_github(
                by=WALKER,
                repository=SHOP,
                ref="trunk",
                mode="full",
                brief="default",
                focus="the basket",
            )
            assert started.place == 1
            run = await Run.objects.aget(id=started.run_id)
            assert (run.repository, run.ref, run.commit, run.focus) == (
                SHOP,
                "trunk",
                SHOP_HEAD,
                "the basket",
            )
            with pytest.raises(OrchestratorRefused, match="has no branch, tag, or commit"):
                await live.client.start_from_github(
                    by=WALKER,
                    repository=SHOP,
                    ref="nope",
                    mode="full",
                    brief="default",
                    focus=None,
                )


def shop_tarball(files: dict[str, bytes]) -> bytes:
    """What GitHub sends for `SHOP` at `SHOP_HEAD`: the files under one top folder."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        top = tarfile.TarInfo("Negroni-Venture-Studios-shop-7c2e91d")
        top.type, top.mode = tarfile.DIRTYPE, 0o755
        archive.addfile(top)
        for name, data in files.items():
            member = tarfile.TarInfo(f"{top.name}/{name}")
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return buffer.getvalue()


SHOP_FILES = {"footfall.toml": SHOP_MANIFEST, "footfall/briefs/default.md": SHOP_BRIEF}


@contextlib.asynccontextmanager
async def downloading(
    workspaces: Path,
    tmp_path: Path,
    fake: FakeGitHub,
    runner: RecordingRunner,
    *,
    clock: Callable[[], datetime] = lambda: NOW,
    disk_budget: int | None = None,
    disk_free: Callable[[Path], int] | None = None,
) -> AsyncIterator[Live]:
    """The orchestrator on the fake GitHub, its queue not yet served, whose runs go through
    the real `execute` with the orchestrator's own download and a runner that records."""
    accounts = await on_github(fake, tmp_path, clock)
    box: list[Live] = []

    async def go(run_id: str, cancelled: asyncio.Event) -> None:
        await execute(
            run_id,
            runner=runner,
            day=DaySpend(100.0, 0.0),
            cancelled=cancelled,
            results=tmp_path / "results",
            workspaces=workspaces,
            fetch=box[0].orchestrator._fetch,
        )

    async with serving(
        workspaces,
        go,
        serve_queue=False,
        accounts=accounts,
        clock=clock,
        disk_budget=disk_budget,
        disk_free=disk_free,
    ) as live:
        box.append(live)
        yield live


async def run_queued_run(live: Live, run: str) -> Run:
    """Serve the queue until the run is over, and return its row."""
    task = asyncio.create_task(live.orchestrator.queue.serve())
    try:

        async def over() -> bool:
            return (await Run.objects.aget(id=run)).state in Run.OVER

        await eventually(over)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return await Run.objects.aget(id=run)


async def start_quick(live: Live) -> str:
    started = await live.client.start_from_github(
        by=WALKER, repository=SHOP, ref="", mode="quick", brief="default", focus=None
    )
    return started.run_id


async def test_the_download_uses_a_token_minted_when_the_run_leaves_the_queue(
    workspaces: Path, tmp_path: Path
) -> None:
    now = [NOW]
    runner = RecordingRunner()
    runner.fail["prepare"] = RunnerError("stopped after prepare")
    with github_fake() as fake:
        fake.expires_at = "2026-12-02T10:30:00Z"
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(SHOP_FILES)
        async with downloading(workspaces, tmp_path, fake, runner, clock=lambda: now[0]) as live:
            run = await start_quick(live)
            assert len(fake.issued_tokens()) == 1
            # An hour and a half in the queue: the first token is spent.
            now[0] = NOW + timedelta(minutes=90)
            fake.expires_at = "2026-12-02T12:30:00Z"
            ended = await run_queued_run(live, run)
            first, second = fake.issued_tokens()
            (download,) = [r for r in fake.requests if "/tarball/" in r.path]
            sent = {name.lower(): value for name, value in download.headers.items()}
            assert sent["authorization"] == f"Bearer {second}"
            assert first != second
            assert set(runner.workspace_files) == {"footfall.toml", "footfall"}
            assert (ended.state, ended.reason) == ("failed", "stopped after prepare")


async def test_files_over_the_disk_budget_fail_the_run(workspaces: Path, tmp_path: Path) -> None:
    runner = RecordingRunner()
    big = bytes(2**20 + 1)  # zeros: a small download that unpacks to over a mebibyte
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball({**SHOP_FILES, "assets/big.bin": big})
        async with downloading(workspaces, tmp_path, fake, runner, disk_budget=2**20) as live:
            ended = await run_queued_run(live, await start_quick(live))
    assert ended.state == "failed"
    assert ended.reason == "The files at 7c2e91d need more than the disk budget of 1 MiB."
    assert runner.called("prepare") == []
    assert list(workspaces.iterdir()) == []


async def test_github_failing_mid_download_fails_the_run(workspaces: Path, tmp_path: Path) -> None:
    runner = RecordingRunner()
    slow = noise(43, 4096)
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball({**SHOP_FILES, "assets/slow.bin": slow})
        async with downloading(workspaces, tmp_path, fake, runner) as live:
            run = await start_quick(live)
            fake.cut_short = True  # GitHub promises the whole file, sends half, and closes
            ended = await run_queued_run(live, run)
    assert ended.state == "failed"
    assert ended.reason == "GitHub did not send the files at 7c2e91d."
    assert runner.called("prepare") == []
    assert list(workspaces.iterdir()) == []


@pytest.mark.parametrize("cancels", [1, 2])
async def test_a_run_cancelled_during_the_download_leaves_no_workspace_to_reappear(
    workspaces: Path, tmp_path: Path, cancels: int
) -> None:
    runner = RecordingRunner()
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(SHOP_FILES)
        async with downloading(workspaces, tmp_path, fake, runner) as live:
            run = await start_quick(live)
            workspace = workspaces / run
            fake.drip = 0.003  # the files come a byte at a time
            running = asyncio.create_task(
                execute(
                    run,
                    runner=runner,
                    day=DaySpend(100.0, 0.0),
                    cancelled=asyncio.Event(),
                    results=tmp_path / "results",
                    workspaces=workspaces,
                    fetch=live.orchestrator._fetch,
                )
            )

            async def unpacking_has_begun() -> bool:
                # The folder is made before the first read, so the download is under way.
                return workspace.exists()

            await eventually(unpacking_has_begun)
            for _ in range(cancels):  # a second cancel arrives while the thread is awaited
                running.cancel()
                await asyncio.sleep(0)
            await asyncio.gather(running, return_exceptions=True)
            # The thread has ended: nothing it writes later can bring the folder back.
            for _ in range(200):
                assert not workspace.exists()
                await asyncio.sleep(0.01)
    assert runner.called("prepare") == []
    assert (await Run.objects.aget(id=run)).state == "failed"


async def test_a_second_cancel_waits_for_the_unpacking_thread_too(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()
    real_read = server._Stoppable.read

    def held(self: server._Stoppable, size: int = -1) -> bytes:
        entered.set()
        assert release.wait(10), "the test never let the thread go"
        return real_read(self, size)

    monkeypatch.setattr(server._Stoppable, "read", held)
    runner = RecordingRunner()
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(SHOP_FILES)
        async with downloading(workspaces, tmp_path, fake, runner) as live:
            run = await start_quick(live)
            workspace = workspaces / run
            running = asyncio.create_task(
                execute(
                    run,
                    runner=runner,
                    day=DaySpend(100.0, 0.0),
                    cancelled=asyncio.Event(),
                    results=tmp_path / "results",
                    workspaces=workspaces,
                    fetch=live.orchestrator._fetch,
                )
            )

            async def thread_is_held() -> bool:
                return entered.is_set()

            try:
                await eventually(thread_is_held)
                running.cancel()
                await asyncio.sleep(0.05)
                running.cancel()  # the thread is still inside its read
                await asyncio.sleep(0.2)
                assert not running.done()
                assert workspace.exists()
            finally:
                release.set()  # a failed assertion must not leave the thread held
            (outcome,) = await asyncio.gather(running, return_exceptions=True)
            assert isinstance(outcome, asyncio.CancelledError)
            assert not workspace.exists()
    assert runner.called("prepare") == []


async def test_a_persons_cancel_stops_a_download_and_ends_the_run_cancelled(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()
    reads: list[int] = []
    real_read = server._Stoppable.read

    def held(self: server._Stoppable, size: int = -1) -> bytes:
        reads.append(size)
        entered.set()
        assert release.wait(10), "the test never let the thread go"
        return real_read(self, size)

    monkeypatch.setattr(server._Stoppable, "read", held)
    runner = RecordingRunner()
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(SHOP_FILES)
        async with downloading(workspaces, tmp_path, fake, runner) as live:
            run = await start_quick(live)
            serving_queue = asyncio.create_task(live.orchestrator.queue.serve())
            try:

                async def thread_is_held() -> bool:
                    return entered.is_set()

                await eventually(thread_is_held)
                assert (await live.orchestrator.cancel(run))["state"] == "preparing"
                await asyncio.sleep(0.1)
                # The thread has to end before the workspace goes, so the run waits for it.
                assert (await Run.objects.aget(id=run)).state == "preparing"
                release.set()

                async def over() -> bool:
                    return (await Run.objects.aget(id=run)).state in Run.OVER

                await eventually(over)
            finally:
                release.set()
                serving_queue.cancel()
                await asyncio.gather(serving_queue, return_exceptions=True)
            ended = await Run.objects.aget(id=run)
    assert (ended.state, ended.reason) == ("cancelled", "the run was cancelled")
    assert len(reads) == 1  # the held read was the last: the thread was stopped, not let run on
    assert runner.called("prepare") == []
    assert list(workspaces.iterdir()) == []


async def test_a_download_that_fails_after_the_cancel_is_recorded_as_cancelled(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()

    def failing(self: server._Stoppable, size: int = -1) -> bytes:
        entered.set()
        assert release.wait(10), "the test never let the thread go"
        raise OSError("the disk filled up")

    monkeypatch.setattr(server._Stoppable, "read", failing)
    runner = RecordingRunner()
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(SHOP_FILES)
        async with downloading(workspaces, tmp_path, fake, runner) as live:
            run = await start_quick(live)
            serving_queue = asyncio.create_task(live.orchestrator.queue.serve())
            try:

                async def thread_is_held() -> bool:
                    return entered.is_set()

                await eventually(thread_is_held)
                await live.orchestrator.cancel(run)
                release.set()

                async def over() -> bool:
                    return (await Run.objects.aget(id=run)).state in Run.OVER

                await eventually(over)
            finally:
                release.set()
                serving_queue.cancel()
                await asyncio.gather(serving_queue, return_exceptions=True)
            ended = await Run.objects.aget(id=run)
    assert ended.state == "cancelled"


async def test_only_two_downloads_run_at_once_and_a_cancel_reaches_one_that_waits(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert server.MOST_DOWNLOADS == 2
    release = threading.Event()
    held: list[int] = []
    real_read = server._Stoppable.read

    def holding(self: server._Stoppable, size: int = -1) -> bytes:
        held.append(size)
        assert release.wait(10), "the test never let the thread go"
        return real_read(self, size)

    monkeypatch.setattr(server._Stoppable, "read", holding)
    runner = RecordingRunner()
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(SHOP_FILES)
        async with downloading(workspaces, tmp_path, fake, runner) as live:
            runs = [await start_quick(live) for _ in range(3)]
            fetches = [
                asyncio.create_task(live.orchestrator._fetch(run, workspaces / run)) for run in runs
            ]

            def tarball_requests() -> int:
                return len([r for r in fake.requests if "/tarball/" in r.path])

            try:

                async def two_are_downloading() -> bool:
                    return len(held) >= 2

                await eventually(two_are_downloading)
                await asyncio.sleep(0.2)
                assert tarball_requests() == 2  # the third waits for a place
                assert not fetches[2].done()
                fetches[2].cancel()  # a cancel reaches a run that waits for a place
                (outcome,) = await asyncio.gather(fetches[2], return_exceptions=True)
                assert isinstance(outcome, asyncio.CancelledError)
                assert not (workspaces / runs[2]).exists()
            finally:
                release.set()
            await asyncio.gather(fetches[0], fetches[1])
            assert tarball_requests() == 2
            # The places are given back: the third download goes ahead.
            await live.orchestrator._fetch(runs[2], workspaces / runs[2])
            assert tarball_requests() == 3
    assert (workspaces / runs[2] / "footfall.toml").exists()


DISK_BUDGET = 3 * 1024**2


def tarball_requests_of(fake: FakeGitHub) -> list[Any]:
    return [r for r in fake.requests if "/tarball/" in r.path]


async def test_a_download_with_too_little_disk_free_fails_the_run(
    workspaces: Path, tmp_path: Path
) -> None:
    runner = RecordingRunner()
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(SHOP_FILES)
        async with downloading(
            workspaces,
            tmp_path,
            fake,
            runner,
            disk_budget=DISK_BUDGET,
            disk_free=lambda _: DISK_BUDGET + server.DISK_RESERVE - 1,
        ) as live:
            run = await start_quick(live)
            tokens = len(fake.issued_tokens())
            ended = await run_queued_run(live, run)
            assert len(fake.issued_tokens()) == tokens
    assert ended.state == "failed"
    assert ended.reason == SHORT_OF_DISK
    assert tarball_requests_of(fake) == []
    assert runner.called("prepare") == []
    assert list(workspaces.iterdir()) == []


async def test_a_download_with_just_enough_disk_free_goes_ahead(
    workspaces: Path, tmp_path: Path
) -> None:
    runner = RecordingRunner()
    runner.fail["prepare"] = RunnerError("stopped after prepare")
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(SHOP_FILES)
        async with downloading(
            workspaces,
            tmp_path,
            fake,
            runner,
            disk_budget=DISK_BUDGET,
            disk_free=lambda _: DISK_BUDGET + server.DISK_RESERVE,
        ) as live:
            ended = await run_queued_run(live, await start_quick(live))
    assert ended.reason == "stopped after prepare"
    assert set(runner.workspace_files) == {"footfall.toml", "footfall"}


async def test_two_downloads_at_once_each_need_room_for_both(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    held: list[int] = []
    real_read = server._Stoppable.read

    def holding(self: server._Stoppable, size: int = -1) -> bytes:
        held.append(size)
        assert release.wait(10), "the test never let the thread go"
        return real_read(self, size)

    monkeypatch.setattr(server._Stoppable, "read", holding)
    runner = RecordingRunner()
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(SHOP_FILES)
        async with downloading(
            workspaces,
            tmp_path,
            fake,
            runner,
            disk_budget=DISK_BUDGET,
            disk_free=lambda _: 2 * DISK_BUDGET + server.DISK_RESERVE - 1,
        ) as live:
            first, second = [await start_quick(live) for _ in range(2)]
            one = asyncio.create_task(live.orchestrator._fetch(first, workspaces / first))
            try:

                async def first_is_downloading() -> bool:
                    return len(held) >= 1

                await eventually(first_is_downloading)
                with pytest.raises(FetchFailed) as refused:
                    await live.orchestrator._fetch(second, workspaces / second)
                assert refused.value.reason == SHORT_OF_DISK
                assert not (workspaces / second).exists()
                assert len(tarball_requests_of(fake)) == 1
            finally:
                release.set()
            await one
    assert (workspaces / first / "footfall.toml").exists()


async def test_the_disk_is_checked_where_the_workspaces_are(
    workspaces: Path, tmp_path: Path
) -> None:
    asked: list[Path] = []

    def free(path: Path) -> int:
        asked.append(path)
        return DISK_BUDGET + server.DISK_RESERVE

    runner = RecordingRunner()
    runner.fail["prepare"] = RunnerError("stopped after prepare")
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(SHOP_FILES)
        async with downloading(
            workspaces, tmp_path, fake, runner, disk_budget=DISK_BUDGET, disk_free=free
        ) as live:
            await run_queued_run(live, await start_quick(live))
    assert asked == [workspaces]


async def test_members_that_clash_on_disk_fail_the_run_as_unreadable(
    workspaces: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runner = RecordingRunner()
    clashing = {**SHOP_FILES, "assets": b"a file", "assets/logo.png": b"under the file"}
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(clashing)
        async with downloading(workspaces, tmp_path, fake, runner) as live:
            with caplog.at_level(logging.DEBUG):
                ended = await run_queued_run(live, await start_quick(live))
            for token in fake.issued_tokens():
                assert token not in caplog.text
    assert ended.state == "failed"
    assert ended.reason == "GitHub sent files at 7c2e91d that Footfall could not unpack."
    assert runner.called("prepare") == []
    assert list(workspaces.iterdir()) == []


async def test_an_app_uninstalled_while_the_run_waited_fails_it_as_gone(
    workspaces: Path, tmp_path: Path
) -> None:
    runner = RecordingRunner()
    with github_fake() as fake:
        fake.tarballs[(SHOP, SHOP_HEAD)] = shop_tarball(SHOP_FILES)
        async with downloading(workspaces, tmp_path, fake, runner) as live:
            run = await start_quick(live)
            fake.installations.clear()
            fake.revoke_installation_tokens()
            fake.fail[f"/repos/{SHOP}/tarball/{SHOP_HEAD}"] = (401, {})
            ended = await run_queued_run(live, run)
    assert ended.state == "failed"
    assert ended.reason == f"Footfall's GitHub App is no longer installed on {SHOP}."
    assert runner.called("prepare") == []
    assert list(workspaces.iterdir()) == []


# ---------------------------------------------------------------- Runs for a person

ROOT = 5150
HOPPER = 8
LONG_GONE = 9009  # started a run, and Footfall no longer knows them
OTHER = "Negroni-Venture-Studios/other"
OTHER_HEAD = "0b5e7d2f9c1a48e6b3d0f7a2c9e4b1d8a6f3c0e5"
SNUG = "Negroni-Venture-Studios/snug"
EARLIER = datetime(2026, 12, 1, 8, tzinfo=UTC)


@dataclass(frozen=True)
class World:
    """The ids of four runs, made with their creation times out of the order they were made
    in: `hoppers` is the newest, then `other`, `walkers`, and `local`."""

    walkers: str  # of SHOP, started by WALKER
    hoppers: str  # of SHOP, started by HOPPER
    other: str  # of OTHER, started by LONG_GONE
    local: str  # from the command line


async def a_run(at: datetime, **fields: Any) -> str:
    made: dict[str, Any] = {
        "mode": "full",
        "app_name": "Corner Shop",
        "source": "",
        "brief": "default",
        "model": FINISHES,
        "cost_ceiling_usd": Decimal(1),
    }
    run = await Run.objects.acreate(**(made | fields))
    await Run.objects.filter(id=run.id).aupdate(created_at=at)
    return run.id


@pytest.fixture
async def world(async_database: Path) -> World:
    """ROOT, an admin; WALKER, who reads SHOP and SNUG; and HOPPER, who reads SHOP. Neither
    of the last two is an admin."""
    for github_id, login, admin in (
        (ROOT, "root", True),
        (WALKER, "octocat", False),
        (HOPPER, "hopper", False),
    ):
        await Person.objects.acreate(
            github_id=github_id, login=login, allowed=True, admin=admin, checked_at=NOW
        )
    for github_id, repository in ((WALKER, SHOP), (WALKER, SNUG), (HOPPER, SHOP)):
        await Readable.objects.acreate(person_id=github_id, repository=repository)
    walkers = await a_run(
        EARLIER + timedelta(hours=1),
        started_by=WALKER,
        repository=SHOP,
        ref="trunk",
        commit=SHOP_HEAD,
    )
    hoppers = await a_run(
        EARLIER + timedelta(hours=3), started_by=HOPPER, repository=SHOP, commit=SHOP_HEAD[::-1]
    )
    other = await a_run(
        EARLIER + timedelta(hours=2),
        started_by=LONG_GONE,
        repository=OTHER,
        ref="main",
        commit=OTHER_HEAD,
        app_name="Other Shop",
    )
    local = await a_run(EARLIER, app_name="Two Pages", source="/checkouts/two-pages")
    return World(walkers=walkers, hoppers=hoppers, other=other, local=local)


@pytest.fixture
def results(tmp_path: Path) -> Path:
    folder = tmp_path / "results"
    folder.mkdir()
    return folder


@pytest.fixture
async def people_live(workspaces: Path, results: Path, world: World) -> AsyncIterator[Live]:
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, clock=lambda: NOW, results=results
    ) as value:
        yield value


async def findings_and_testers(run_id: str, findings: int, testers: int) -> None:
    """Give a run `findings` findings and `testers` testers."""
    for order in range(findings):
        await Finding.objects.acreate(
            run_id=run_id,
            source="scripted",
            device="iPhone 13",
            title=f"Finding {order}",
            severity="minor",
            page="/",
            steps=[],
            expected="",
            actual="",
            screenshots=[],
            order=order,
        )
    for number in range(testers):
        await RunPersona.objects.acreate(
            run_id=run_id, persona=f"tester-{number}", device="iPhone 13", status="running"
        )


async def test_the_runs_answers_name_the_client(people_live: Live, world: World) -> None:
    await Run.objects.filter(id=world.walkers).aupdate(client_name="Claude")
    listed = {one.id: one for one in await people_live.client.runs_for(WALKER)}
    assert listed[world.walkers].client_name == "Claude"
    page = await people_live.client.run_page(WALKER, world.walkers, within=None)
    assert page.run.client_name == "Claude"
    assert listed[world.hoppers].client_name == ""


async def test_runs_for_and_run_page_answer_the_token_name(people_live: Live, world: World) -> None:
    await Run.objects.filter(id=world.walkers).aupdate(token_name="ci-checks")
    listed = {one.id: one for one in await people_live.client.runs_for(WALKER)}
    assert listed[world.walkers].token_name == "ci-checks"
    assert (
        await people_live.client.run_page(WALKER, world.walkers, within=None)
    ).run.token_name == "ci-checks"
    other = {one.id: one for one in await people_live.client.runs_for(ROOT)}
    assert other[world.other].token_name == ""


async def test_the_list_counts_each_runs_findings_and_testers(
    people_live: Live, world: World
) -> None:
    await findings_and_testers(world.walkers, findings=3, testers=2)
    seen = await people_live.client.runs_for(WALKER)
    assert {line.id: (line.findings, line.testers) for line in seen} == {
        world.walkers: (3, 2),
        world.hoppers: (0, 0),
    }


async def test_the_list_counts_only_the_runs_it_lists(people_live: Live, world: World) -> None:
    """The query for the list carries no count, which would join every run the person may
    see before the limit. Each count asks only about the runs listed."""
    await findings_and_testers(world.walkers, findings=3, testers=2)

    def asked() -> list[str]:
        with CaptureQueriesContext(connection) as queries:
            server._runs_for(WALKER)
        return [query["sql"].upper() for query in queries.captured_queries]

    sql = await sync_to_async(asked)()
    listing = [query for query in sql if f"LIMIT {server.RUNS_LISTED}" in query]
    counts = [query for query in sql if "COUNT(" in query]
    assert len(listing) == 1
    assert "COUNT(" not in listing[0]
    assert len(counts) == 2
    assert all(" IN (" in query for query in counts)


async def test_counting_testers_does_not_multiply_findings(people_live: Live, world: World) -> None:
    await findings_and_testers(world.hoppers, findings=3, testers=4)
    seen = await people_live.client.runs_for(WALKER)
    assert {line.id: (line.findings, line.testers) for line in seen}[world.hoppers] == (3, 4)


def queue_up(live: Live, *runs: str) -> None:
    """Put runs made straight in the database into the queue, as `start` would have."""
    for run in runs:
        live.orchestrator.queue.submit(run, 2)


async def test_runs_for_lists_only_the_runs_of_repositories_the_person_reads(
    people_live: Live, world: World
) -> None:
    await Run.objects.filter(id=world.hoppers).aupdate(
        state="finished", finished_at=EARLIER + timedelta(hours=4)
    )
    seen = await people_live.client.runs_for(WALKER)
    assert seen == [
        RunListing(
            id=world.hoppers,
            state="finished",
            mode="full",
            app_name="Corner Shop",
            repository=SHOP,
            ref="",
            commit=SHOP_HEAD[::-1],
            started_by_login="hopper",
            created_at=(EARLIER + timedelta(hours=3)).isoformat(),
            finished_at=(EARLIER + timedelta(hours=4)).isoformat(),
            findings=0,
            testers=0,
        ),
        RunListing(
            id=world.walkers,
            state="queued",
            mode="full",
            app_name="Corner Shop",
            repository=SHOP,
            ref="trunk",
            commit=SHOP_HEAD,
            started_by_login="octocat",
            created_at=(EARLIER + timedelta(hours=1)).isoformat(),
            finished_at=None,
            findings=0,
            testers=0,
        ),
    ]
    everything = await people_live.client.runs_for(ROOT)
    assert [(line.id, line.started_by_login) for line in everything] == [
        (world.hoppers, "hopper"),
        (world.other, ""),  # its starter is unknown
        (world.walkers, "octocat"),
        (world.local, ""),  # nobody started it
    ]
    other = everything[1]
    assert (other.app_name, other.repository, other.ref, other.commit) == (
        "Other Shop",
        OTHER,
        "main",
        OTHER_HEAD,
    )


async def test_runs_for_lists_the_50_newest_the_person_may_see(
    people_live: Live, world: World
) -> None:
    newer = [
        await a_run(NOW + timedelta(minutes=n), repository=OTHER, commit=OTHER_HEAD)
        for n in range(51)
    ]
    seen = await people_live.client.runs_for(WALKER)
    assert [line.id for line in seen] == [world.hoppers, world.walkers]
    everything = await people_live.client.runs_for(ROOT)
    assert [line.id for line in everything] == list(reversed(newer))[:50]


async def test_a_local_run_is_listed_for_admins_only(people_live: Live, world: World) -> None:
    # Nothing GitHub says gives a person an empty repository name; if a row ever held one, it
    # would still not show them a local run.
    await Readable.objects.acreate(person_id=HOPPER, repository="")
    assert world.local not in [line.id for line in await people_live.client.runs_for(WALKER)]
    assert world.local not in [line.id for line in await people_live.client.runs_for(HOPPER)]
    assert world.local in [line.id for line in await people_live.client.runs_for(ROOT)]


async def test_the_days_runs_are_kept_are_the_ones_settings_holds(
    people_live: Live, world: World
) -> None:
    await InstanceSettings.objects.acreate(retention_days=23)
    assert await people_live.client.kept_days(WALKER) == 23


async def test_the_days_runs_are_kept_are_refused_to_a_person_without_access(
    people_live: Live, world: World
) -> None:
    await Person.objects.filter(github_id=WALKER).aupdate(allowed=False)
    for by in (WALKER, 4040):
        reply = await request(people_live.socket, "kept_days", by=by)
        assert reply == {"ok": False, "error": NO_ACCESS}


async def test_runs_for_a_person_without_access_is_refused(people_live: Live, world: World) -> None:
    await Person.objects.filter(github_id__in=[WALKER, ROOT]).aupdate(allowed=False)
    for by in (WALKER, ROOT, 4040):
        reply = await request(people_live.socket, "runs_for", by=by)
        assert reply == {"ok": False, "error": NO_ACCESS}
    with pytest.raises(OrchestratorRefused) as refused:
        await people_live.client.runs_for(WALKER)
    assert str(refused.value) == NO_ACCESS


async def test_a_stop_by_a_person_without_access_is_refused_and_stops_nothing(
    people_live: Live, world: World
) -> None:
    queue_up(people_live, world.walkers)
    await Person.objects.filter(github_id=WALKER).aupdate(allowed=False)
    reply = await request(people_live.socket, "stop", by=WALKER, run_id=world.walkers, within=None)
    assert reply == {"ok": False, "error": NO_ACCESS}
    assert (await row(world.walkers)).state == "queued"
    assert people_live.orchestrator.queue.place(world.walkers) == 1
    assert not await AuditEvent.objects.aexists()


async def test_the_starter_can_stop_their_run_and_it_is_audited(
    people_live: Live, world: World
) -> None:
    queue_up(people_live, world.hoppers, world.walkers)
    reply = await request(people_live.socket, "stop", by=WALKER, run_id=world.walkers, within=None)
    assert reply == {"ok": True, "result": {"run_id": world.walkers, "state": "cancelled"}}
    stopped = await row(world.walkers)
    assert (stopped.state, stopped.reason) == ("cancelled", CANCELLED)
    assert people_live.orchestrator.queue.place(world.walkers) is None
    assert people_live.orchestrator.queue.place(world.hoppers) == 1
    assert [
        (e.at, e.action, e.person_id, e.login, e.detail) async for e in AuditEvent.objects.all()
    ] == [
        (NOW, "run_stopped", WALKER, "octocat", f"{SHOP} at {SHOP_HEAD[:7]}, run {world.walkers}")
    ]


async def test_an_admin_can_stop_anyone_s_run(people_live: Live, world: World) -> None:
    queue_up(people_live, world.hoppers)
    await Run.objects.filter(id=world.local).aupdate(state="running")
    assert await people_live.client.stop(ROOT, world.hoppers, within=None) == "cancelled"
    # A run under way is asked to stop, which its `execute` records.
    assert await people_live.client.stop(ROOT, world.local, within=None) == "running"
    assert (await row(world.hoppers)).state == "cancelled"
    assert people_live.orchestrator.running() == [world.local]
    assert await audit_rows() == [
        ("run_stopped", ROOT, "root", f"{SHOP} at {SHOP_HEAD[::-1][:7]}, run {world.hoppers}"),
        ("run_stopped", ROOT, "root", f"Two Pages, run {world.local}"),
    ]


async def test_the_longest_stop_s_audit_detail_still_names_the_run(
    people_live: Live, world: World
) -> None:
    longest = "A" * MAX_NAME_LENGTH  # the longest name a manifest gives an app
    await Run.objects.filter(id=world.local).aupdate(state="running", app_name=longest)
    assert await people_live.client.stop(ROOT, world.local, within=None) == "running"
    [(_, _, _, detail)] = await audit_rows()
    assert len(detail) == audit_module.DETAIL_MOST
    assert detail == "A" * (audit_module.DETAIL_MOST - 37) + f"..., run {world.local}"


async def test_a_reader_who_did_not_start_the_run_cannot_stop_it(
    people_live: Live, world: World
) -> None:
    queue_up(people_live, world.hoppers)
    reply = await request(people_live.socket, "stop", by=WALKER, run_id=world.hoppers, within=None)
    assert reply == {"ok": False, "error": NOT_YOURS}
    assert (await row(world.hoppers)).state == "queued"
    assert people_live.orchestrator.queue.place(world.hoppers) == 1
    assert people_live.orchestrator.running() == []
    assert not await AuditEvent.objects.aexists()
    with pytest.raises(OrchestratorRefused) as refused:
        await people_live.client.stop(WALKER, world.hoppers, within=None)
    assert str(refused.value) == NOT_YOURS


async def test_a_run_the_person_cannot_see_is_no_such_run(people_live: Live, world: World) -> None:
    queue_up(people_live, world.other, world.local)
    nowhere = "r_" + "a" * 26
    for run in (world.other, world.local, nowhere):
        reply = await request(people_live.socket, "stop", by=WALKER, run_id=run, within=None)
        assert reply == {"ok": False, "error": NO_SUCH_RUN.format(run_id=run)}
    for run in (world.other, world.local):
        assert (await row(run)).state == "queued"
    assert people_live.orchestrator.queue.place(world.local) == 2
    assert people_live.orchestrator.running() == []
    assert not await AuditEvent.objects.aexists()


async def test_stopping_a_run_that_is_over_changes_nothing_and_is_not_audited(
    people_live: Live, world: World
) -> None:
    for state in ("finished", "failed", "cancelled"):
        await Run.objects.filter(id=world.walkers).aupdate(state=state, reason="as it was")
        assert await people_live.client.stop(WALKER, world.walkers, within=None) == state
        ended = await row(world.walkers)
        assert (ended.state, ended.reason) == (state, "as it was")
    assert people_live.orchestrator.running() == []
    assert not await AuditEvent.objects.aexists()


async def test_a_run_swept_as_it_is_stopped_is_no_such_run(
    people_live: Live, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await Run.objects.filter(id=world.walkers).aupdate(state="finished")

    def swept(run_id: str) -> str:
        raise Run.DoesNotExist

    monkeypatch.setattr(server, "_state_of", swept)
    reply = await request(people_live.socket, "stop", by=WALKER, run_id=world.walkers, within=None)
    assert reply == {"ok": False, "error": NO_SUCH_RUN.format(run_id=world.walkers)}
    assert not await AuditEvent.objects.aexists()


def test_the_refusals_say_what_the_copy_says() -> None:
    assert NO_ACCESS == "You no longer have access to Footfall. Sign in again."
    assert NO_SUCH_RUN.format(run_id="r_x") == "There is no run r_x."
    assert NOT_YOURS == "Only the person who started this run, or an admin, can stop it."
    assert NO_SUCH_SCREENSHOT.format(run_id="r_x") == "Run r_x has no such screenshot."


async def test_repository_names_match_whatever_their_case(people_live: Live, world: World) -> None:
    # GitHub's owner and repository names ignore case, and a run keeps the name as it was
    # typed, so either side may differ from the other.
    casual, nearby = 12, 13
    for github_id, login in ((casual, "casual"), (nearby, "nearby")):
        await Person.objects.acreate(github_id=github_id, login=login, allowed=True, checked_at=NOW)
    await Readable.objects.acreate(person_id=casual, repository="negroni-venture-studios/shop")
    await Readable.objects.acreate(person_id=casual, repository="NEGRONI-VENTURE-STUDIOS/OTHER")
    await Readable.objects.acreate(person_id=nearby, repository="negroni-venture-studios/shopfront")
    typed = await a_run(
        NOW, started_by=casual, repository="Negroni-Venture-Studios/Shop", commit=SHOP_HEAD
    )
    queue_up(people_live, typed)
    seen = [line.id for line in await people_live.client.runs_for(casual)]
    assert seen == [typed, world.hoppers, world.other, world.walkers]
    assert typed in [line.id for line in await people_live.client.runs_for(WALKER)]
    assert await people_live.client.runs_for(nearby) == []
    reply = await request(people_live.socket, "stop", by=nearby, run_id=typed, within=None)
    assert reply == {"ok": False, "error": NO_SUCH_RUN.format(run_id=typed)}
    assert (await row(typed)).state == "queued"
    assert await people_live.client.stop(casual, typed, within=None) == "cancelled"
    assert await audit_rows() == [
        (
            "run_stopped",
            casual,
            "casual",
            f"Negroni-Venture-Studios/Shop at {SHOP_HEAD[:7]}, run {typed}",
        )
    ]


@pytest.mark.parametrize("ended", ["finished", "failed"])
async def test_a_run_that_ends_on_its_own_as_it_is_stopped_is_not_audited(
    people_live: Live, world: World, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    await Run.objects.filter(id=world.walkers).aupdate(state="running")
    read = server._stoppable

    def then_ends(by: int, run_id: str, within: list[str] | None) -> tuple[Person, Run]:
        # The run ends after `stop` read it as running and before the cancel reached it.
        found = read(by, run_id, within)
        Run.objects.filter(id=run_id).update(state=ended)
        return found

    monkeypatch.setattr(server, "_stoppable", then_ends)
    assert await people_live.client.stop(WALKER, world.walkers, within=None) == ended
    assert people_live.orchestrator.running() == []
    assert not await AuditEvent.objects.aexists()


@pytest.mark.parametrize("ended", ["finished", "failed"])
async def test_a_run_that_ends_as_the_cancel_asks_it_to_stop_is_not_audited(
    people_live: Live, world: World, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    await Run.objects.filter(id=world.walkers).aupdate(state="running")
    read = server._state_of
    reads: list[str] = []

    def then_ends(run_id: str) -> str:
        # The cancel reads the run as running, and it ends before the cancel reads it again.
        state = read(run_id)
        if not reads:
            Run.objects.filter(id=run_id).update(state=ended)
        reads.append(state)
        return state

    monkeypatch.setattr(server, "_state_of", then_ends)
    assert await people_live.client.stop(WALKER, world.walkers, within=None) == ended
    assert reads == ["running", ended]
    assert people_live.orchestrator.running() == []
    assert not await AuditEvent.objects.aexists()


async def test_only_the_stop_that_asks_a_run_to_stop_is_audited(
    people_live: Live, world: World
) -> None:
    queue_up(people_live, world.hoppers)
    await Run.objects.filter(id__in=[world.walkers, world.local]).aupdate(state="running")
    assert await people_live.client.stop(ROOT, world.hoppers, within=None) == "cancelled"
    assert await people_live.client.stop(ROOT, world.hoppers, within=None) == "cancelled"
    assert await people_live.client.stop(WALKER, world.walkers, within=None) == "running"
    assert await people_live.client.stop(WALKER, world.walkers, within=None) == "running"
    assert await people_live.client.stop(ROOT, world.walkers, within=None) == "running"
    # Presses at the same moment ask once between them.
    pressed = await asyncio.gather(
        *(people_live.client.stop(ROOT, world.local, within=None) for _ in range(3))
    )
    assert pressed == ["running", "running", "running"]
    assert sorted(people_live.orchestrator.running()) == sorted([world.walkers, world.local])
    assert await audit_rows() == [
        ("run_stopped", ROOT, "root", f"{SHOP} at {SHOP_HEAD[::-1][:7]}, run {world.hoppers}"),
        ("run_stopped", WALKER, "octocat", f"{SHOP} at {SHOP_HEAD[:7]}, run {world.walkers}"),
        ("run_stopped", ROOT, "root", f"Two Pages, run {world.local}"),
    ]


# ---------------------------------------------------------------- A run's page


async def test_run_page_is_no_such_run_for_a_run_the_person_cannot_see(
    people_live: Live, world: World
) -> None:
    nowhere = "r_" + "a" * 26
    for run in (world.other, world.local, nowhere):
        reply = await request(people_live.socket, "run_page", by=WALKER, run_id=run, within=None)
        assert reply == {"ok": False, "error": NO_SUCH_RUN.format(run_id=run)}
    with pytest.raises(OrchestratorRefused) as refused:
        await people_live.client.run_page(WALKER, world.local, within=None)
    assert str(refused.value) == NO_SUCH_RUN.format(run_id=world.local)
    for run in (world.other, world.local):
        assert (await people_live.client.run_page(ROOT, run, within=None)).run.id == run


async def test_run_page_for_a_person_without_access_is_refused(
    people_live: Live, world: World
) -> None:
    await Person.objects.filter(github_id=WALKER).aupdate(allowed=False)
    for by in (WALKER, 4040):
        reply = await request(
            people_live.socket, "run_page", by=by, run_id=world.walkers, within=None
        )
        assert reply == {"ok": False, "error": NO_ACCESS}


async def test_may_stop_is_true_only_for_the_starter_or_an_admin_while_the_run_is_not_over(
    people_live: Live, world: World
) -> None:
    async def who_may_stop() -> list[bool]:
        return [
            (await people_live.client.run_page(by, world.walkers, within=None)).run.may_stop
            for by in (WALKER, ROOT, HOPPER)
        ]

    for state in ("queued", "preparing", "checking", "running", "merging"):
        await Run.objects.filter(id=world.walkers).aupdate(state=state)
        assert await who_may_stop() == [True, True, False]
    for state in ("finished", "failed", "cancelled"):
        await Run.objects.filter(id=world.walkers).aupdate(state=state)
        assert await who_may_stop() == [False, False, False]


async def test_a_run_asked_to_stop_is_stopping_until_it_ends(
    people_live: Live, world: World
) -> None:
    await Run.objects.filter(id=world.walkers).aupdate(state="running")
    before = (await people_live.client.run_page(WALKER, world.walkers, within=None)).run
    assert (before.stopping, before.may_stop) == (False, True)
    assert await people_live.client.stop(WALKER, world.walkers, within=None) == "running"
    for by in (WALKER, ROOT, HOPPER):
        after = (await people_live.client.run_page(by, world.walkers, within=None)).run
        assert (after.state, after.stopping, after.may_stop) == ("running", True, False)
    reply = await request(
        people_live.socket, "run_page", by=WALKER, run_id=world.walkers, within=None
    )
    assert reply["result"]["run"]["stopping"] is True
    # Another run under way is not stopping.
    await Run.objects.filter(id=world.hoppers).aupdate(state="running")
    other = (await people_live.client.run_page(ROOT, world.hoppers, within=None)).run
    assert (other.stopping, other.may_stop) == (False, True)
    await Run.objects.filter(id=world.walkers).aupdate(state="cancelled")
    ended = (await people_live.client.run_page(WALKER, world.walkers, within=None)).run
    assert (ended.stopping, ended.may_stop) == (False, False)


async def test_a_queued_run_is_never_stopping(people_live: Live, world: World) -> None:
    queue_up(people_live, world.walkers)
    queued = (await people_live.client.run_page(WALKER, world.walkers, within=None)).run
    assert (queued.state, queued.stopping, queued.may_stop) == ("queued", False, True)
    assert await people_live.client.stop(WALKER, world.walkers, within=None) == "cancelled"
    cancelled = (await people_live.client.run_page(WALKER, world.walkers, within=None)).run
    assert (cancelled.state, cancelled.stopping, cancelled.may_stop) == ("cancelled", False, False)


async def test_a_queued_run_gives_its_place(people_live: Live, world: World) -> None:
    queue_up(people_live, world.hoppers, world.walkers)

    async def place(run: str) -> int | None:
        return (await people_live.client.run_page(WALKER, run, within=None)).run.place

    assert (await place(world.hoppers), await place(world.walkers)) == (1, 2)
    await people_live.orchestrator.cancel(world.hoppers)
    assert (await place(world.hoppers), await place(world.walkers)) == (None, 1)


async def test_a_quick_run_has_no_testers(people_live: Live, world: World) -> None:
    quick = await a_run(
        NOW,
        mode="quick",
        state="finished",
        persona_ids=["less-motion"],
        started_by=WALKER,
        repository=SHOP,
        commit=SHOP_HEAD,
    )
    await Finding.objects.acreate(
        run_id=quick,
        source="scripted",
        device="iPhone 13",
        title="Text too small to read",
        severity="minor",
        page="/basket",
        steps=["Opened /basket"],
        expected="Text of at least 12 pixels.",
        actual="Text of 9 pixels.",
        screenshots=["scripted/screenshots/01.jpg"],
        order=0,
    )
    page = await people_live.client.run_page(WALKER, quick, within=None)
    assert (page.run.mode, page.testers, page.done, page.groups) == ("quick", [], 0, [])
    assert page.ungrouped == [
        FindingView(
            tester="Scripted checks",
            source="scripted",
            title="Text too small to read",
            severity="minor",
            page="/basket",
            steps=["Opened /basket"],
            expected="Text of at least 12 pixels.",
            actual="Text of 9 pixels.",
            screenshots=["scripted/screenshots/01.jpg"],
        )
    ]


async def test_the_client_reads_every_part_of_a_run_s_page(people_live: Live, world: World) -> None:
    started = EARLIER + timedelta(hours=1, minutes=2)
    await Run.objects.filter(id=world.walkers).aupdate(
        state="running", started_at=started, persona_ids=["less-motion"], max_actions=17
    )
    tester = await RunPersona.objects.acreate(
        run_id=world.walkers, persona="less-motion", device="iPhone 13", status="running"
    )
    for number in (1, 2):
        await Step.objects.acreate(
            persona=tester,
            number=number,
            tool="click",
            input={},
            path_before="/",
            path_after="/checkout",
            screenshot_before=f"less-motion/screenshots/{number:02}.jpg",
        )
    group = await FindingGroup.objects.acreate(
        run_id=world.walkers, title="Pay hidden by the keyboard", kind="bug", severity="major"
    )
    for order, (source, grouped) in enumerate((("less-motion", group), ("scripted", None))):
        await Finding.objects.acreate(
            run_id=world.walkers,
            source=source,
            device="iPhone 13",
            title=f"Seen by {source}",
            severity="major",
            page="/checkout",
            steps=["Opened /checkout", "Pressed Pay"],
            expected="Pay is in view.",
            actual="Pay is under the keyboard.",
            screenshots=[f"{source}/screenshots/0{order + 3}.jpg"],
            group=grouped,
            order=order,
        )
    await Charge.objects.acreate(
        run_id=world.walkers,
        spender="less-motion",
        model=DEFAULT_MODEL,
        usd=Decimal("0.4375"),
        input_tokens=1000,
        output_tokens=100,
        cache_read_tokens=0,
        cache_write_tokens=0,
        at=started,
    )

    def seen(source: str, tester: str, screenshot: str) -> FindingView:
        return FindingView(
            tester=tester,
            source=source,
            title=f"Seen by {source}",
            severity="major",
            page="/checkout",
            steps=["Opened /checkout", "Pressed Pay"],
            expected="Pay is in view.",
            actual="Pay is under the keyboard.",
            screenshots=[f"{source}/screenshots/{screenshot}.jpg"],
        )

    assert await people_live.client.run_page(WALKER, world.walkers, within=None) == RunPage(
        run=RunSummary(
            id=world.walkers,
            state="running",
            reason="",
            mode="full",
            app_name="Corner Shop",
            repository=SHOP,
            ref="trunk",
            commit=SHOP_HEAD,
            started_by_login="octocat",
            created_at=(EARLIER + timedelta(hours=1)).isoformat(),
            started_at=started.isoformat(),
            finished_at=None,
            place=None,
            cost_usd=0.4375,
            merge_status="not run",
            may_stop=True,
            stopping=False,
            max_actions=17,
        ),
        testers=[PersonaLine("less-motion", "iPhone 13, French, light", "running", 2, 1)],
        done=0,
        groups=[
            GroupView(
                title="Pay hidden by the keyboard",
                kind="bug",
                severity="major",
                pages=["/checkout"],
                findings=[seen("less-motion", "iPhone 13, French, light", "03")],
            )
        ],
        ungrouped=[seen("scripted", "Scripted checks", "04")],
        note=OBSERVATIONS,
    )


async def test_the_personas_are_read_before_the_run_s_snapshot(
    people_live: Live, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    in_transaction: list[bool] = []

    def reading(*args: Any, **kwargs: Any) -> dict[str, Persona]:
        in_transaction.append(connection.in_atomic_block)
        return load_personas(*args, **kwargs)

    monkeypatch.setattr(server, "load_personas", reading)
    await people_live.client.run_page(WALKER, world.walkers, within=None)
    assert in_transaction == [False]


async def test_the_client_reads_the_hosts_a_run_saved(people_live: Live, world: World) -> None:
    # A redacted name is no host name, and the client takes it as it was saved.
    await Run.objects.filter(id=world.walkers).aupdate(
        state="finished",
        hosts={
            "reached": ["tile.openstreetmap.org", "api.stripe.com"],
            "refused": ["[password].example.org"],
            "more_refused": 5,
        },
    )
    await Run.objects.filter(id=world.hoppers).aupdate(state="failed")
    walkers = await people_live.client.run_page(WALKER, world.walkers, within=None)
    assert walkers.hosts == HostsView(
        reached=["tile.openstreetmap.org", "api.stripe.com"],
        refused=["[password].example.org"],
        more_refused=5,
    )
    reply = await request(
        people_live.socket, "run_page", by=WALKER, run_id=world.hoppers, within=None
    )
    assert reply["result"]["hosts"] is None
    assert (await people_live.client.run_page(WALKER, world.hoppers, within=None)).hosts is None


GARBLED_HOSTS = [
    "tile.openstreetmap.org",
    ["tile.openstreetmap.org"],
    {"reached": "tile.openstreetmap.org", "refused": [], "more_refused": 0},
    {"reached": [], "refused": [3], "more_refused": 0},
    {"reached": [], "refused": None, "more_refused": 0},
    {"refused": [], "more_refused": 0},
    {"reached": [], "refused": []},
    {"reached": [], "refused": [], "more_refused": -1},
    {"reached": [], "refused": [], "more_refused": True},
    {"reached": [], "refused": [], "more_refused": 2.5},
    {"reached": [], "refused": [], "more_refused": "3"},
]


async def test_the_client_refuses_a_page_whose_hosts_it_does_not_understand(
    people_live: Live, world: World
) -> None:
    """Each reply is the orchestrator's own for the run, with only its hosts changed."""
    real = await request(
        people_live.socket, "run_page", by=WALKER, run_id=world.walkers, within=None
    )
    sent: list[object] = []

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readline()
        result = real["result"] | {"hosts": sent[-1]}
        writer.write(json.dumps({"ok": True, "result": result}).encode() + b"\n")
        await writer.drain()
        writer.close()

    with tempfile.TemporaryDirectory(prefix="ff") as directory:
        path = Path(directory) / "o.sock"
        listening = await asyncio.start_unix_server(answer, str(path))
        async with listening:
            client = OrchestratorClient(path)
            sent.append({"reached": ["a.example"], "refused": [], "more_refused": 0})
            assert (await client.run_page(WALKER, world.walkers, within=None)).hosts == HostsView(
                ["a.example"], [], 0
            )
            for garbled in GARBLED_HOSTS:
                sent.append(garbled)
                with pytest.raises(OrchestratorError, match="reply") as caught:
                    await client.run_page(WALKER, world.walkers, within=None)
                assert type(caught.value) is OrchestratorError, garbled


# ---------------------------------------------------------------- A run's screenshots

SHOT = "walker/screenshots/03.jpg"
SHOP_03 = b"\xff\xd8shop-03"
PATH_RULE = (
    "path must be a path to a .jpg in the run's folder, of letters, digits, - . _ and /, "
    "up to 255 of them"
)


async def a_screenshot(results: Path, run: str, path: str = SHOT, data: bytes = SHOP_03) -> None:
    """Save `data` at `path` in the run's folder, and list it in a finding of the run."""
    file = results / run / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)
    await Finding.objects.acreate(
        run_id=run,
        source="walker",
        device="iPhone 13",
        title="Pay is hidden",
        severity="major",
        page="/checkout",
        steps=["Opened /checkout"],
        expected="Pay is in view.",
        actual="Pay is under the keyboard.",
        screenshots=[path],
        order=0,
    )


async def test_a_screenshot_goes_to_a_reader_of_its_repository(
    people_live: Live, world: World, results: Path
) -> None:
    await a_screenshot(results, world.hoppers)  # HOPPER's run, of SHOP, which WALKER reads
    assert await people_live.client.screenshot(WALKER, world.hoppers, SHOT, within=None) == SHOP_03
    unlisted = "walker/screenshots/04.jpg"
    (results / world.hoppers / unlisted).write_bytes(b"\xff\xd8shop-04")
    reply = await request(
        people_live.socket,
        "screenshot",
        by=WALKER,
        run_id=world.hoppers,
        path=unlisted,
        within=None,
    )
    assert reply == {"ok": False, "error": NO_SUCH_SCREENSHOT.format(run_id=world.hoppers)}
    with pytest.raises(OrchestratorRefused) as refused:
        await people_live.client.screenshot(WALKER, world.hoppers, unlisted, within=None)
    assert str(refused.value) == NO_SUCH_SCREENSHOT.format(run_id=world.hoppers)


async def test_a_listed_screenshot_that_is_not_on_disk_is_no_such_screenshot(
    people_live: Live, world: World, results: Path
) -> None:
    await a_screenshot(results, world.hoppers)
    (results / world.hoppers / SHOT).unlink()
    reply = await request(
        people_live.socket, "screenshot", by=WALKER, run_id=world.hoppers, path=SHOT, within=None
    )
    assert reply == {"ok": False, "error": NO_SUCH_SCREENSHOT.format(run_id=world.hoppers)}


async def test_a_screenshot_is_read_off_the_database_s_thread(
    people_live: Live, world: World, results: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Up to 4 MiB of file and its base64 must not hold up the one thread that every run's
    saves use."""
    threads: dict[str, int] = {}

    def listing(run: Run, path: str) -> None:
        threads["listed"] = threading.get_ident()
        check_listed(run, path)

    def reading(folder: Path, path: str) -> bytes:
        threads["read"] = threading.get_ident()
        return read_screenshot(folder, path)

    monkeypatch.setattr(server, "check_listed", listing)
    monkeypatch.setattr(server, "read_screenshot", reading)
    await a_screenshot(results, world.hoppers)
    assert await people_live.client.screenshot(WALKER, world.hoppers, SHOT, within=None) == SHOP_03
    assert threads.keys() == {"listed", "read"}
    assert threads["read"] != threads["listed"]


async def test_a_screenshot_of_a_run_the_person_cannot_see_is_no_such_run(
    people_live: Live, world: World, results: Path
) -> None:
    nowhere = "r_" + "a" * 26
    for run in (world.other, world.local):
        await a_screenshot(results, run)
    for run in (world.other, world.local, nowhere):
        reply = await request(
            people_live.socket, "screenshot", by=WALKER, run_id=run, path=SHOT, within=None
        )
        assert reply == {"ok": False, "error": NO_SUCH_RUN.format(run_id=run)}
    for run in (world.other, world.local):
        assert await people_live.client.screenshot(ROOT, run, SHOT, within=None) == SHOP_03
    await Person.objects.filter(github_id=ROOT).aupdate(allowed=False)
    reply = await request(
        people_live.socket, "screenshot", by=ROOT, run_id=world.other, path=SHOT, within=None
    )
    assert reply == {"ok": False, "error": NO_ACCESS}


@pytest.mark.parametrize(
    "path",
    [
        "walker/screenshots/03.png",
        "walker/screenshots/03.jpg.png",
        "walker/screenshots/03.jpg\n",
        "/etc/x.jpg",
        "../other/x.jpg",
        "walker/../../x.jpg",
        "./walker/03.jpg",
        "walker/./03.jpg",
        "walker/../walker/03.jpg",
        "walker//03.jpg",
        "walker/screenshots/03 4.jpg",
        "walker\\screenshots\\03.jpg",
        "",
        "a" * 252 + ".jpg",  # 256 characters
        3,
        None,
    ],
)
async def test_a_path_that_is_not_a_jpg_fails_the_field_rule(
    people_live: Live, world: World, path: object
) -> None:
    reply = await request(
        people_live.socket, "screenshot", by=WALKER, run_id=world.walkers, path=path, within=None
    )
    assert reply == {"ok": False, "error": PATH_RULE}


@pytest.mark.parametrize(
    "path",
    ["a" * 251 + ".jpg", ".walker/..screenshots/...jpg"],
    ids=["255-characters", "names-that-begin-with-dots"],
)
async def test_a_path_at_the_edge_of_the_field_rule_passes_it(
    people_live: Live, world: World, path: str
) -> None:
    reply = await request(
        people_live.socket, "screenshot", by=WALKER, run_id=world.walkers, path=path, within=None
    )
    assert reply == {"ok": False, "error": NO_SUCH_SCREENSHOT.format(run_id=world.walkers)}


async def test_the_client_refuses_a_screenshot_that_is_not_base64() -> None:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readline()
        writer.write(b'{"ok": true, "result": {"jpeg": "not base64!"}}\n')
        await writer.drain()
        writer.close()

    with tempfile.TemporaryDirectory(prefix="ff") as directory:
        path = Path(directory) / "o.sock"
        listening = await asyncio.start_unix_server(answer, str(path))
        async with listening:
            with pytest.raises(OrchestratorError, match="reply"):
                await OrchestratorClient(path).screenshot(WALKER, run_id(25), SHOT, within=None)


# ---------------------------------------------------------------- agent tokens

A_DIGEST = "0123456789abcdef" * 4


@pytest.mark.parametrize("by", [3, 4], ids=["no longer allowed", "unknown"])
@pytest.mark.parametrize(
    ("op", "fields"),
    [
        ("tokens", {}),
        (
            "make_token",
            {
                "name": "ci-checks",
                "scope": "runs",
                "repositories": [],
                "expires": "30",
                "allowance": "",
                "digest": A_DIGEST,
            },
        ),
        ("revoke_token", {"token": 1}),
    ],
)
async def test_token_operations_refuse_someone_not_allowed(
    admin_live: Live, op: str, fields: dict[str, Any], by: int
) -> None:
    await AgentToken.objects.acreate(
        person_id=3, name="old", digest="f" * 64, scope="read", made_at=NOW
    )
    assert await request(admin_live.socket, op, by=by, **fields) == {
        "ok": False,
        "error": NO_ACCESS,
    }
    assert await AgentToken.objects.acount() == 1
    assert not await AuditEvent.objects.aexists()


async def test_a_token_round_trips_through_the_client(workspaces: Path) -> None:
    await an_admin_and_others()
    await Readable.objects.acreate(person_id=2, repository="acme/shop")
    await Readable.objects.acreate(person_id=2, repository="acme/blog")
    await InstanceSettings.objects.acreate(id=1, run_ceiling_usd=Decimal("8.75"))
    callers = {os.getuid(): WEB_OPERATIONS}
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, callers=callers, clock=lambda: NOW
    ) as live:
        made = await live.client.make_token(
            2,
            name="ci-checks",
            scope="runs",
            repositories=["acme/shop"],
            expires="30",
            allowance="6.25",
            digest=A_DIGEST,
        )
        row = TokenRow(
            id=made,
            name="ci-checks",
            scope="runs",
            repositories=("acme/shop",),
            allowance_usd="6.25",
            expires_at=(NOW + timedelta(days=30)).isoformat(),
            last_used_at=None,
        )
        assert await live.client.tokens(2) == TokensView((row,), "8.75", "5.00")
        assert await live.client.agent_token(A_DIGEST) == TokenHolder(
            person=2,
            login="octocat",
            scope="runs",
            limited=True,
            repositories=("acme/shop",),
            allowance_usd="6.25",
            name="ci-checks",
        )
        cannot = r"^You cannot read acme/secret on GitHub\.$"
        with pytest.raises(OrchestratorRefused, match=cannot):
            await live.client.make_token(
                2,
                name="other",
                scope="runs",
                repositories=["acme/secret"],
                expires="30",
                allowance="",
                digest="e" * 64,
            )
        with pytest.raises(OrchestratorRefused, match=r"^There is no such token\.$"):
            await live.client.revoke_token(1, made)
        await live.client.revoke_token(2, made)
        assert await live.client.tokens(2) == TokensView((), "8.75", "5.00")
        with pytest.raises(OrchestratorRefused, match=r"^That token is not valid\.$"):
            await live.client.agent_token(A_DIGEST)
    assert await audit_rows() == [
        ("token_made", 2, "octocat", "ci-checks, start and read runs"),
        ("token_revoked", 2, "octocat", "ci-checks"),
    ]


async def test_tokens_offers_the_default_and_the_cap_from_settings(workspaces: Path) -> None:
    await an_admin_and_others()
    await InstanceSettings.objects.acreate(
        id=1, default_allowance_usd=Decimal("3.25"), allowance_cap_usd=Decimal("7.50")
    )
    callers = {os.getuid(): WEB_OPERATIONS}
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, callers=callers, clock=lambda: NOW
    ) as live:
        assert await live.client.tokens(2) == TokensView((), "7.50", "3.25")
        await InstanceSettings.objects.filter(pk=1).aupdate(allowance_cap_usd=Decimal("2.10"))
        assert await live.client.tokens(2) == TokensView((), "2.10", "2.10")


async def test_make_token_refuses_an_allowance_above_the_cap_from_settings(
    workspaces: Path,
) -> None:
    await an_admin_and_others()
    await InstanceSettings.objects.acreate(id=1, allowance_cap_usd=Decimal("7.50"))
    callers = {os.getuid(): WEB_OPERATIONS}
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, callers=callers, clock=lambda: NOW
    ) as live:
        refusal = (
            r"^The allowance must be dollars from 0 to 7\.50, with at most two decimal "
            r"places, not '7\.51'\.$"
        )
        with pytest.raises(OrchestratorRefused, match=refusal):
            await live.client.make_token(
                2,
                name="over",
                scope="runs",
                repositories=[],
                expires="30",
                allowance="7.51",
                digest=A_DIGEST,
            )
        await live.client.make_token(
            2,
            name="at-the-cap",
            scope="runs",
            repositories=[],
            expires="30",
            allowance="7.50",
            digest="e" * 64,
        )
        [row] = (await live.client.tokens(2)).tokens
        assert row.allowance_usd == "7.50"


@pytest.mark.parametrize("by", [3, 4], ids=["no longer allowed", "unknown"])
async def test_approve_client_refuses_a_refused_person(admin_live: Live, by: int) -> None:
    reply = await request(
        admin_live.socket,
        "approve_client",
        by=by,
        client="Claude",
        returns_to="claude.ai",
        scope="runs",
        repositories=[],
        allowance="",
    )
    assert reply == {"ok": False, "error": NO_ACCESS}
    assert not await AuditEvent.objects.aexists()


async def test_approve_client_uses_the_cap_and_default_from_settings(workspaces: Path) -> None:
    await an_admin_and_others()
    await Readable.objects.acreate(person_id=2, repository="acme/shop")
    await InstanceSettings.objects.acreate(
        id=1, default_allowance_usd=Decimal("3.25"), allowance_cap_usd=Decimal("7.50")
    )
    callers = {os.getuid(): WEB_OPERATIONS}
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, callers=callers, clock=lambda: NOW
    ) as live:
        approved = await live.client.approve_client(
            2,
            client="Claude",
            returns_to="claude.ai",
            scope="runs",
            repositories=["ACME/shop"],
            allowance="",
        )
        assert approved == ClientApproved("runs", ("acme/shop",), "3.25")
        with pytest.raises(OrchestratorRefused, match=r"from 0 to 7\.50"):
            await live.client.approve_client(
                2,
                client="Claude",
                returns_to="claude.ai",
                scope="runs",
                repositories=[],
                allowance="7.51",
            )
    assert await audit_rows() == [
        ("client_approved", 2, "octocat", "Claude, returning to claude.ai, start and read runs")
    ]


@pytest.mark.parametrize(
    ("op", "fields", "rule"),
    [
        (
            "approve_client",
            {"client": "C" * 65},
            "client must be 1 to 64 printable characters naming the client",
        ),
        (
            "approve_client",
            {"client": ""},
            "client must be 1 to 64 printable characters naming the client",
        ),
        (
            "approve_client",
            {"returns_to": "h" * 254},
            "returns_to must be 1 to 253 printable characters naming where the client returns",
        ),
        ("oauth_person", {"id": "2"}, "id must be a whole number from 1 to 9223372036854775807"),
    ],
)
async def test_the_two_operations_check_their_fields(
    admin_live: Live, op: str, fields: dict[str, Any], rule: str
) -> None:
    whole: dict[str, Any] = (
        {
            "by": 2,
            "client": "Claude",
            "returns_to": "claude.ai",
            "scope": "runs",
            "repositories": [],
            "allowance": "",
        }
        if op == "approve_client"
        else {"id": 2}
    )
    reply = await request(admin_live.socket, op, **{**whole, **fields})
    assert reply == {"ok": False, "error": rule}


async def test_a_missing_id_is_refused(admin_live: Live) -> None:
    assert await request(admin_live.socket, "oauth_person") == {
        "ok": False,
        "error": "missing field: id",
    }


async def test_oauth_person_reaches_the_client_as_a_person_access(
    workspaces: Path, tmp_path: Path
) -> None:
    await Person.objects.acreate(
        github_id=2,
        login="octocat",
        allowed=True,
        checked_at=NOW,
        oauth_void_before=NOW - timedelta(hours=1),
    )
    await Readable.objects.acreate(person_id=2, repository="acme/shop")
    callers = {os.getuid(): WEB_OPERATIONS}
    with github_fake() as fake:
        accounts = Accounts(client_for(fake), tmp_path / "keys", clock=lambda: NOW)
        async with serving(
            workspaces,
            FakeExecute(),
            serve_queue=False,
            callers=callers,
            accounts=accounts,
            clock=lambda: NOW,
        ) as live:
            access = await live.client.oauth_person(2)
    assert access == PersonAccess(
        2,
        "octocat",
        True,
        False,
        NOW.isoformat(),
        ["acme/shop"],
        void_before=(NOW - timedelta(hours=1)).isoformat(),
    )
    assert (await Person.objects.aget(github_id=2)).oauth_used_at == NOW


async def test_oauth_person_answers_the_allowed_clients(workspaces: Path, tmp_path: Path) -> None:
    await Person.objects.acreate(github_id=2, login="octocat", allowed=True, checked_at=NOW)
    await InstanceSettings.objects.acreate(id=1, allowed_clients=["claude.ai", "zed.example"])
    callers = {os.getuid(): WEB_OPERATIONS}
    with github_fake() as fake:
        accounts = Accounts(client_for(fake), tmp_path / "keys", clock=lambda: NOW)
        async with serving(
            workspaces,
            FakeExecute(),
            serve_queue=False,
            callers=callers,
            accounts=accounts,
            clock=lambda: NOW,
        ) as live:
            access = await live.client.oauth_person(2)
    assert access.allowed_clients == ("claude.ai", "zed.example")


async def test_allowed_clients_answers_what_settings_lists(admin_live: Live) -> None:
    assert await admin_live.client.allowed_clients() == ()
    await InstanceSettings.objects.acreate(id=1, allowed_clients=["claude.ai", "zed.example"])
    assert await admin_live.client.allowed_clients() == ("claude.ai", "zed.example")
    assert await request(admin_live.socket, "allowed_clients") == {
        "ok": True,
        "result": {"hosts": ["claude.ai", "zed.example"]},
    }


async def test_settings_shows_the_allowed_clients_one_on_each_line(admin_live: Live) -> None:
    reply = await request(admin_live.socket, "settings", by=1)
    assert reply["result"]["values"]["allowed_clients"] == {
        "value": "",
        "set": "",
        "source": "default",
    }
    await InstanceSettings.objects.acreate(id=1, allowed_clients=["claude.ai", "zed.example"])
    reply = await request(admin_live.socket, "settings", by=1)
    assert reply["result"]["values"]["allowed_clients"] == {
        "value": "claude.ai\nzed.example",
        "set": "claude.ai\nzed.example",
        "source": "settings",
    }


async def test_settings_lists_the_two_allowances(admin_live: Live) -> None:
    await InstanceSettings.objects.acreate(id=1, default_allowance_usd=Decimal("3.25"))
    reply = await request(admin_live.socket, "settings", by=1)
    values = reply["result"]["values"]
    assert values["default_allowance_usd"] == {"value": "3.25", "set": "3.25", "source": "settings"}
    assert values["allowance_cap_usd"] == {"value": "12.00", "set": "", "source": "default"}


async def test_no_value_or_digest_reaches_the_orchestrators_log(
    workspaces: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await an_admin_and_others()
    value = new_value()
    hashed = digest(value)
    callers = {os.getuid(): WEB_OPERATIONS}
    with caplog.at_level(logging.DEBUG):
        async with serving(
            workspaces, FakeExecute(), serve_queue=False, callers=callers, clock=lambda: NOW
        ) as live:
            made = await live.client.make_token(
                2,
                name="ci-checks",
                scope="runs",
                repositories=[],
                expires="30",
                allowance="",
                digest=hashed,
            )
            await live.client.agent_token(hashed)
            for refused in (digest(new_value()), hashed.upper()):
                with pytest.raises(OrchestratorRefused):
                    await live.client.agent_token(refused)
            await live.client.revoke_token(2, made)
            with pytest.raises(OrchestratorRefused):
                await live.client.agent_token(hashed)
            server.LOG.debug("a line the capture must see")
    assert "a line the capture must see" in caplog.text
    for secret in (value, hashed, hashed.upper()):
        assert secret not in caplog.text


@pytest.mark.parametrize("bad", ["ABC", "A" * 64, "a" * 63, 7])
async def test_a_digest_must_be_64_hex_characters(admin_live: Live, bad: object) -> None:
    rule = "digest must be a SHA-256 digest, 64 lower-case hexadecimal digits"
    made = await request(
        admin_live.socket,
        "make_token",
        by=2,
        name="ci-checks",
        scope="runs",
        repositories=[],
        expires="30",
        allowance="",
        digest=bad,
    )
    assert made == {"ok": False, "error": rule}
    assert await request(admin_live.socket, "agent_token", digest=bad) == {
        "ok": False,
        "error": rule,
    }
    assert not await AgentToken.objects.aexists()


@pytest.mark.parametrize(
    "repositories",
    [["not a repository"], "acme/shop", [7], ["acme/shop"] * 101],
    ids=["not owner/name", "not a list", "not a string", "too many"],
)
async def test_the_repositories_must_be_a_short_list_of_owner_and_name(
    admin_live: Live, repositories: object
) -> None:
    made = await request(
        admin_live.socket,
        "make_token",
        by=2,
        name="ci-checks",
        scope="runs",
        repositories=repositories,
        expires="30",
        allowance="",
        digest=A_DIGEST,
    )
    assert made == {
        "ok": False,
        "error": "repositories must be a list of at most 100 repositories, each as owner/name",
    }


# ---------------------------------------------------------------- the operations for the tools

READABLE = (
    "Negroni-Venture-Studios/shop",
    "Negroni-Venture-Studios/Blog",
    "Negroni-Venture-Studios/api",
)
BLOG_HEAD_FILE = "footfall.toml"


async def readers(names: tuple[str, ...] = READABLE, by: int = WALKER) -> None:
    for name in names:
        await Readable.objects.acreate(person_id=by, repository=name)


async def test_a_run_outside_within_is_no_such_run(people_live: Live, world: World) -> None:
    outside = ["Negroni-Venture-Studios/other"]
    inside = [SHOP.upper()]
    client = people_live.client
    calls: dict[str, Callable[..., Any]] = {
        "run_page": lambda within: client.run_page(ROOT, world.walkers, within=within),
        "stop": lambda within: client.stop(ROOT, world.walkers, within=within),
        "screenshot": lambda within: client.screenshot(ROOT, world.walkers, SHOT, within=within),
        "run_results": lambda within: client.run_results(ROOT, world.walkers, within),
    }
    for name, call in calls.items():
        for within in (outside, []):
            with pytest.raises(OrchestratorRefused) as refused:
                await call(within)
            assert str(refused.value) == NO_SUCH_RUN.format(run_id=world.walkers), name
    # An admin sees every run, but not one outside `within`.
    page = await client.run_page(ROOT, world.walkers, within=inside)
    assert page.run.id == world.walkers
    assert (await client.run_results(ROOT, world.walkers, None))["run"]["id"] == world.walkers


async def test_within_is_a_required_keyword_of_the_run_operations(
    people_live: Live, world: World
) -> None:
    client = people_live.client
    with pytest.raises(TypeError, match="within"):
        await client.run_page(WALKER, world.walkers)  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="within"):
        await client.stop(WALKER, world.walkers)  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="within"):
        await client.screenshot(WALKER, world.walkers, SHOT)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        await client.run_page(WALKER, world.walkers, None)  # type: ignore[call-arg]


async def test_run_results_answers_what_results_does_for_a_visible_run(
    people_live: Live, world: World
) -> None:
    await findings_and_testers(world.walkers, findings=2, testers=1)
    asked = await people_live.client.run_results(WALKER, world.walkers, [SHOP])
    assert asked == await people_live.client.results(world.walkers)
    assert asked["note"] == OBSERVATIONS
    with pytest.raises(OrchestratorRefused, match="There is no run"):
        await people_live.client.run_results(HOPPER, world.other, None)


async def test_personas_lists_each_with_its_goal_and_device(people_live: Live) -> None:
    view = await people_live.client.personas(WALKER)
    shipped = load_personas(load_devices())
    assert [one.id for one in view.personas] == list(shipped)
    largest = next(one for one in view.personas if one.id == "largest-text")
    assert largest == PersonaChoice(
        "largest-text", shipped["largest-text"].goal, describe(shipped["largest-text"])
    )
    assert view.most == LIMITS.personas_per_run
    assert view.default == list(shipped)[: LIMITS.personas_per_run]
    assert isinstance(view, PersonasView)
    with pytest.raises(OrchestratorRefused, match="no longer have access"):
        await people_live.client.personas(1234)


@contextlib.asynccontextmanager
async def apps_live(
    workspaces: Path, tmp_path: Path, fake: FakeGitHub, now: list[float] | None = None
) -> AsyncIterator[Live]:
    accounts = await on_github(fake, tmp_path)
    clock = now if now is not None else [0.0]
    async with serving(
        workspaces,
        FakeExecute(),
        serve_queue=False,
        accounts=accounts,
        clock=lambda: NOW,
        monotonic=lambda: clock[0],
    ) as live:
        yield live


async def test_apps_lists_readable_repositories_with_their_manifests(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with apps_live(workspaces, tmp_path, fake) as live:
            await readers()
            fake.default_branches["Negroni-Venture-Studios/Blog"] = "main"
            fake.files[("Negroni-Venture-Studios/Blog", "", "footfall.toml")] = b'name = "Blog"\n'
            view = await live.client.apps(WALKER, None)
    assert view == AppsView(
        apps=[
            AppLine("Negroni-Venture-Studios/api", False),
            AppLine("Negroni-Venture-Studios/Blog", True),
            AppLine("Negroni-Venture-Studios/shop", False),
        ],
        more=0,
    )


async def test_apps_keeps_each_answer_for_ten_minutes(workspaces: Path, tmp_path: Path) -> None:
    now = [1000.0]
    with github_fake() as fake:
        async with apps_live(workspaces, tmp_path, fake, now) as live:
            await readers()
            await live.client.apps(WALKER, None)
            asked = len(fake.requests)
            now[0] += 599
            await live.client.apps(WALKER, None)
            assert len(fake.requests) == asked
            now[0] += 2
            await live.client.apps(WALKER, None)
            assert len(fake.requests) > asked


async def test_apps_answers_null_for_a_repository_github_does_not_answer(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with apps_live(workspaces, tmp_path, fake) as live:
            await readers()
            fake.files[("Negroni-Venture-Studios/shop", "", "footfall.toml")] = b"x"
            fake.fail["/repos/Negroni-Venture-Studios/api/contents/footfall.toml"] = (503, {})
            first = await live.client.apps(WALKER, None)
            assert [(one.repository[-4:], one.manifest) for one in first.apps] == [
                ("/api", None),
                ("Blog", False),
                ("shop", True),
            ]
            del fake.fail["/repos/Negroni-Venture-Studios/api/contents/footfall.toml"]
            again = await live.client.apps(WALKER, None)
            assert [one.manifest for one in again.apps] == [False, False, True]


async def test_apps_lists_at_most_100_and_counts_the_rest(workspaces: Path, tmp_path: Path) -> None:
    names = tuple(f"Negroni-Venture-Studios/app{number:03d}" for number in range(103))
    with github_fake() as fake:
        async with apps_live(workspaces, tmp_path, fake) as live:
            await readers(names)
            view = await live.client.apps(WALKER, None)
    assert [one.repository for one in view.apps] == list(names[:100])
    assert view.more == 3


async def test_apps_within_lists_only_those_repositories(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with apps_live(workspaces, tmp_path, fake) as live:
            await readers()
            within = ["negroni-venture-studios/SHOP", "Negroni-Venture-Studios/secret"]
            view = await live.client.apps(WALKER, within)
            assert [one.repository for one in view.apps] == ["Negroni-Venture-Studios/shop"]
            assert view.more == 0


async def test_an_empty_within_reaches_no_run(people_live: Live, world: World) -> None:
    for call in (
        people_live.client.run_page(ROOT, world.walkers, within=[]),
        people_live.client.stop(ROOT, world.walkers, within=[]),
        people_live.client.run_results(ROOT, world.walkers, []),
    ):
        with pytest.raises(OrchestratorRefused, match="There is no run"):
            await call


async def test_an_empty_within_lists_no_app(workspaces: Path, tmp_path: Path) -> None:
    with github_fake() as fake:
        async with apps_live(workspaces, tmp_path, fake) as live:
            await readers()
            assert await live.client.apps(WALKER, []) == AppsView([], 0)


async def test_apps_gives_null_for_repositories_not_answered_in_time(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    real = GitHub.has_file

    def slow(self: GitHub, token: str, repository: str, path: str) -> bool:
        if repository.endswith("/api"):
            release.wait(5)
        return real(self, token, repository, path)

    monkeypatch.setattr(GitHub, "has_file", slow)
    monkeypatch.setattr(server, "APPS_WAIT", 0.3)
    with github_fake() as fake:
        async with apps_live(workspaces, tmp_path, fake) as live:
            await readers()
            fake.files[("Negroni-Venture-Studios/shop", "", "footfall.toml")] = b"x"
            try:
                view = await live.client.apps(WALKER, None)
            finally:
                release.set()
            # What did not answer was not kept: asked again, it answers.
            again = await live.client.apps(WALKER, None)
    assert [one.manifest for one in again.apps] == [False, False, True]
    assert [one.manifest for one in view.apps] == [None, False, True]


async def test_apps_survives_requests_cancelled_before_they_started(
    workspaces: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    release = threading.Event()

    def stall(self: GitHub, token: str, repository: str, path: str) -> bool:
        release.wait(5)
        return False

    monkeypatch.setattr(GitHub, "has_file", stall)
    monkeypatch.setattr(server, "APPS_WAIT", 0.3)
    names = tuple(f"Negroni-Venture-Studios/app{number:02d}" for number in range(12))
    assert len(names) > server.APPS_AT_ONCE
    with github_fake() as fake:
        async with apps_live(workspaces, tmp_path, fake) as live:
            await readers(names)
            try:
                with caplog.at_level(logging.DEBUG):
                    view = await live.client.apps(WALKER, None)
            finally:
                release.set()
    assert [one.repository for one in view.apps] == list(names)
    assert [one.manifest for one in view.apps] == [None] * 12
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_apps_gives_null_for_every_repository_when_the_app_is_gone(
    workspaces: Path, tmp_path: Path
) -> None:
    with github_fake() as fake:
        async with apps_live(workspaces, tmp_path, fake) as live:
            await readers()
            fake.installations.clear()
            fake.revoke_installation_tokens()
            fake.fail[f"/repos/{SHOP}"] = (401, {})
            view = await live.client.apps(WALKER, None)
    assert [one.manifest for one in view.apps] == [None, None, None]


# ---------------------------------------------------------------- client documents


async def document_live(
    workspaces: Path, tmp_path: Path, raw: bytes | None = None, *addresses: str
) -> tuple[Any, Canned, list[str]]:
    """The arguments of `serving` for a document: its resolver, its exchange, and the names
    the resolver was asked for."""
    asked: list[str] = []
    resolves = answers(*(addresses or (PUBLIC,)))

    async def resolver(host: str, port: int) -> list[str]:
        asked.append(host)
        return await resolves(host, port)

    canned = Canned(
        served(document(), headers={"Cache-Control": "max-age=3600"}) if raw is None else raw
    )
    return resolver, canned, asked


async def test_client_document_answers_the_document(workspaces: Path, tmp_path: Path) -> None:
    resolver, canned, _ = await document_live(workspaces, tmp_path)
    callers = {os.getuid(): WEB_OPERATIONS}
    async with serving(
        workspaces,
        FakeExecute(),
        serve_queue=False,
        callers=callers,
        resolver=resolver,
        exchange=canned,
    ) as live:
        found = await live.client.client_document(URL)
    assert found == ClientDocument("Claude", (CALLBACK,), 3600)
    assert [call[:2] for call in canned.calls] == [(PUBLIC, "claude.ai")]


@pytest.mark.parametrize(
    ("url", "addresses", "raw"),
    [
        ("http://claude.ai/x", (PUBLIC,), None),
        (URL, ("10.0.0.5",), None),
        (URL, (PUBLIC,), served(document(), status="404 Not Found")),
    ],
    ids=["an address Footfall cannot fetch", "a private address", "a 404"],
)
async def test_client_document_refuses_with_one_message(
    workspaces: Path, tmp_path: Path, url: str, addresses: tuple[str, ...], raw: bytes | None
) -> None:
    resolver, canned, _ = await document_live(workspaces, tmp_path, raw, *addresses)
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, resolver=resolver, exchange=canned
    ) as live:
        with pytest.raises(OrchestratorRefused) as refused:
            await live.client.client_document(url)
    assert (
        str(refused.value)
        == UNUSABLE_DOCUMENT
        == ("Footfall could not use that client's metadata document.")
    )


async def test_client_document_holds_to_the_allowed_clients(
    workspaces: Path, tmp_path: Path
) -> None:
    await InstanceSettings.objects.acreate(id=1, allowed_clients=["zed.example"])
    resolver, canned, asked = await document_live(workspaces, tmp_path)
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, resolver=resolver, exchange=canned
    ) as live:
        with pytest.raises(OrchestratorRefused, match="could not use"):
            await live.client.client_document(URL)
    assert asked == []
    assert canned.calls == []


async def test_client_document_fetches_within_the_librarys_five_seconds(
    workspaces: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []
    real = client_documents.fetch

    async def spy(url: str, **options: Any) -> Any:
        seen.append(options)
        return await real(url, **options)

    monkeypatch.setattr(client_documents, "fetch", spy)
    resolver, canned, _ = await document_live(workspaces, tmp_path)
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, resolver=resolver, exchange=canned
    ) as live:
        await live.client.client_document(URL)
    assert len(seen) == 1
    assert "within" not in seen[0]


@pytest.mark.parametrize("url", ["", "u" * 256, 7])
async def test_client_document_checks_its_field(admin_live: Live, url: object) -> None:
    reply = await request(admin_live.socket, "client_document", url=url)
    assert reply == {
        "ok": False,
        "error": "url must be 1 to 255 characters naming a client's metadata document",
    }


STUCK = "https://stuck.example/client.json"
OTHER_ON_STUCK = "https://stuck.example/other.json"


class Lookups:
    """A replacement for `socket.getaddrinfo` that never answers for the hosts in `stuck`, until
    `release` is set, and gives a public address for any other."""

    def __init__(self, *stuck: str) -> None:
        self.stuck = set(stuck)
        self.release = threading.Event()
        self.started = threading.Semaphore(0)
        self.asked: list[str] = []

    def __call__(self, host: str, port: int, **options: Any) -> list[Any]:
        self.asked.append(host)
        if host in self.stuck or host.startswith("h"):
            self.started.release()
            self.release.wait(10)
            raise OSError("never answered")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, port))]


def a_document_on(host: str) -> tuple[str, bytes]:
    url = f"https://{host}/client.json"
    return url, served(document(client_id=url))


class ByHost:
    """An exchange that answers each host with its own document."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, address: str, host: str, request: bytes) -> bytes:
        self.calls.append(host)
        path = request.split(b" ")[1].decode()
        return served(document(client_id=f"https://{host}{path}"))


async def test_stuck_lookups_cannot_use_up_the_shared_executor(
    workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client may name a host whose DNS never answers. The fetch's deadline abandons the wait
    but not the thread, so the lookups run on a bounded executor of their own, and the fetches
    past the bound fail at once."""
    lookups = Lookups()
    monkeypatch.setattr(socket, "getaddrinfo", lookups)
    orchestrator = server.Orchestrator(LIMITS, workspaces=workspaces, execute=FakeExecute())
    bound = server.DOCUMENTS_AT_ONCE
    fetches = [
        asyncio.create_task(
            orchestrator.answer("client_document", {"url": f"https://h{n}.example/x"})
        )
        for n in range(bound + 2)
    ]
    try:
        await asyncio.sleep(0.3)
        refused = [one for one in fetches if one.done()]
        assert len(refused) == 2
        for one in refused:
            with pytest.raises(server.Busy, match="busy"):
                one.result()
        assert all(not one.done() for one in fetches if one not in refused)
        for _ in range(bound):
            assert lookups.started.acquire(timeout=1)
        # The shared executor is free for everything else the orchestrator does.
        loop = asyncio.get_running_loop()
        assert await asyncio.wait_for(loop.run_in_executor(None, lambda: 7), 1) == 7
    finally:
        lookups.release.set()
        for one in fetches:
            one.cancel()
        await asyncio.gather(*fetches, return_exceptions=True)


async def test_one_stuck_host_cannot_stop_a_fetch_for_another(
    workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lookups = Lookups("stuck.example")
    monkeypatch.setattr(socket, "getaddrinfo", lookups)
    by_host = ByHost()
    orchestrator = server.Orchestrator(
        LIMITS, workspaces=workspaces, execute=FakeExecute(), exchange=by_host
    )
    stuck = asyncio.create_task(orchestrator.answer("client_document", {"url": STUCK}))
    try:
        await asyncio.sleep(0.2)
        assert lookups.asked == ["stuck.example"]
        for _ in range(server.DOCUMENTS_AT_ONCE + 1):
            url, _raw = a_document_on("claude.ai")
            found: Any = await orchestrator.answer("client_document", {"url": url})
            assert found["name"] == "Claude"
    finally:
        lookups.release.set()
        stuck.cancel()
        await asyncio.gather(stuck, return_exceptions=True)


async def test_a_second_fetch_for_a_stuck_host_is_refused_at_once_for_capacity(
    workspaces: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    lookups = Lookups("stuck.example")
    monkeypatch.setattr(socket, "getaddrinfo", lookups)
    orchestrator = server.Orchestrator(
        LIMITS, workspaces=workspaces, execute=FakeExecute(), exchange=ByHost()
    )
    first = asyncio.create_task(orchestrator.answer("client_document", {"url": STUCK}))
    try:
        await asyncio.sleep(0.2)
        assert lookups.asked == ["stuck.example"]
        # The first fetch's wait is abandoned, as at its deadline, and its thread runs on.
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        started = time.monotonic()
        with caplog.at_level(logging.INFO), pytest.raises(server.Busy) as refused:
            await orchestrator.answer("client_document", {"url": OTHER_ON_STUCK})
        assert time.monotonic() - started < 0.5
        assert str(refused.value) == BUSY_DOCUMENT
        assert "capacity" in caplog.text
        assert lookups.asked == ["stuck.example"]
        # Once the lookup ends, the host is fetched again.
        lookups.stuck.clear()
        lookups.release.set()
        await asyncio.sleep(0.2)
        again: Any = await orchestrator.answer("client_document", {"url": OTHER_ON_STUCK})
        assert again["name"] == "Claude"
    finally:
        lookups.release.set()


# ---------------------------------------------------------------- revoking a client


async def test_revoke_client_records_the_revocation(workspaces: Path) -> None:
    await an_admin_and_others()
    callers = {os.getuid(): WEB_OPERATIONS}
    async with serving(
        workspaces, FakeExecute(), serve_queue=False, callers=callers, clock=lambda: NOW
    ) as live:
        await live.client.revoke_client(2, client="Claude", returns_to="claude.ai")
        await live.client.revoke_client(2, client="Claude Code", returns_to="this computer")
    assert await audit_rows() == [
        ("client_revoked", 2, "octocat", "Claude, returning to claude.ai"),
        ("client_revoked", 2, "octocat", "Claude Code, returning to this computer"),
    ]


@pytest.mark.parametrize("by", [3, 4], ids=["no longer allowed", "unknown"])
async def test_revoke_client_refuses_a_refused_person(admin_live: Live, by: int) -> None:
    reply = await request(
        admin_live.socket, "revoke_client", by=by, client="Claude", returns_to="claude.ai"
    )
    assert reply == {"ok": False, "error": NO_ACCESS}
    assert not await AuditEvent.objects.aexists()


@pytest.mark.parametrize(
    ("fields", "rule"),
    [
        ({"client": ""}, "client must be 1 to 64 printable characters naming the client"),
        ({"client": "C" * 65}, "client must be 1 to 64 printable characters naming the client"),
        ({"client": "Cl\x00ude"}, "client must be 1 to 64 printable characters naming the client"),
        (
            {"returns_to": ""},
            "returns_to must be 1 to 253 printable characters naming where the client returns",
        ),
        (
            {"returns_to": "h" * 254},
            "returns_to must be 1 to 253 printable characters naming where the client returns",
        ),
    ],
)
async def test_revoke_client_checks_its_fields(
    admin_live: Live, fields: dict[str, Any], rule: str
) -> None:
    whole = {"by": 2, "client": "Claude", "returns_to": "claude.ai"}
    reply = await request(admin_live.socket, "revoke_client", **{**whole, **fields})
    assert reply == {"ok": False, "error": rule}
    assert not await AuditEvent.objects.aexists()


async def test_a_lookup_that_would_queue_behind_stuck_threads_is_refused_as_busy(
    workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Behind four stuck threads a lookup would wait out the fetch's deadline and fail as an
    ordinary refusal, which backs off an innocent client for a minute."""
    lookups = Lookups()
    monkeypatch.setattr(socket, "getaddrinfo", lookups)
    orchestrator = server.Orchestrator(
        LIMITS, workspaces=workspaces, execute=FakeExecute(), exchange=ByHost()
    )
    stuck = [
        asyncio.create_task(
            orchestrator.answer("client_document", {"url": f"https://h{n}.example/x"})
        )
        for n in range(server.DOCUMENTS_AT_ONCE)
    ]
    try:
        await asyncio.sleep(0.3)
        assert len(lookups.asked) == server.DOCUMENTS_AT_ONCE
        for one in stuck:  # their waits are abandoned, as at the deadline, and the threads run on
            one.cancel()
        await asyncio.gather(*stuck, return_exceptions=True)
        url, _raw = a_document_on("claude.ai")
        started = time.monotonic()
        with pytest.raises(server.Busy):
            await orchestrator.answer("client_document", {"url": url})
        assert time.monotonic() - started < 0.5
        assert "claude.ai" not in lookups.asked
    finally:
        lookups.release.set()


async def test_two_fetches_of_one_new_client_at_once_share_one_fetch(
    workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two people connecting the same new client within moments: the second waits for the
    first's answer, and is not refused as busy."""

    def slow(host: str, port: int, **options: Any) -> list[Any]:
        time.sleep(0.2)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, port))]

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    by_host = ByHost()
    orchestrator = server.Orchestrator(
        LIMITS, workspaces=workspaces, execute=FakeExecute(), exchange=by_host
    )
    url, _raw = a_document_on("claude.ai")
    first, second = await asyncio.gather(
        orchestrator.answer("client_document", {"url": url}),
        orchestrator.answer("client_document", {"url": url}),
    )
    assert first == second
    assert by_host.calls == ["claude.ai"]
    # Once it has finished, a later fetch is a fetch of its own.
    await orchestrator.answer("client_document", {"url": url})
    assert by_host.calls == ["claude.ai", "claude.ai"]
