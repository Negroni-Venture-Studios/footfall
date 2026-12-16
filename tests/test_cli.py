"""The command line: the commands that ask the orchestrator for runs, `footfall test`,
`footfall orchestrator`, `footfall runner` and `footfall proxy`, and their settings."""

import argparse
import asyncio
import contextlib
import dataclasses
import hashlib
import importlib
import io
import json
import logging
import os
import re
import shutil
import signal
import socket
import sqlite3
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from django.db import DatabaseError, OperationalError

import footfall.__main__ as cli
import footfall.commands as commands
import footfall.settings
from footfall.__main__ import ALL_FILES_WARNING, RUNC_WARNING, Settings, SettingsError, main
from footfall.accounts import Accounts
from footfall.hosts import Hosts, parse_addresses
from footfall.manifest import ManifestError
from footfall.orchestrator import client as orchestrator_client
from footfall.orchestrator.client import App, OrchestratorClient, OrchestratorRefused, RunStatus
from footfall.orchestrator.doctor import Check
from footfall.orchestrator.run import DatabaseOpenError
from footfall.orchestrator.server import NO_KEY
from footfall.orchestrator.settings import Limits, LimitsError
from footfall.peers import ORCHESTRATOR_UID, shared_group
from footfall.proxy.control import ProxyControlClient
from footfall.proxy.policy import Policy
from footfall.proxy.server import ProxyServer
from footfall.runner.client import RunnerClient
from footfall.runner.server import serve as real_serve
from footfall.runner.service import RunnerService
from footfall.runs.models import Charge, Run, RunPersona
from footfall.runs.models import Finding as FindingRow
from footfall.setup_code import Outcome, check
from footfall.tester.model import DEFAULT_MODEL
from footfall.tester.report import OBSERVATIONS, PersonaReport, clean_text, strip_invisible
from footfall.web.models import SetupCode
from footfall.workspace import LocalRunError
from tests.conftest import forget_the_database
from tests.folders import two_pages
from tests.github_fake import client_for, github_fake, new_app
from tests.orchestrator_fakes import (
    FINISHES,
    LIMITS,
    SCRIPTS,
    FakeExecute,
    ServedInThread,
    served_in_thread,
)

ENV_NAMES = (
    "FOOTFALL_ORCHESTRATOR_SOCKET",
    "FOOTFALL_RESULTS",
    "FOOTFALL_RUNNER_SOCKET",
    "FOOTFALL_PROXY_CONTROL",
    "FOOTFALL_WORKSPACES",
    "FOOTFALL_RUNS",
    "FOOTFALL_RUNTIME",
    "FOOTFALL_PROXY_CONTAINER",
    "FOOTFALL_ORCHESTRATOR_CONTAINER",
    "FOOTFALL_KEYS",
    "ANTHROPIC_API_KEY",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def report(persona: str, status: Any = "finished") -> PersonaReport:
    return PersonaReport(persona, "Pixel 7", status, "r", None, None, "", [], 1, 0.0, 1.0)


class Recorder:
    """Stands in for `submit_folder`, recording what it was asked to do."""

    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.calls: list[tuple[OrchestratorClient, Path, dict[str, Any]]] = []
        self.result = result if result is not None else [report("low-vision")]
        self.error = error

    async def __call__(self, client: OrchestratorClient, folder: Path, **options: Any) -> Any:
        self.calls.append((client, folder, options))
        if self.error is not None:
            raise self.error
        return self.result


def test_settings_have_the_documented_defaults() -> None:
    settings = Settings.from_env({})
    assert settings == Settings(
        # In a folder of its own, which only the orchestrator mounts.
        orchestrator_socket=Path("/run/footfall-orchestrator/orchestrator.sock"),
        runner_socket=Path("/run/footfall/runner.sock"),
        # In a folder of its own, which only the proxy and the runner mount.
        proxy_control=Path("/run/footfall-proxy/proxy.sock"),
        workspaces=Path("/var/lib/footfall/workspaces"),
        runs=Path("/var/lib/footfall-runs"),
        runtime="runsc",
        proxy_container="footfall-proxy",
        orchestrator_container="footfall-orchestrator",
        disk_budget=8 * 1024**3,
        run_lifetime=90 * 60,
        proxy_connections_per_run=256,
        database=Path("/var/lib/footfall/footfall.sqlite3"),
        results=Path("/var/lib/footfall/results"),
        # In a folder of its own, which only the web process mounts.
        web_database=Path("/var/lib/footfall/web/footfall-web.sqlite3"),
        keys=Path("/var/lib/footfall/data/keys"),
        domain=None,
        server_addresses=frozenset(),
    )


def test_footfall_web_migrates_the_file_every_request_opens_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`footfall web` makes and migrates `Settings.web_database`, and the application opens
    the Django setting `WEB_DATABASE`. Without `FOOTFALL_WEB_DATABASE` both are the default, or
    every request would open a file that was never made and `/health` would answer 503."""
    monkeypatch.delenv("FOOTFALL_WEB_DATABASE")
    try:
        opened = importlib.reload(footfall.settings).WEB_DATABASE
    finally:
        monkeypatch.undo()
        importlib.reload(footfall.settings)
    assert Settings.from_env({}).web_database == Path(opened)


def test_the_domain_and_the_servers_addresses_are_settings() -> None:
    settings = Settings.from_env(
        {"FOOTFALL_DOMAIN": "Footfall.Example.com", "FOOTFALL_SERVER_ADDRESSES": "1.1.1.1"}
    )
    assert settings.domain == "footfall.example.com"
    assert settings.server_addresses == parse_addresses("1.1.1.1")
    assert Settings.from_env({}).domain is None
    assert Settings.from_env({}).server_addresses == frozenset()
    for env in ({"FOOTFALL_DOMAIN": "1.1.1.1"}, {"FOOTFALL_SERVER_ADDRESSES": "nowhere"}):
        with pytest.raises(SettingsError, match=next(iter(env))):
            Settings.from_env(env)


def test_the_proxy_will_not_start_when_its_domain_does_not_resolve(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def nowhere(host: str, port: int) -> list[str]:
        raise OSError("no such host")

    monkeypatch.setattr("footfall.hosts.system_resolver", nowhere)
    monkeypatch.setenv("FOOTFALL_DOMAIN", "nowhere.example.com")
    assert main(["proxy"]) == 2
    assert (
        "footfall proxy: FOOTFALL_DOMAIN, nowhere.example.com, does not resolve"
        in capsys.readouterr().err
    )


async def test_the_proxy_refuses_the_servers_own_addresses(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def resolver(host: str, port: int) -> list[str]:
        return ["1.1.1.1", "2606:4700:4700::1111"]

    made: list[dict[str, Any]] = []
    real = ProxyServer

    def proxy(policy: Policy, **options: Any) -> ProxyServer:
        made.append(options)
        return real(policy, **options)

    async def serve_control(*args: Any, **options: Any) -> None:
        return None

    monkeypatch.setattr("footfall.hosts.system_resolver", resolver)
    monkeypatch.setattr(cli, "ProxyServer", proxy)
    monkeypatch.setattr(cli, "serve_control", serve_control)
    caplog.set_level(logging.INFO, logger="footfall.__main__")
    settings = Settings.from_env(
        {"FOOTFALL_DOMAIN": "footfall.example.com", "FOOTFALL_SERVER_ADDRESSES": "8.8.4.4"}
    )
    await cli.run_proxy(settings)
    assert made[0]["own"] == parse_addresses("1.1.1.1, 2606:4700:4700::1111, 8.8.4.4")
    assert "refuses 3 addresses as the server's own" in caplog.text
    assert "1.1.1.1" not in caplog.text


def test_settings_come_from_the_environment() -> None:
    settings = Settings.from_env(
        {
            "FOOTFALL_ORCHESTRATOR_SOCKET": "/srv/ff/o.sock",
            "FOOTFALL_RUNNER_SOCKET": "/srv/ff/r.sock",
            "FOOTFALL_PROXY_CONTROL": "/srv/ff/p.sock",
            "FOOTFALL_WORKSPACES": "/data/w",
            "FOOTFALL_RUNS": "/data/r",
            "FOOTFALL_RUNTIME": "runc",
            "FOOTFALL_PROXY_CONTAINER": "dev-proxy",
            "FOOTFALL_ORCHESTRATOR_CONTAINER": "dev-orchestrator",
            "FOOTFALL_DISK_BUDGET_MIB": "96",
            "FOOTFALL_RUN_LIFETIME_MINUTES": "45",
            "FOOTFALL_PROXY_CONNECTIONS_PER_RUN": "40",
            "FOOTFALL_DATABASE": "/data/runs.sqlite3",
            "FOOTFALL_RESULTS": "/data/results",
            "FOOTFALL_WEB_DATABASE": "/data/web-2291.sqlite3",
            "FOOTFALL_KEYS": "/data/keys-2291",
        }
    )
    assert settings == Settings(
        orchestrator_socket=Path("/srv/ff/o.sock"),
        runner_socket=Path("/srv/ff/r.sock"),
        proxy_control=Path("/srv/ff/p.sock"),
        workspaces=Path("/data/w"),
        runs=Path("/data/r"),
        runtime="runc",
        proxy_container="dev-proxy",
        orchestrator_container="dev-orchestrator",
        disk_budget=96 * 1024**2,
        run_lifetime=45 * 60,
        proxy_connections_per_run=40,
        database=Path("/data/runs.sqlite3"),
        results=Path("/data/results"),
        web_database=Path("/data/web-2291.sqlite3"),
        keys=Path("/data/keys-2291"),
    )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("FOOTFALL_RUNTIME", "kata"),
        ("FOOTFALL_PROXY_CONTAINER", "proxy:8080"),
        ("FOOTFALL_ORCHESTRATOR_CONTAINER", "-orchestrator"),
        ("FOOTFALL_WORKSPACES", "relative/path"),
        ("FOOTFALL_ORCHESTRATOR_SOCKET", "orchestrator.sock"),
        ("FOOTFALL_RESULTS", "results"),
        ("FOOTFALL_WEB_DATABASE", "footfall-web.sqlite3"),
        ("FOOTFALL_DISK_BUDGET_MIB", "0"),
        ("FOOTFALL_DISK_BUDGET_MIB", "-5"),
        ("FOOTFALL_DISK_BUDGET_MIB", "1.5"),
        ("FOOTFALL_DISK_BUDGET_MIB", "lots"),
        ("FOOTFALL_DISK_BUDGET_MIB", "99999999999"),
        ("FOOTFALL_DISK_BUDGET_MIB", ""),  # set, but empty: never the default in silence
        ("FOOTFALL_DISK_BUDGET_MIB", " 512"),
        ("FOOTFALL_PROXY_CONNECTIONS_PER_RUN", "0"),
        ("FOOTFALL_PROXY_CONNECTIONS_PER_RUN", "-3"),
        ("FOOTFALL_PROXY_CONNECTIONS_PER_RUN", "2.5"),
        ("FOOTFALL_PROXY_CONNECTIONS_PER_RUN", "many"),
        ("FOOTFALL_PROXY_CONNECTIONS_PER_RUN", ""),
        ("FOOTFALL_PROXY_CONNECTIONS_PER_RUN", "99999999999"),
    ],
)
def test_bad_settings_are_refused(
    name: str, value: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(name, value)
    recorder = Recorder()
    monkeypatch.setattr(commands, "submit_folder", recorder)
    assert main(["test", "app", "--model", "fake:script.json"]) == 2
    assert name in capsys.readouterr().err
    assert recorder.calls == []


def test_cli_test_arguments(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FOOTFALL_ORCHESTRATOR_SOCKET", str(tmp_path / "o.sock"))
    monkeypatch.setenv("FOOTFALL_WORKSPACES", str(tmp_path / "workspaces"))
    monkeypatch.setenv("FOOTFALL_RESULTS", str(tmp_path / "results"))
    recorder = Recorder()
    monkeypatch.setattr(commands, "submit_folder", recorder)
    code = main(
        [
            "test",
            "demo-app",
            "--personas",
            "low-vision, one-handed",
            "--brief",
            "smoke",
            "--focus",
            "the search box",
            "--model",
            "fake:script.json",
            "--out",
            "results",
        ]
    )
    assert code == 0
    ((client, folder, options),) = recorder.calls
    assert folder == Path("demo-app")
    assert client.socket_path == tmp_path / "o.sock"
    assert callable(options.pop("said"))
    assert callable(options.pop("queued"))  # `footfall test`'s place goes to standard error
    assert callable(options.pop("checks"))  # and so does its line on the scripted checks
    assert options == {
        "persona_ids": ["low-vision", "one-handed"],
        "brief_name": "smoke",
        "focus": "the search box",
        "model_spec": "fake:script.json",
        "out": Path("results"),
        "cost_ceiling_usd": None,
        "workspaces": tmp_path / "workspaces",
        "results": tmp_path / "results",
        "quick": False,
        "all_files": False,
        "untracked": False,
        "wait": True,
    }


def test_cli_test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = Recorder()
    monkeypatch.setattr(commands, "submit_folder", recorder)
    assert main(["test", "app"]) == 0
    ((client, _, options),) = recorder.calls
    assert client.socket_path == Path("/run/footfall-orchestrator/orchestrator.sock")
    assert options["persona_ids"] == []
    assert options["brief_name"] == "default"
    assert options["focus"] is None
    assert options["model_spec"] is None
    assert options["cost_ceiling_usd"] is None
    assert options["out"] == Path("footfall-results")
    assert options["workspaces"] == Path("/var/lib/footfall/workspaces")
    assert options["results"] == Path("/var/lib/footfall/results")


def test_the_runs_cost_ceiling_comes_from_the_flag_and_otherwise_the_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ruling R74: the operator sets the run's cost ceiling, by flag or in Settings; the
    tested repository has no say in it. The command no longer reads the environment."""
    recorder = Recorder()
    monkeypatch.setattr(commands, "submit_folder", recorder)
    monkeypatch.setenv("FOOTFALL_RUN_COST_CEILING_USD", "20")
    assert main(["test", "app", "--model", "fake:s.json"]) == 0
    assert main(["test", "app", "--model", "fake:s.json", "--cost-ceiling", "3.5"]) == 0
    assert [options["cost_ceiling_usd"] for _, _, options in recorder.calls] == [None, 3.5]


@pytest.mark.parametrize("value", ["0", "-3", "lots", "1001", "2.999", "nan"])
def test_a_bad_cost_ceiling_flag_is_a_setting_error(
    value: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recorder = Recorder()
    monkeypatch.setattr(commands, "submit_folder", recorder)
    with pytest.raises(SystemExit) as stopped:
        main(["test", "app", "--model", "fake:s.json", f"--cost-ceiling={value}"])
    assert stopped.value.code == 2
    said = capsys.readouterr().err
    assert "--cost-ceiling" in said and "dollars from 0.01 to 1000" in said
    assert recorder.calls == []


@pytest.mark.parametrize("command", ["run", "test"])
def test_all_files_copies_every_file_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    recorder = Recorder()
    monkeypatch.setattr(commands, "submit_folder", recorder)
    assert main([command, "app", "--model", "fake:s.json", "--all-files"]) == 0
    ((_, _, options),) = recorder.calls
    assert options["all_files"] is True
    printed = capsys.readouterr()
    assert ALL_FILES_WARNING.replace("footfall test:", f"footfall {command}:") in printed.err
    assert ".env" in ALL_FILES_WARNING
    assert main([command, "app", "--model", "fake:s.json"]) == 0
    assert recorder.calls[1][2]["all_files"] is False
    assert "warning: --all-files" not in capsys.readouterr().err


def test_untracked_copies_untracked_files_too(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = Recorder()
    monkeypatch.setattr(commands, "submit_folder", recorder)
    assert main(["test", "app", "--model", "fake:s.json", "--untracked"]) == 0
    ((_, _, options),) = recorder.calls
    assert options["untracked"] is True
    assert options["all_files"] is False


def test_untracked_and_all_files_together_are_a_setting_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recorder = Recorder()
    monkeypatch.setattr(commands, "submit_folder", recorder)
    with pytest.raises(SystemExit) as stopped:
        main(["test", "app", "--model", "fake:s.json", "--untracked", "--all-files"])
    assert stopped.value.code == 2
    said = capsys.readouterr().err
    assert "--untracked" in said
    assert "--all-files" in said
    assert recorder.calls == []


def test_the_help_says_what_is_copied(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["test", "--help"])
    assert stopped.value.code == 0
    shown = " ".join(capsys.readouterr().out.split())
    assert "Copies only the files git tracks" in shown
    assert "--untracked" in shown
    assert "named on standard error" in shown
    assert "refuses a sparse checkout without --all-files" in shown


def test_the_command_line_no_longer_checks_for_the_key_itself() -> None:
    assert not hasattr(commands, "_no_key")


def test_a_command_with_no_key_still_asks_the_orchestrator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    recorder = Recorder()
    monkeypatch.setattr(commands, "submit_folder", recorder)
    assert main(["test", "app"]) == 0
    assert main(["run", "app"]) == 0
    assert len(recorder.calls) == 2


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("command", ["run", "test"])
def test_a_full_run_with_no_key_shows_the_orchestrators_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    folder = two_pages(tmp_path)
    with orchestrator_for(tmp_path, monkeypatch, FakeExecute(), has_key=lambda: False) as served:
        assert main([command, str(folder), "--all-files"]) == 1

        async def none() -> bool:
            return not await Run.objects.aexists()

        assert served.call(none)
    printed = capsys.readouterr()
    assert printed.err.splitlines()[-1] == f"footfall {command}: {NO_KEY}"
    assert printed.out == ""
    assert list((tmp_path / "workspaces").iterdir()) == []


@pytest.mark.usefixtures("database")
def test_a_quick_run_with_no_key_is_queued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = two_pages(tmp_path)
    with orchestrator_for(tmp_path, monkeypatch, FakeExecute(), has_key=lambda: False):
        assert main(["run", str(folder), "--all-files", "--quick"]) == 0
    queued_line(capsys.readouterr().out)


def test_the_exit_code_says_whether_a_persona_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        commands, "submit_folder", Recorder([report("low-vision"), report("one-handed", "failed")])
    )
    assert main(["test", "app", "--model", "fake:s.json"]) == 1
    monkeypatch.setattr(
        commands,
        "submit_folder",
        Recorder([report("low-vision"), report("one-handed", "incomplete")]),
    )
    assert main(["test", "app", "--model", "fake:s.json"]) == 0


@pytest.mark.parametrize(
    "error",
    [
        # Any message may hold what the tested repository wrote, as a key in its manifest.
        ManifestError(
            [
                "app.port: is required",
                "app.\x1b[2Jkey\nfootfall test: The results are in forged-marker.: unknown",
                "app.x##[add-mask]legacy-marker: unknown field",
            ]
        ),
        # A run that failed, as the command line raises its reason, with the app's output.
        LocalRunError("seed failed with exit code 1", "Traceback\n\x1b[2JValueError: bad seed"),
        LocalRunError("the copy of the app for grace did not answer /", "Listening\nCrashed"),
        OrchestratorRefused("the run \x1b]0;title\x07was refused\nfootfall test: forged-marker"),
    ],
)
def test_a_run_that_cannot_go_ahead_says_why(
    error: Exception, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(commands, "submit_folder", Recorder(error=error))
    assert main(["test", "app", "--model", "fake:s.json"]) == 1
    printed = capsys.readouterr().err
    first = str(error).splitlines()[0]
    assert clean_text(first, len(first), single_line=True) in printed
    tail = getattr(error, "log_tail", "")
    if tail:
        assert tail.splitlines()[-1].replace("\x1b[2J", "") in printed
    assert "\x1b" not in printed
    assert "\x07" not in printed
    assert "##[" not in printed
    lines = printed.splitlines()
    assert [line for line in lines if line.startswith("footfall test: ")] == [lines[0]]
    if isinstance(error, ManifestError):  # a line for each problem, as written
        assert len(lines) == 1 + len(error.problems)
        assert lines[1] == "  - app.port: is required"


class FailingService:
    """Stands in for `run_service`, failing as it starts."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def __call__(self, **options: Any) -> None:
        raise self.error


def test_a_run_database_that_cannot_be_opened_is_one_line_naming_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Outside the stack the database may be unopenable. The orchestrator says so in one line,
    with the class of the cause and no traceback, and not the message, which can quote a
    path."""
    error = DatabaseOpenError("the run database could not be opened")
    error.__cause__ = OperationalError("unable to open " + "/var/lib/footfall/hidden.db")
    monkeypatch.setattr(cli, "run_service", FailingService(error))
    assert main(["orchestrator"]) == 1
    printed = capsys.readouterr().err
    assert printed.splitlines() == [
        "footfall orchestrator: could not open the run database, which FOOTFALL_DATABASE "
        "names (OperationalError)"
    ]
    assert "hidden.db" not in printed
    assert "Traceback" not in printed


def test_the_orchestrator_opens_the_database_its_setting_names(
    tmp_path: Path,
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = short_dir()
    try:
        monkeypatch.setenv("FOOTFALL_ORCHESTRATOR_SOCKET", str(folder / "o.sock"))
        monkeypatch.setenv("FOOTFALL_DATABASE", str(tmp_path / "missing-4471" / "f.sqlite3"))
        assert main(["orchestrator"]) == 1
        assert capsys.readouterr().err.splitlines() == [
            "footfall orchestrator: could not open the run database, which FOOTFALL_DATABASE "
            "names (OperationalError)"
        ]
        assert list(folder.iterdir()) == []  # it never served
    finally:
        folder.rmdir()


def test_a_database_error_in_the_middle_of_the_service_does_not_say_it_could_not_open(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    error = DatabaseError("database disk image is " + "malformed at /var/lib/footfall/x.db")
    monkeypatch.setattr(cli, "run_service", FailingService(error))
    assert main(["orchestrator"]) == 1
    printed = capsys.readouterr().err
    assert printed.splitlines() == [
        "footfall orchestrator: the run database, which FOOTFALL_DATABASE names, failed "
        "(DatabaseError)"
    ]
    assert "malformed" not in printed
    assert "Traceback" not in printed


@pytest.mark.parametrize(
    ("error", "code", "said"),
    [
        (
            LimitsError("FOOTFALL_MAX_QUEUED_RUNS must be a whole number, not 'lots'"),
            2,
            "footfall orchestrator: FOOTFALL_MAX_QUEUED_RUNS must be a whole number, not 'lots'",
        ),
        (
            FileExistsError("/run/footfall-orchestrator/o.sock exists and is not a socket"),
            1,
            "footfall orchestrator: /run/footfall-orchestrator/o.sock exists and is not a socket",
        ),
    ],
)
def test_a_service_that_cannot_start_says_why_in_a_line(
    error: Exception,
    code: int,
    said: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "run_service", FailingService(error))
    assert main(["orchestrator"]) == code
    assert capsys.readouterr().err.splitlines() == [said]


async def test_the_orchestrator_serves_with_its_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[dict[str, Any]] = []

    async def service(**options: Any) -> None:
        given.append(options)

    monkeypatch.setattr(cli, "run_service", service)
    settings = Settings.from_env(
        {
            "FOOTFALL_ORCHESTRATOR_SOCKET": "/srv/ff/o-3318.sock",
            "FOOTFALL_RUNNER_SOCKET": "/srv/ff/r-3318.sock",
            "FOOTFALL_DATABASE": "/data/db-3318.sqlite3",
            "FOOTFALL_RESULTS": "/data/results-3318",
            "FOOTFALL_WORKSPACES": "/data/workspaces-3318",
            "FOOTFALL_PROXY_CONTAINER": "proxy-3318",
            "FOOTFALL_KEYS": "/data/keys-3318",
            "FOOTFALL_DISK_BUDGET_MIB": "3318",
        }
    )
    await cli.run_orchestrator(settings)
    (options,) = given
    runner = options.pop("runner")
    assert isinstance(runner, RunnerClient)
    assert runner._socket_path == Path("/srv/ff/r-3318.sock")
    assert options["environ"] is os.environ
    del options["environ"]
    assert options == {
        "socket_path": Path("/srv/ff/o-3318.sock"),
        "database": Path("/data/db-3318.sqlite3"),
        "results": Path("/data/results-3318"),
        "workspaces": Path("/data/workspaces-3318"),
        "proxy_container": "proxy-3318",
        "keys": Path("/data/keys-3318"),
        "socket_group": shared_group(),
        "disk_budget": 3318 * 2**20,
    }


async def test_the_orchestrator_shares_its_socket_only_as_a_member_of_the_shared_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: list[dict[str, Any]] = []

    async def service(**options: Any) -> None:
        given.append(options)

    monkeypatch.setattr(cli, "run_service", service)
    settings = Settings.from_env({})
    monkeypatch.setattr(os, "getgroups", lambda: [10001, 10003])
    await cli.run_orchestrator(settings)
    monkeypatch.setattr(os, "getgroups", lambda: [10001])
    await cli.run_orchestrator(settings)
    assert [options["socket_group"] for options in given] == [10003, None]


def test_the_docstring_lists_every_setting() -> None:
    doc = cli.__doc__ or ""
    assert "| `FOOTFALL_DATABASE` | `/var/lib/footfall/footfall.sqlite3` |" in doc
    assert "| `FOOTFALL_RESULTS` | `/var/lib/footfall/results` |" in doc
    assert "| `FOOTFALL_WEB_DATABASE` | `/var/lib/footfall/web/footfall-web.sqlite3` |" in doc
    assert (
        "| `FOOTFALL_ORCHESTRATOR_SOCKET` | `/run/footfall-orchestrator/orchestrator.sock` |" in doc
    )
    for name, default in [
        ("FOOTFALL_MAX_PERSONAS_PER_RUN", "12"),
        ("FOOTFALL_MAX_PERSONAS_AT_ONCE", "12"),
        ("FOOTFALL_MAX_QUEUED_RUNS", "20"),
        ("FOOTFALL_DAILY_SPEND_USD", "50"),
        ("FOOTFALL_RETENTION_DAYS", "14"),
    ]:
        assert f"| `{name}` | `{default}` |" in doc
    for command in ("run", "status", "results", "cancel", "runs", "test", "orchestrator"):
        assert f"    footfall {command}" in doc


# Unicode's default-ignorable code points (DerivedCoreProperties.txt), which a comparison
# that skips what shows nothing might skip.
IGNORABLE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3"
    "\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)


def test_the_apps_last_output_cannot_give_a_github_actions_job_a_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The Actions runner reads a line as a workflow command when it starts with `::` once
    leading white space is trimmed, and the older `##[` form anywhere in a line, comparing
    in a way that can skip characters that show nothing. Cleaning removes some characters,
    so a `::` behind one of them must still not lead a line."""
    lines = [
        "::stop-commands::tail-marker-stop",
        "::add-mask::tail-marker-mask",
        "##[error]tail-marker-legacy",
        "text then ##[warning]tail-marker-inline",
        "#\u00ad#[error]tail-marker-soft-hyphen",
        "   ::warning::tail-marker-indented",
        "\u200b::notice::tail-marker-zero-width",
        "\r::group::tail-marker-return",
        "before\u2028::debug::tail-marker-separator",
        "\x1b[2J::error::tail-marker-escape",
        # Default-ignorable characters that cleaning keeps, which the runner might skip.
        "#\u180b#[error]tail-marker-mongolian",
        "#\u3164#\u17b4[error]tail-marker-hangul",
        "#\U000e0001#\ufeff[error]tail-marker-tag",
    ]
    tail = "\n".join(lines)
    monkeypatch.setattr(
        commands, "submit_folder", Recorder(error=LocalRunError("install failed", tail))
    )
    assert main(["test", "app", "--model", "fake:s.json"]) == 1
    printed = strip_invisible(capsys.readouterr().err)
    for line in printed.splitlines():
        assert not line.lstrip().startswith("::"), line
    assert "##[" not in IGNORABLE.sub("", printed)
    for line in lines:  # still all there to read
        assert "tail-marker-" + line.rsplit("tail-marker-", 1)[1] in printed


def test_a_log_line_cannot_give_a_github_actions_job_a_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Part B, Minor 3: a log line can name a folder of the tested branch's choosing, such as
    a git-shaped folder left out of the copy, so the handler on standard error strips what
    shows nothing and breaks every `##[`, as the app's output is treated."""
    from footfall import workspace

    installed: list[logging.Handler] = []
    monkeypatch.setattr(
        logging, "basicConfig", lambda **options: installed.extend(options["handlers"])
    )
    monkeypatch.setattr(commands, "submit_folder", Recorder())
    assert main(["test", "app", "--model", "fake:s.json"]) == 0
    (handler,) = installed
    stream = io.StringIO()
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(stream)
    logger = logging.getLogger("footfall.workspace")
    logger.addHandler(handler)
    try:
        workspace._warn_left_out(PurePosixPath("x##[error]y\u200b#\u180b#[warning]z"))
    finally:
        logger.removeHandler(handler)
    said = stream.getvalue()
    assert "left out" in said
    assert "x## [error]y## [warning]z" in said
    assert "##[" not in IGNORABLE.sub("", said)


def test_a_missing_folder_fails_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FOOTFALL_RUNNER_SOCKET", str(tmp_path / "nobody.sock"))
    assert main(["test", str(tmp_path / "missing"), "--model", "fake:s.json"]) == 1
    assert "footfall.toml" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["0", "", "lots", "-1"])
def test_a_bad_disk_budget_stops_the_runner_before_it_starts(
    value: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started = stub_services(monkeypatch)
    monkeypatch.setenv("FOOTFALL_DISK_BUDGET_MIB", value)
    assert main(["runner"]) == 2
    assert started == []
    assert "FOOTFALL_DISK_BUDGET_MIB must be a whole number of MiB" in capsys.readouterr().err


def test_a_runs_folder_others_can_write_stops_the_runner_before_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "workspaces").mkdir()
    runs = tmp_path / "runs-6203"
    runs.mkdir()
    runs.chmod(0o770)
    monkeypatch.setenv("FOOTFALL_WORKSPACES", str(tmp_path / "workspaces"))
    monkeypatch.setenv("FOOTFALL_RUNS", str(runs))
    assert main(["runner"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("footfall runner: "), err
    assert "must belong to root and be writable by root alone" in err
    assert "runs-6203" in err


@pytest.mark.parametrize("value", ["0", "", "soon", "-5", "1.5", "10081", "\uff13"])
def test_a_bad_run_lifetime_stops_the_runner_before_it_starts(
    value: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started = stub_services(monkeypatch)
    monkeypatch.setenv("FOOTFALL_RUN_LIFETIME_MINUTES", value)
    assert main(["runner"]) == 2
    assert started == []
    assert (
        "FOOTFALL_RUN_LIFETIME_MINUTES must be a whole number of minutes from 1 to 10080"
        in capsys.readouterr().err
    )


def test_a_hang_up_stops_a_command_as_a_terminate_does() -> None:
    """A lost terminal sends SIGHUP; the command must still stop its run on the way out."""
    cleaned: list[str] = []

    async def work() -> None:
        try:
            os.kill(os.getpid(), signal.SIGHUP)
            await asyncio.sleep(30)
        finally:
            cleaned.append("stopped the run")

    with pytest.raises(asyncio.CancelledError):
        commands.until_stopped(work())
    assert cleaned == ["stopped the run"]


# ---------------------------------------------------------------- the runc warning


def stub_services(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    started: list[str] = []

    async def runner(settings: Settings) -> None:
        started.append("runner")

    async def proxy(settings: Settings) -> None:
        started.append("proxy")

    async def orchestrator(settings: Settings) -> None:
        started.append("orchestrator")

    monkeypatch.setattr(cli, "run_runner", runner)
    monkeypatch.setattr(cli, "run_proxy", proxy)
    monkeypatch.setattr(cli, "run_orchestrator", orchestrator)
    monkeypatch.setattr(commands, "submit_folder", Recorder())
    return started


@pytest.mark.parametrize(
    "argv",
    [["runner"], ["proxy"], ["orchestrator"], ["test", "app", "--model", "fake:s.json"]],
)
def test_runc_warning_printed(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_services(monkeypatch)
    monkeypatch.setenv("FOOTFALL_RUNTIME", "runc")
    assert main(argv) == 0
    printed = capsys.readouterr()
    assert RUNC_WARNING in printed.err
    assert "gVisor" in RUNC_WARNING
    assert RUNC_WARNING not in printed.out


def test_runc_warning_even_when_the_command_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FOOTFALL_RUNTIME", "runc")
    with pytest.raises(SystemExit):
        main(["no-such-command"])
    assert RUNC_WARNING in capsys.readouterr().err


@pytest.mark.parametrize("runtime", [None, "runsc"])
def test_no_warning_with_gvisor(
    runtime: str | None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started = stub_services(monkeypatch)
    if runtime is not None:
        monkeypatch.setenv("FOOTFALL_RUNTIME", runtime)
    assert main(["runner"]) == 0
    assert main(["proxy"]) == 0
    assert main(["orchestrator"]) == 0
    assert started == ["runner", "proxy", "orchestrator"]
    assert RUNC_WARNING not in capsys.readouterr().err


# ---------------------------------------------------------------- the services


def short_dir() -> Path:
    """A folder with a short path, since a Unix socket's path has a small limit."""
    return Path(tempfile.mkdtemp(prefix="ff-", dir="/tmp"))


def a_group_no_new_file_gets(folder: Path) -> int:
    """A group this process may give a file it owns, other than either group a new file in
    `folder` would get on its own: the process's, or, on some systems, the folder's."""
    defaults = {os.getegid(), folder.stat().st_gid}
    if os.geteuid() == 0:
        return next(group for group in range(10_011, 11_000) if group not in defaults)
    others = sorted(set(os.getgroups()) - defaults)
    if not others:
        pytest.skip("this user is in no group but its own, so no other group can be given")
    return others[0]


async def test_the_runner_socket_is_for_the_runner_and_its_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[dict[str, Any]] = []
    swept: list[bool] = []
    real = RunnerService

    def recording(*args: Any, **options: Any) -> RunnerService:
        built.append(options)
        # The runs folder must be root's; here, the test's own user stands in for root.
        service = real(*args, **options, runs_owner=os.getuid())

        # There is no Docker here to sweep; that the runner sweeps before it serves is what
        # this records.
        def sweep() -> list[str]:
            swept.append(socket_path.exists())
            return []

        monkeypatch.setattr(service, "sweep", sweep)
        return service

    monkeypatch.setattr(cli, "RunnerService", recording)
    given: list[int] = []

    async def serving(*args: Any, allowed_uid: int, **options: Any) -> None:
        # The runner answers the orchestrator's user; here, the test's own user stands in.
        given.append(allowed_uid)
        await real_serve(*args, allowed_uid=os.getuid(), **options)

    monkeypatch.setattr(cli, "serve", serving)
    (tmp_path / "workspaces").mkdir()
    folder = short_dir()
    # The runner gives its socket to its own group, which for a runner started as "0:10001"
    # is the orchestrator's. Here that group is one no new file gets by default, so the test
    # fails unless the socket is really given to it.
    group = a_group_no_new_file_gets(folder)
    monkeypatch.setattr(os, "getegid", lambda: group)
    try:
        settings = Settings.from_env(
            {
                "FOOTFALL_RUNNER_SOCKET": str(folder / "runner.sock"),
                "FOOTFALL_PROXY_CONTROL": str(folder / "proxy.sock"),
                "FOOTFALL_WORKSPACES": str(tmp_path / "workspaces"),
                "FOOTFALL_RUNS": str(tmp_path / "runs"),
                "FOOTFALL_RUNTIME": "runc",
                "FOOTFALL_PROXY_CONTAINER": "dev-proxy",
                "FOOTFALL_ORCHESTRATOR_CONTAINER": "dev-orchestrator",
                "FOOTFALL_DISK_BUDGET_MIB": "77",
            }
        )
        socket_path = folder / "runner.sock"

        async def check() -> None:
            info = socket_path.lstat()
            assert stat.S_ISSOCK(info.st_mode)
            assert stat.S_IMODE(info.st_mode) == 0o660
            assert info.st_gid == group
            client = RunnerClient(socket_path)
            assert await client.status("r_" + "a" * 26) is None

        task = asyncio.create_task(cli.run_runner(settings))
        try:
            for _ in range(200):
                if socket_path.exists():
                    break
                await asyncio.sleep(0.01)
            await check()
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        assert not socket_path.exists()
    finally:
        for leftover in folder.iterdir():
            leftover.unlink()
        folder.rmdir()
    (options,) = built
    assert options["runtime"] == "runc"
    assert options["workspaces"] == tmp_path / "workspaces"
    assert options["runs"] == tmp_path / "runs"
    assert options["proxy_container"] == "dev-proxy"
    assert options["orchestrator_container"] == "dev-orchestrator"
    assert options["proxy_port"] == 3128
    assert options["disk_budget"] == 77 * 1024**2
    assert options["lifetime"] == 90 * 60
    assert swept == [False]  # swept once, before the socket was there to answer
    assert given == [ORCHESTRATOR_UID]
    assert options["browsers_image"] == "footfall-browsers:dev"
    assert options["images"] == {
        "python3.13": "footfall-python3.13:dev",
        "node26": "footfall-node26:dev",
    }


async def test_the_proxy_takes_its_cap_per_run_from_the_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[dict[str, Any]] = []
    real = ProxyServer

    def proxy(policy: Policy, **options: Any) -> ProxyServer:
        made.append(options)
        return real(policy, **options)

    async def serve_control(*args: Any, **options: Any) -> None:
        return None

    monkeypatch.setattr(cli, "ProxyServer", proxy)
    monkeypatch.setattr(cli, "serve_control", serve_control)
    await cli.run_proxy(Settings.from_env({"FOOTFALL_PROXY_CONNECTIONS_PER_RUN": "37"}))
    assert [options["max_per_run"] for options in made] == [37]


async def refused(port: int) -> bool:
    """Whether a connection to 127.0.0.1 at `port` is refused, so that nothing listens there."""
    try:
        _, writer = await asyncio.open_connection("127.0.0.1", port)
    except ConnectionRefusedError:
        return True
    writer.close()
    return False


async def test_the_proxy_listens_only_where_the_runner_tells_it() -> None:
    folder = short_dir()
    control = folder / "proxy.sock"
    try:
        settings = Settings.from_env({"FOOTFALL_PROXY_CONTROL": str(control)})
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        task = asyncio.create_task(cli.run_proxy(settings, port=port, allowed_uid=os.getuid()))
        try:
            for _ in range(200):
                if control.exists():
                    break
                await asyncio.sleep(0.01)
            assert stat.S_IMODE(control.lstat().st_mode) == 0o600
            # Serving the control socket, it listens on no interface, loopback included.
            assert await refused(port)
            client = ProxyControlClient(control)
            run_id = "r_" + "b" * 26
            assert await asyncio.to_thread(client.hosts, run_id) is None
            await asyncio.to_thread(client.allow, "10.89.0.7", run_id, ["example.org"])
            assert await asyncio.to_thread(client.hosts, run_id) is None  # allow opens no record
            await asyncio.to_thread(client.listen, "127.0.0.1", run_id)
            assert await asyncio.to_thread(client.hosts, run_id) == Hosts(
                reached=[], refused=[], more_refused=0
            )
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"CONNECT example.org:443 HTTP/1.1\r\nHost: example.org:443\r\n\r\n")
            answer = await reader.readline()
            writer.close()
            assert answer.startswith(b"HTTP/1.1 403")  # 127.0.0.1 has no allow list
            await asyncio.to_thread(client.revoke_run, run_id)
            assert await refused(port)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    finally:
        for leftover in folder.iterdir():
            leftover.unlink()
        folder.rmdir()


# ---------------------------------------------------------------- runs, through the orchestrator

TABLE_PERSONAS = {
    "right-to-left": ("finished", "the tester called finish", 7, "0.1234", 2),
    "skims": ("failed", "RuntimeError", 0, "0", 0),
    "one-handed": ("incomplete", "the persona ran out of actions", 12, "1.4567", 3),
}


async def phase_1_rows(run: str) -> None:
    """The rows `tests/fixtures/phase-1-table.txt` was printed from, by phase 1's footfall
    test: three personas, one failed, five findings of theirs and two of the checks'."""
    order = 0
    for persona, (status, reason, actions, cost, found) in TABLE_PERSONAS.items():
        await RunPersona.objects.filter(run_id=run, persona=persona).aupdate(
            status=status, reason=reason, actions=actions, cost_usd=Decimal(cost)
        )
        for n in range(found):
            await FindingRow.objects.acreate(
                run_id=run,
                source=persona,
                device="d",
                title=f"t{n}",
                severity="minor",
                page="/",
                order=order,
            )
            order += 1
    for n in range(2):
        await FindingRow.objects.acreate(
            run_id=run,
            source="scripted",
            device="d",
            title=f"s{n}",
            severity="major",
            page="/",
            order=order,
        )
        order += 1


async def personas_finish(run: str) -> None:
    await RunPersona.objects.filter(run_id=run).aupdate(
        status="finished", actions=3, cost_usd=Decimal("0.25")
    )
    await FindingRow.objects.acreate(
        run_id=run,
        source="low-vision",
        device="Pixel 7",
        title="The ##[error]basket total is wrong",
        severity="major",
        page="/basket",
        order=0,
    )


@contextlib.contextmanager
def orchestrator_for(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    execute: FakeExecute,
    *,
    limits: Limits = LIMITS,
    has_key: Callable[[], bool] = lambda: True,
    accounts: Accounts | None = None,
) -> Iterator[ServedInThread]:
    """An orchestrator in a thread of its own, and the settings that lead the command line to
    it, with a run waited for looked at every hundredth of a second."""
    workspaces = tmp_path / "workspaces"
    workspaces.mkdir(exist_ok=True)
    monkeypatch.setenv("FOOTFALL_WORKSPACES", str(workspaces))
    monkeypatch.setenv("FOOTFALL_RESULTS", str(tmp_path / "results"))
    monkeypatch.setattr(orchestrator_client, "POLL_SECONDS", 0.01)
    with served_in_thread(
        workspaces, execute, limits=limits, has_key=has_key, accounts=accounts
    ) as served:
        monkeypatch.setenv("FOOTFALL_ORCHESTRATOR_SOCKET", str(served.socket))
        yield served


def queued_line(printed: str) -> str:
    """The run's id, from the line `footfall run` prints first."""
    found = re.fullmatch(r"Run (r_[a-z2-7]{26}) is queued at place 1\.", printed.splitlines()[0])
    assert found is not None, printed
    return found.group(1)


def a_row(served: ServedInThread, run: str) -> Run:
    async def read() -> Run:
        return await Run.objects.aget(id=run)

    row: Run = served.call(read)
    return row


def wait_until(served: ServedInThread, run: str, state: str) -> None:
    for _ in range(1000):
        if a_row(served, run).state == state:
            return
        time.sleep(0.01)
    raise AssertionError(f"run {run} never became {state}")


@pytest.mark.usefixtures("database")
def test_run_prints_the_id_and_the_place_and_wait_prints_the_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    execute = FakeExecute(write=personas_finish)
    execute.release.set()  # each run ends as soon as it starts
    folder = two_pages(tmp_path)
    asked = [str(folder), "--model", FINISHES, "--personas", "low-vision,skims", "--all-files"]
    with orchestrator_for(tmp_path, monkeypatch, execute) as served:
        assert main(["run", *asked, "--wait"]) == 0
        printed = capsys.readouterr()
        run = queued_line(printed.out)
        lines = printed.out.splitlines()
        assert re.split(r"\s{2,}", lines[2]) == ["low-vision", "finished", "1", "3", "$0.25"]
        assert re.split(r"\s{2,}", lines[3]) == ["skims", "finished", "0", "3", "$0.25"]
        # The observations note labels the testers' text, so it stays the last line.
        assert lines[-3:] == ["The scripted checks found no problems.", "", OBSERVATIONS]
        assert f"footfall run: run {run} is finished" in printed.err
        assert a_row(served, run).state == "finished"
        # Without --wait it says where the run is and goes.
        assert main(["run", *asked]) == 0
        printed = capsys.readouterr()
        later = queued_line(printed.out)
        assert printed.out.splitlines() == [f"Run {later} is queued at place 1."]
        assert later != run
    # The orchestrator's run deleted neither workspace; the fake leaves them, as it was told.
    assert sorted(p.name for p in (tmp_path / "workspaces").iterdir()) == sorted([run, later])


@pytest.mark.usefixtures("database")
def test_results_json_is_labelled_as_observations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    execute = FakeExecute(write=personas_finish)
    execute.release.set()
    folder = two_pages(tmp_path)
    with orchestrator_for(tmp_path, monkeypatch, execute):
        assert main(["run", str(folder), "--model", FINISHES, "--all-files", "--wait"]) == 0
        run = queued_line(capsys.readouterr().out)
        assert main(["results", run, "--json"]) == 0
        printed = capsys.readouterr().out
    found = json.loads(printed)
    assert next(iter(found.items())) == ("note", OBSERVATIONS)
    assert found["run"]["id"] == run
    (finding,) = found["findings"]
    assert finding["title"] == "The ##[error]basket total is wrong"
    # A GitHub Actions job reads no command from a tester's text, yet the JSON is the same.
    assert "##[" not in printed


@pytest.mark.usefixtures("database")
def test_results_prints_the_table_without_a_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    execute = FakeExecute(write=personas_finish)
    execute.release.set()
    with orchestrator_for(tmp_path, monkeypatch, execute):
        argv = ["run", str(two_pages(tmp_path)), "--model", FINISHES, "--all-files", "--wait"]
        assert main(argv) == 0
        printed = capsys.readouterr().out
        run = queued_line(printed)
        assert main(["results", run]) == 0
        assert capsys.readouterr().out == "\n".join(printed.splitlines()[1:]) + "\n"


async def checks_find(run: str, count: int) -> None:
    for n in range(count):
        await FindingRow.objects.acreate(
            run_id=run,
            source="scripted",
            device="d",
            title=f"s{n}",
            severity="major",
            page="/",
            order=n,
        )


async def checks_find_two(run: str) -> None:
    await checks_find(run, 2)


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    ("count", "said"),
    [
        (1, "1 problem. footfall results {run} --json lists it."),
        (2, "2 problems. footfall results {run} --json lists them."),
    ],
)
def test_a_quick_run_waited_for_says_what_the_checks_found_in_place_of_a_table(
    count: int,
    said: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def write(run: str) -> None:
        await checks_find(run, count)

    execute = FakeExecute(write=write)
    execute.release.set()
    with orchestrator_for(tmp_path, monkeypatch, execute):
        argv = ["run", str(two_pages(tmp_path)), "--quick", "--all-files", "--wait"]
        assert main(argv) == 0
        printed = capsys.readouterr().out
        run = queued_line(printed)
        checks = "The scripted checks found " + said.format(run=run)
        assert printed.splitlines()[1:] == [checks]
        assert main(["results", run]) == 0
        assert capsys.readouterr().out == f"{checks}\n"


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    ("state", "mode", "reason", "found", "said"),
    [
        ("queued", "quick", "", 0, "is still queued; its results are ready once it has finished"),
        (
            "checking",
            "quick",
            "",
            0,
            "is still checking; its results are ready once it has finished",
        ),
        ("running", "full", "", 1, "is still running; its results are ready once it has finished"),
        (
            "failed",
            "quick",
            "the app's install step exited with 3",
            0,
            "failed: the app's install step exited with 3",
        ),
        (
            "failed",
            "full",
            "the day's spend ceiling of $50 was reached",
            2,
            "failed: the day's spend ceiling of $50 was reached; footfall results {run} --json "
            "lists its 2 findings",
        ),
        (
            "cancelled",
            "quick",
            "the run was cancelled",
            1,
            "was cancelled; footfall results {run} --json lists its 1 finding",
        ),
        ("cancelled", "full", "the run was cancelled", 0, "was cancelled"),
    ],
)
def test_results_says_how_a_run_that_has_not_finished_stands(
    state: str,
    mode: str,
    reason: str,
    found: int,
    said: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Such a run has no line on the scripted checks, which would say they found no problems,
    and the command exits with 1 because it has no results to show."""
    with orchestrator_for(tmp_path, monkeypatch, FakeExecute()) as served:

        async def made() -> str:
            row = await Run.objects.acreate(
                state=state,
                mode=mode,
                app_name="a",
                source=str(tmp_path),
                brief="default",
                model=FINISHES,
                cost_ceiling_usd=Decimal(1),
                reason=reason,
            )
            await checks_find(row.id, found)
            return row.id

        run = served.call(made)
        assert main(["results", run]) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.splitlines() == [f"footfall results: run {run} {said.format(run=run)}"]


async def merge_costs(run: str) -> None:
    await personas_finish(run)
    await Charge.objects.acreate(
        run_id=run,
        spender="merge",
        model="claude-opus-5-5",
        usd=Decimal("0.0712"),
        input_tokens=1,
        output_tokens=1,
        cache_read_tokens=0,
        cache_write_tokens=0,
        at=datetime.now(UTC),
    )


@pytest.mark.usefixtures("database")
def test_the_table_counts_the_merges_cost_in_its_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    execute = FakeExecute(write=merge_costs)
    execute.release.set()
    folder = two_pages(tmp_path)
    asked = [str(folder), "--model", FINISHES, "--personas", "low-vision,skims", "--all-files"]
    with orchestrator_for(tmp_path, monkeypatch, execute):
        assert main(["run", *asked, "--wait"]) == 0
        lines = capsys.readouterr().out.splitlines()
    assert re.split(r"\s{2,}", lines[4].strip()) == ["merge", "$0.07"]
    assert re.split(r"\s{2,}", lines[5].strip()) == ["total", "1", "6", "$0.57"]


@pytest.mark.usefixtures("database")
def test_footfall_test_prints_the_same_table_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The table phase 1 printed for these rows, saved from its own code before `footfall
    test` went through the orchestrator, is the table it prints now."""
    expected = (Path(__file__).parent / "fixtures" / "phase-1-table.txt").read_text()
    execute = FakeExecute(write=phase_1_rows)
    execute.release.set()
    out = tmp_path / "out"
    with orchestrator_for(tmp_path, monkeypatch, execute):
        code = main(
            [
                "test",
                str(two_pages(tmp_path)),
                "--model",
                FINISHES,
                "--personas",
                ",".join(TABLE_PERSONAS),
                "--all-files",
                "--out",
                str(out),
            ]
        )
    assert code == 1  # a persona failed, as in phase 1
    printed = capsys.readouterr()
    # Standard output is phase 1's exactly: the table, then where the results are. The place
    # in the queue, which phase 1 had no queue to give, goes to standard error.
    assert printed.out == f"{expected}The results are in {out}.\n"
    queued = r"^footfall test: Run (r_[a-z2-7]{26}) is queued at place 1\.$"
    (run,) = re.findall(queued, printed.err, re.M)
    checks = (
        f"footfall test: The scripted checks found 2 problems. footfall results {run} --json "
        "lists them."
    )
    assert printed.err.splitlines().count(checks) == 1
    assert sorted(p.name for p in out.iterdir()) == sorted(TABLE_PERSONAS)


@pytest.mark.usefixtures("database")
def test_footfall_test_writes_the_runs_own_results_to_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def write(run: str) -> None:
        await personas_finish(run)
        folder = tmp_path / "results" / run / "low-vision"
        folder.mkdir(parents=True)
        (folder / "report.json").write_text('{"note": "n"}')
        (tmp_path / "results" / run / "summary.json").write_text('{"run_id": "r"}')

    execute = FakeExecute(write=write)
    execute.release.set()
    out = tmp_path / "out"
    folder = two_pages(tmp_path)
    with orchestrator_for(tmp_path, monkeypatch, execute):
        assert (
            main(["test", str(folder), "--model", FINISHES, "--all-files", "--out", str(out)]) == 0
        )
    assert (out / "summary.json").read_text() == '{"run_id": "r"}'
    assert (out / "low-vision" / "report.json").read_text() == '{"note": "n"}'


@pytest.mark.usefixtures("database")
def test_a_failed_run_says_why_with_the_apps_last_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fail(run: str) -> None:
        reason = "seed failed with exit code 1\n\nThe app's last output:\nOSError: port in use"
        await Run.objects.filter(id=run).aupdate(state="failed", reason=reason)

    class Failing(FakeExecute):
        async def __call__(self, run: str, cancelled: asyncio.Event) -> None:
            await fail(run)

    out = tmp_path / "out"
    with orchestrator_for(tmp_path, monkeypatch, Failing()):
        argv = ["test", str(two_pages(tmp_path)), "--model", FINISHES, "--all-files"]
        assert main([*argv, "--out", str(out)]) == 1
    printed = capsys.readouterr()
    assert printed.err.splitlines()[-3:] == [
        "footfall test: seed failed with exit code 1",
        "The app's last output:",
        "| OSError: port in use",
    ]
    assert "Traceback" not in printed.err
    assert printed.out == ""  # no table, and its place went to standard error
    assert list(out.iterdir()) == []  # nothing was written, so a run can follow


@pytest.mark.parametrize(
    "argv",
    [
        ["status", "r_" + "a" * 26],
        ["results", "r_" + "a" * 26],
        ["cancel", "r_" + "a" * 26],
        ["runs"],
        ["run", "{folder}", "--model", FINISHES, "--all-files"],
        ["test", "{folder}", "--model", FINISHES, "--all-files", "--out", "{out}"],
    ],
)
def test_a_missing_orchestrator_is_one_line_naming_its_socket(
    argv: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = short_dir()
    try:
        socket_path = folder / "o.sock"
        monkeypatch.setenv("FOOTFALL_ORCHESTRATOR_SOCKET", str(socket_path))
        monkeypatch.setenv("FOOTFALL_WORKSPACES", str(tmp_path / "workspaces"))
        app = two_pages(tmp_path)
        argv = [a.format(folder=app, out=tmp_path / "out") for a in argv]
        assert main(argv) == 1
        printed = capsys.readouterr().err
        lines = [line for line in printed.splitlines() if not line.startswith("footfall test: w")]
        assert lines[-1] == (
            f"footfall {argv[0]}: the orchestrator is not running: nothing answers at {socket_path}"
        )
        assert "Traceback" not in printed
    finally:
        folder.rmdir()
    # A run it could not ask for leaves no copy of the folder behind.
    workspaces = tmp_path / "workspaces"
    assert not workspaces.exists() or list(workspaces.iterdir()) == []


@pytest.mark.usefixtures("database")
def test_a_refused_start_says_why_and_leaves_no_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    limits = Limits(1, 12, 20, 50.0, 14)
    folder = two_pages(tmp_path)
    with orchestrator_for(tmp_path, monkeypatch, FakeExecute(), limits=limits) as served:
        argv = ["run", str(folder), "--model", FINISHES, "--personas", "low-vision,skims"]
        assert main([*argv, "--all-files"]) == 1

        async def none() -> bool:
            return not await Run.objects.aexists()

        assert served.call(none)
    printed = capsys.readouterr()
    assert printed.err.splitlines()[-1] == (
        "footfall run: a run may have at most 1 personas, not 2"
    )
    assert printed.out == ""
    assert list((tmp_path / "workspaces").iterdir()) == []


@pytest.mark.usefixtures("database")
def test_the_command_leaves_unnamed_values_to_the_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sent: list[dict[str, Any]] = []
    real = OrchestratorClient.start

    async def spy(self: OrchestratorClient, **fields: Any) -> Any:
        sent.append(fields)
        return await real(self, **fields)

    monkeypatch.setattr(OrchestratorClient, "start", spy)
    folder = two_pages(tmp_path)  # its manifest names no personas
    with orchestrator_for(tmp_path, monkeypatch, FakeExecute()) as served:
        assert main(["run", str(folder), "--all-files"]) == 0
        bare = queued_line(capsys.readouterr().out)
        asked = ["--model", FINISHES, "--personas", "skims", "--cost-ceiling", "3.5"]
        assert main(["run", str(folder), "--all-files", *asked]) == 0
        named = queued_line(capsys.readouterr().out)
        # What the orchestrator made of each: the instance's model, ceiling and personas
        # for the first, and the command's for the second.
        assert a_row(served, bare).model == DEFAULT_MODEL
        assert a_row(served, named).model == FINISHES
    assert [(f["model"], f["cost_ceiling_usd"], f["personas"]) for f in sent] == [
        (None, None, []),
        (FINISHES, 3.5, ["skims"]),
    ]


@pytest.mark.usefixtures("database")
def test_run_sends_the_tested_folders_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    two_pages(tmp_path)
    monkeypatch.chdir(tmp_path)
    with orchestrator_for(tmp_path, monkeypatch, FakeExecute()) as served:
        assert main(["run", "app", "--model", FINISHES, "--all-files", "--quick"]) == 0
        run = queued_line(capsys.readouterr().out)
        source = a_row(served, run).source
    assert source == str(Path.cwd() / "app")
    assert Path(source).is_absolute()


@pytest.mark.usefixtures("database")
def test_run_sends_a_relative_fake_script_as_an_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    two_pages(tmp_path)
    shutil.copy(SCRIPTS / "finishes.json", tmp_path / "mine-4.json")
    monkeypatch.chdir(tmp_path)
    with orchestrator_for(tmp_path, monkeypatch, FakeExecute()) as served:
        assert main(["run", "app", "--model", "fake:mine-4.json", "--all-files", "--quick"]) == 0
        run = queued_line(capsys.readouterr().out)
        model = a_row(served, run).model
    assert model == f"fake:{Path.cwd() / 'mine-4.json'}"


@pytest.mark.usefixtures("database")
def test_status_cancel_and_runs_say_how_runs_stand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    execute = FakeExecute()
    folder = two_pages(tmp_path)
    with orchestrator_for(tmp_path, monkeypatch, execute) as served:
        assert main(["runs"]) == 0
        assert capsys.readouterr().out == "There are no runs yet.\n"
        argv = ["run", str(folder), "--model", FINISHES, "--personas", "low-vision,skims"]
        assert main([*argv, "--all-files"]) == 0
        run = queued_line(capsys.readouterr().out)
        wait_until(served, run, "running")

        async def fail_skims() -> None:
            await RunPersona.objects.filter(run_id=run, persona="skims").aupdate(
                status="failed", reason="Runtime\x1b[2JError"
            )

        served.call(fail_skims)
        assert main(["status", run]) == 0
        printed = capsys.readouterr().out
        assert [re.split(r"\s{2,}", line) for line in printed.splitlines()[:5]] == [
            ["run", run],
            ["state", "running"],
            ["mode", "full"],
            ["spent", "$0.00"],
            ["merge", "not run"],
        ]
        # A reason is cleaned of control characters before it is printed.
        assert re.split(r"\s{2,}", printed.splitlines()[-1]) == [
            "skims",
            "failed",
            "Runtime[2JError",
        ]
        assert "\x1b" not in printed
        assert main(["cancel", run]) == 0
        assert capsys.readouterr().out == (
            f"Run {run} is stopping; footfall status {run} says when it has.\n"
        )
        wait_until(served, run, "cancelled")
        assert main(["cancel", run]) == 0
        assert capsys.readouterr().out == f"Run {run} is cancelled.\n"
        assert main(["runs"]) == 0
        header, line = capsys.readouterr().out.splitlines()
        assert re.split(r"\s{2,}", header) == ["run", "state", "mode", "app", "created", "finished"]
        assert re.split(r"\s{2,}", line)[:4] == [run, "cancelled", "full", "Two pages"]
        assert main(["status", "r_" + "b" * 26]) == 1
        assert capsys.readouterr().err.splitlines() == [
            f"footfall status: there is no run r_{'b' * 26}"
        ]


def _with_github(
    monkeypatch: pytest.MonkeyPatch, *, created: bool, settings_url: str | None = None
) -> None:
    """An orchestrator that says whether the GitHub App exists, with nothing else behind it."""

    async def github(self: OrchestratorClient) -> App:
        return App(created, False, None, None, None, False, settings_url)

    monkeypatch.setattr(OrchestratorClient, "github", github)


def test_setup_code_writes_a_hash_into_the_web_database_and_prints_the_code(
    web_database: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FOOTFALL_WEB_DATABASE", str(web_database))
    _with_github(monkeypatch, created=False)
    assert main(["setup-code"]) == 0
    printed = capsys.readouterr()
    assert re.fullmatch(r"[2-9A-Z]{4}-[2-9A-Z]{4}-[2-9A-Z]{4}\n", printed.out)
    assert printed.err == ""
    (row,) = SetupCode.objects.all()
    typed = printed.out.strip().replace("-", "")
    assert row.code_hash == hashlib.sha256(typed.encode()).hexdigest()
    assert check(printed.out, datetime.now(UTC)) is Outcome.ACCEPTED


@pytest.mark.parametrize("installed", [True, False])
def test_setup_code_gives_no_code_once_the_app_exists(
    installed: bool,
    database: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The web database is a file that is never made: a test has one database open at a time,
    # and the orchestrator's thread has the run database.
    web_file = tmp_path / "web-4417.sqlite3"
    monkeypatch.setenv("FOOTFALL_WEB_DATABASE", str(web_file))
    monkeypatch.setenv("FOOTFALL_DOMAIN", "footfall.example")
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        fake.installations[77] = {
            "id": 77,
            "app_id": 4242,
            "account": {"id": 9001, "login": "Negroni-Venture-Studios"},
        }
        accounts = Accounts(client_for(fake), tmp_path / "keys")
        with orchestrator_for(tmp_path, monkeypatch, FakeExecute(), accounts=accounts) as served:
            served.call(lambda: accounts.create_app("c0de"))
            if installed:
                served.call(lambda: accounts.install(77))
            assert main(["setup-code"]) == 3
    captured = capsys.readouterr()
    assert captured.out == (
        "The GitHub App exists, so there is no setup code. If the domain has changed, change "
        "the App's addresses on GitHub at "
        "https://github.com/organizations/Negroni-Venture-Studios/settings/apps/footfall-test\n"
        "The App's addresses on footfall.example are:\n"
        "  Homepage URL: https://footfall.example\n"
        "  Callback URL: https://footfall.example/signin/callback\n"
        "  Setup URL: https://footfall.example/setup/installed\n"
        "  Webhook URL: https://footfall.example/github/webhook\n"
    )
    assert captured.err == ""
    assert not web_file.exists()


def test_setup_code_prints_the_apps_addresses_as_clean_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FOOTFALL_WEB_DATABASE", str(tmp_path / "web-4419.sqlite3"))
    monkeypatch.delenv("FOOTFALL_DOMAIN", raising=False)
    _with_github(
        monkeypatch,
        created=True,
        settings_url="https://github.com/settings/apps/\x1b[31mfootfall\nforged line",
    )
    assert main(["setup-code"]) == 3
    out = capsys.readouterr().out
    assert out.endswith("\n")
    assert out == (
        "The GitHub App exists, so there is no setup code. If the domain has changed, change "
        "the App's addresses on GitHub at https://github.com/settings/apps/[31mfootfall "
        "forged line\n"
    )
    monkeypatch.setenv("FOOTFALL_DOMAIN", "footfall.example")
    assert main(["setup-code"]) == 3
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 6
    assert lines[0].endswith("footfall forged line")
    assert lines[1] == "The App's addresses on footfall.example are:"
    assert lines[2].startswith("  Homepage URL: ")


def test_setup_code_prints_a_forged_domain_as_one_clean_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FOOTFALL_WEB_DATABASE", str(tmp_path / "web-4421.sqlite3"))
    _with_github(
        monkeypatch, created=True, settings_url="https://github.com/settings/apps/footfall-test"
    )
    # The setting is validated as a host name, so a forged one is handed over directly.
    forged = dataclasses.replace(
        Settings.from_env({}), domain="footfall.example\nForged line\x1b[2J"
    )
    assert commands._setup_code(argparse.Namespace(), forged) == 3
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert not [line for line in out.splitlines() if line.startswith("Forged line")]
    assert len(out.splitlines()) == 6


def test_setup_code_names_the_webhook_only_with_a_domain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FOOTFALL_WEB_DATABASE", str(tmp_path / "web-4420.sqlite3"))
    _with_github(
        monkeypatch, created=True, settings_url="https://github.com/settings/apps/footfall-test"
    )
    monkeypatch.delenv("FOOTFALL_DOMAIN", raising=False)
    assert main(["setup-code"]) == 3
    assert "Webhook URL" not in capsys.readouterr().out
    monkeypatch.setenv("FOOTFALL_DOMAIN", "footfall.example")
    assert main(["setup-code"]) == 3
    assert "  Webhook URL: https://footfall.example/github/webhook\n" in capsys.readouterr().out


def test_setup_code_waits_for_the_orchestrator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    web_file = tmp_path / "web-4418.sqlite3"
    monkeypatch.setenv("FOOTFALL_WEB_DATABASE", str(web_file))
    monkeypatch.setenv("FOOTFALL_ORCHESTRATOR_SOCKET", "/nonexistent-7714/o.sock")
    assert main(["setup-code"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("footfall setup-code: ")
    assert not web_file.exists()


def test_setup_code_says_when_the_orchestrator_refuses(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def github(self: OrchestratorClient) -> App:
        raise OrchestratorRefused("this orchestrator has no GitHub settings")

    monkeypatch.setattr(OrchestratorClient, "github", github)
    assert main(["setup-code"]) == 1
    assert capsys.readouterr().err == (
        "footfall setup-code: this orchestrator has no GitHub settings\n"
    )


@pytest.mark.parametrize("found", ["nothing", "an empty file"])
def test_setup_code_fails_cleanly_until_the_web_process_has_made_its_database(
    found: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`footfall setup` asks again until it succeeds, while `footfall web` makes and migrates
    the database. It never makes or migrates the database itself."""
    file = tmp_path / "web-6620.sqlite3"
    if found == "an empty file":
        file.touch()
    monkeypatch.setenv("FOOTFALL_WEB_DATABASE", str(file))
    _with_github(monkeypatch, created=False)
    try:
        assert main(["setup-code"]) == 1
    finally:
        forget_the_database()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == [
        "footfall setup-code: the web database, which FOOTFALL_WEB_DATABASE names, is not "
        "ready yet (OperationalError). footfall web makes it when it starts."
    ]
    assert file.exists() is (found == "an empty file")
    if file.exists():
        with contextlib.closing(sqlite3.connect(file)) as opened:
            tables = opened.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            assert tables.fetchall() == []


def _with_doctor(monkeypatch: pytest.MonkeyPatch, checks: list[Check]) -> None:
    async def doctor(self: OrchestratorClient) -> list[Check]:
        return checks

    monkeypatch.setattr(OrchestratorClient, "doctor", doctor)


def test_doctor_prints_a_line_for_each_check_and_exits_0_when_all_passed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _with_doctor(monkeypatch, [Check("Alpha", True, "fine"), Check("Beta", True, "fine")])
    assert main(["doctor"]) == 0
    assert capsys.readouterr().out == "ok    Alpha: fine\nok    Beta: fine\n"


def test_doctor_prints_a_passing_check_with_no_detail_as_its_name_alone(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _with_doctor(monkeypatch, [Check("Alpha", True, ""), Check("Beta", False, "")])
    assert main(["doctor"]) == 1
    assert capsys.readouterr().out == "ok    Alpha\nFAIL  Beta\n"


def test_doctor_prints_the_detail_of_a_failure_and_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _with_doctor(monkeypatch, [Check("Alpha", True, "fine"), Check("Beta", False, "it broke")])
    assert main(["doctor"]) == 1
    assert capsys.readouterr().out == "ok    Alpha: fine\nFAIL  Beta: it broke\n"


def test_doctor_cleans_what_it_prints(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _with_doctor(monkeypatch, [Check("Beta", False, "line one\n##[error]two\x1b[31m")])
    assert main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    assert "\x1b" not in out
    assert "##[" not in out


def test_doctor_fails_when_the_orchestrator_is_not_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FOOTFALL_ORCHESTRATOR_SOCKET", str(tmp_path / "none.sock"))
    assert main(["doctor"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("footfall doctor: ")


def test_status_prints_the_apps_last_output_inert() -> None:
    status = RunStatus(
        run_id="r_" + "c" * 26,
        state="failed",
        reason=(
            "the copy of the app for skims did not answer /healthz within 2 seconds\n\n"
            "The app's last output:\nListening\n::warning::tail-marker\n##[error]legacy"
        ),
        mode="full",
        place=None,
        merge_status="not run",
        cost_usd=0.0,
        personas=[],
    )
    printed = commands._status_text(status)
    assert "reason  the copy of the app for skims did not answer /healthz within 2 seconds" in (
        printed
    )
    assert printed.splitlines()[-4:] == [
        "The app's last output:",
        "| Listening",
        "| ::warning::tail-marker",
        "| ## [error]legacy",
    ]
    assert not any(line.startswith("::") for line in printed.splitlines())


def test_a_run_id_that_is_not_one_is_a_setting_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["status", "../../etc/passwd"])
    assert stopped.value.code == 2
    assert "is not a run id" in capsys.readouterr().err


@pytest.mark.usefixtures("database")
def test_stopping_footfall_test_while_it_waits_cancels_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    execute = FakeExecute()
    folder = two_pages(tmp_path)
    with orchestrator_for(tmp_path, monkeypatch, execute) as served:

        async def running() -> bool:
            return await Run.objects.filter(state="running").aexists()

        def stop_once_running() -> None:
            for _ in range(1000):
                if served.call(running):
                    os.kill(os.getpid(), signal.SIGTERM)
                    return
                time.sleep(0.01)

        stopper = threading.Thread(target=stop_once_running)
        stopper.start()
        try:
            argv = ["test", str(folder), "--model", FINISHES, "--all-files"]
            assert main([*argv, "--out", str(tmp_path / "out")]) == 130
        finally:
            stopper.join()
        printed = capsys.readouterr()
        assert printed.out == ""  # `footfall test`'s standard output is only phase 1's
        found = re.search(r"^footfall test: Run (r_[a-z2-7]{26}) is queued", printed.err, re.M)
        assert found is not None
        run = found[1]
        wait_until(served, run, "cancelled")
    assert execute.events[run].is_set()


@pytest.mark.usefixtures("database")
def test_results_out_writes_the_export_of_a_run_that_is_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def write(run: str) -> None:
        await personas_finish(run)
        (tmp_path / "results" / run).mkdir(parents=True)
        (tmp_path / "results" / run / "summary.json").write_text('{"run_id": "r-8812"}')

    execute = FakeExecute(write=write)
    folder = two_pages(tmp_path)
    out = tmp_path / "exported"
    with orchestrator_for(tmp_path, monkeypatch, execute) as served:
        assert main(["run", str(folder), "--model", FINISHES, "--all-files"]) == 0
        run = queued_line(capsys.readouterr().out)
        wait_until(served, run, "running")
        # Not over yet, so not all its results are there to write.
        assert main(["results", run, "--out", str(out)]) == 1
        assert capsys.readouterr().err.splitlines() == [
            f"footfall results: run {run} is still running; its results can be written once "
            "it is over"
        ]
        assert not out.exists()
        served.soon(execute.release.set)
        wait_until(served, run, "finished")
        assert main(["results", run, "--out", str(out)]) == 0
        assert capsys.readouterr().out == f"The results are in {out}.\n"
    assert (out / "summary.json").read_text() == '{"run_id": "r-8812"}'


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("source", ["gone", "relative"])
def test_results_out_refuses_a_run_whose_tested_folder_it_cannot_find(
    source: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gone = tmp_path / "checkout-5521"
    recorded = "checkouts/app-5521" if source == "relative" else str(gone)
    out = tmp_path / "exported"
    with orchestrator_for(tmp_path, monkeypatch, FakeExecute()) as served:

        async def made() -> str:
            row = await Run.objects.acreate(
                state="finished",
                mode="quick",
                app_name="a",
                source=recorded,
                brief="default",
                model=FINISHES,
                cost_ceiling_usd=Decimal(1),
            )
            return row.id

        run = served.call(made)
        assert main(["results", run, "--out", str(out)]) == 1
    printed = capsys.readouterr().err
    (line,) = printed.splitlines()
    assert line.startswith("footfall results: ")
    if source == "relative":
        assert '"checkouts/app-5521", not an absolute path' in line
    else:
        # The folder is named, cut short as every name from the disk is.
        assert f'tested, "{str(gone)[:60]}' in line
        assert "is no longer there" in line
    assert "Traceback" not in printed
    assert not out.exists()


_PYTHON_REFERENCE = "ghcr.io/negroni-venture-studios/footfall-python3.13:build-0123456789ab"
_NODE_REFERENCE = "ghcr.io/negroni-venture-studios/footfall-node26@sha256:" + "a" * 64
_BROWSERS_REFERENCE = "ghcr.io/negroni-venture-studios/footfall-browsers:build-0123456789ab"


def test_the_runner_takes_its_images_from_the_environment() -> None:
    settings = Settings.from_env(
        {
            "FOOTFALL_BROWSERS_IMAGE": _BROWSERS_REFERENCE,
            "FOOTFALL_PYTHON_IMAGE": _PYTHON_REFERENCE,
            "FOOTFALL_NODE_IMAGE": _NODE_REFERENCE,
        }
    )
    assert settings.browsers_image == _BROWSERS_REFERENCE
    assert settings.python_image == _PYTHON_REFERENCE
    assert settings.node_image == _NODE_REFERENCE


def test_the_images_default_to_the_development_tags() -> None:
    settings = Settings.from_env({})
    assert (settings.browsers_image, settings.python_image, settings.node_image) == (
        "footfall-browsers:dev",
        "footfall-python3.13:dev",
        "footfall-node26:dev",
    )


@pytest.mark.parametrize(
    "value",
    [
        "Footfall:dev",
        "--privileged",
        "img;rm -rf /",
        " ",
        "",
        "img@sha256:abc",
        "img:",
        "img:.dev",
        "img:-dev",
        "img:" + "a" * 129,
        "img@sha256:" + "A" * 64,
        "registry:5000/img",
        "img/",
        "/img",
        "a//b",
        "a..b",
        "img:dev\n",
        "a" * 256,
        "a" * 256 + ":v",
        "a" * 256 + "@sha256:" + "0" * 64,
    ],
)
@pytest.mark.parametrize(
    "name", ["FOOTFALL_BROWSERS_IMAGE", "FOOTFALL_PYTHON_IMAGE", "FOOTFALL_NODE_IMAGE"]
)
def test_an_image_that_is_not_a_reference_is_refused(name: str, value: str) -> None:
    with pytest.raises(SettingsError, match=name):
        Settings.from_env({name: value})


@pytest.mark.parametrize(
    "value",
    [
        "img",
        "a/b-c/d_e:1.2",
        "a__b",
        "a.b--c",
        "img:" + "a" * 128,
        "img:Dev_1",
        "a" * 255,
        "a" * 255 + ":v",
        "img:_x@sha256:" + "0" * 64,
        # A release's reference, which the production compose file gives the runner.
        "ghcr.io/negroni-venture-studios/footfall-browsers:0.3.0@sha256:" + "b" * 64,
    ],
)
def test_a_docker_image_reference_is_accepted(value: str) -> None:
    assert Settings.from_env({"FOOTFALL_NODE_IMAGE": value}).node_image == value


class _Stopped(Exception):
    pass


async def test_the_runner_starts_the_images_its_settings_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[dict[str, Any]] = []

    def recording(*args: Any, **options: Any) -> RunnerService:
        built.append(options)
        raise _Stopped

    monkeypatch.setattr(cli, "RunnerService", recording)
    settings = Settings.from_env(
        {
            "FOOTFALL_BROWSERS_IMAGE": _BROWSERS_REFERENCE,
            "FOOTFALL_PYTHON_IMAGE": _PYTHON_REFERENCE,
            "FOOTFALL_NODE_IMAGE": _NODE_REFERENCE,
        }
    )
    with pytest.raises(_Stopped):
        await cli.run_runner(settings)
    (options,) = built
    assert options["browsers_image"] == _BROWSERS_REFERENCE
    assert options["images"] == {"python3.13": _PYTHON_REFERENCE, "node26": _NODE_REFERENCE}


def test_the_web_process_will_not_start_without_a_domain(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("FOOTFALL_DOMAIN", raising=False)
    monkeypatch.setenv("FOOTFALL_SECRET_KEY", "k" * 60)
    assert main(["web"]) == 2
    captured = capsys.readouterr()
    assert "FOOTFALL_DOMAIN" in captured.err
    assert "k" * 60 not in captured.out + captured.err


def test_the_web_process_will_not_start_on_a_short_secret_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = "q7Zx9" * 9 + "q7Zx"  # 49 characters, five different ones
    assert len(key) == 49
    monkeypatch.setenv("FOOTFALL_DOMAIN", "footfall.example")
    monkeypatch.setenv("FOOTFALL_SECRET_KEY", key)
    assert main(["web"]) == 2
    captured = capsys.readouterr()
    assert "FOOTFALL_SECRET_KEY" in captured.err
    assert key not in captured.out + captured.err
    # The message spells the rule out; these keep it in step with the check.
    assert f"at least {cli.MIN_SECRET_KEY_LENGTH} characters" in captured.err
    assert f"at least {cli.MIN_SECRET_KEY_DISTINCT} different ones" in captured.err


def test_the_web_process_will_not_start_on_a_key_of_one_character(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = "x" * 50
    monkeypatch.setenv("FOOTFALL_DOMAIN", "footfall.example")
    monkeypatch.setenv("FOOTFALL_SECRET_KEY", key)
    assert main(["web"]) == 2
    captured = capsys.readouterr()
    assert "FOOTFALL_SECRET_KEY" in captured.err
    assert key not in captured.out + captured.err


def test_the_web_process_will_not_start_without_a_secret_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FOOTFALL_DOMAIN", "footfall.example")
    monkeypatch.delenv("FOOTFALL_SECRET_KEY", raising=False)
    served: list[Any] = []

    async def serve(self: Any, *args: Any, **options: Any) -> None:
        served.append(self.config)

    monkeypatch.setattr("uvicorn.Server.serve", serve)
    assert main(["web"]) == 2
    assert capsys.readouterr().err.splitlines() == [
        "footfall web: FOOTFALL_SECRET_KEY must be set, to at least 50 characters "
        "with at least 5 different ones"
    ]
    assert served == []


@pytest.fixture
def web_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """What `footfall web` needs to start, with its database in the test's own folder, and
    the default connection put back afterwards. Returns where the database goes."""
    file = tmp_path / "web-5521.sqlite3"
    monkeypatch.setenv("FOOTFALL_DOMAIN", "footfall.example")
    monkeypatch.setenv("FOOTFALL_SECRET_KEY", "q7Zx9" * 10)
    monkeypatch.setenv("FOOTFALL_WEB_DATABASE", str(file))
    try:
        yield file
    finally:
        forget_the_database()


def tables_in(file: Path) -> set[str]:
    with contextlib.closing(sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True)) as opened:
        found = opened.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        return {name for (name,) in found.fetchall()}


@pytest.mark.usefixtures("web_settings")
def test_the_web_process_serves_its_config_when_both_are_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    served: list[Any] = []

    async def serve(self: Any, *args: Any, **options: Any) -> None:
        served.append(self.config)

    monkeypatch.setattr("uvicorn.Server.serve", serve)
    assert main(["web"]) == 0
    assert [(config.host, config.port) for config in served] == [("0.0.0.0", 8000)]  # noqa: S104


def test_the_web_process_sweeps_when_it_starts_and_every_hour(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from footfall.web.server import serve, web_config

    count = [0]

    def swept() -> None:
        count[0] += 1

    after: list[int] = []

    async def serving(self: Any, *args: Any, **options: Any) -> None:
        for _ in range(400):
            if count[0] >= 3:
                break
            await asyncio.sleep(0.005)
        after.append(count[0])

    monkeypatch.setattr("uvicorn.Server.serve", serving)

    async def run() -> int:
        await serve(web_config(), every=0.01, sweep=swept)
        stopped = count[0]
        await asyncio.sleep(0.05)
        return count[0] - stopped

    assert asyncio.run(run()) == 0
    assert after[0] >= 3


def test_a_failed_sweep_is_logged_by_its_class_and_the_next_still_runs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from footfall.web.server import serve, web_config

    runs = [0]

    def swept() -> None:
        runs[0] += 1
        if runs[0] == 1:
            raise DatabaseError("/srv/zed-marker-31")

    async def serving(self: Any, *args: Any, **options: Any) -> None:
        for _ in range(400):
            if runs[0] >= 2:
                break
            await asyncio.sleep(0.005)

    monkeypatch.setattr("uvicorn.Server.serve", serving)
    with caplog.at_level(logging.DEBUG):
        asyncio.run(serve(web_config(), every=0.01, sweep=swept))
    assert runs[0] >= 2
    assert "DatabaseError" in caplog.text
    assert "zed-marker-31" not in caplog.text


def test_the_sweep_runs_once_an_hour() -> None:
    import inspect

    from footfall.web.server import serve

    assert inspect.signature(serve).parameters["every"].default == 3600


@pytest.fixture
def access_log() -> Iterator[logging.Logger]:
    """Uvicorn's access logger, with the filters it had put back afterwards."""
    logger = logging.getLogger("uvicorn.access")
    before = list(logger.filters)
    logger.filters.clear()
    try:
        yield logger
    finally:
        logger.filters[:] = before


@pytest.mark.usefixtures("web_settings")
def test_the_web_process_logs_no_code_from_an_address(
    monkeypatch: pytest.MonkeyPatch,
    access_log: logging.Logger,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Uvicorn's access log holds each request's path with its query, where GitHub puts the
    sign-in's code and state. The record is built as Uvicorn's h11 protocol builds it."""
    from uvicorn.protocols.utils import get_client_addr, get_path_with_query_string

    scope: Any = {
        "client": ("172.18.0.4", 51000),
        "raw_path": b"/signin/callback",
        "query_string": b"code=SECRETCODE&state=SECRETSTATE",
    }

    async def serve(self: Any, *args: Any, **options: Any) -> None:
        access_log.info(
            '%s - "%s %s HTTP/%s" %d',
            get_client_addr(scope),
            "GET",
            get_path_with_query_string(scope),
            "1.1",
            302,
        )

    monkeypatch.setattr("uvicorn.Server.serve", serve)
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        assert main(["web"]) == 0
    (line,) = [r.getMessage() for r in caplog.records if r.name == "uvicorn.access"]
    assert line == '172.18.0.4:51000 - "GET /signin/callback HTTP/1.1" 302'
    assert "SECRET" not in caplog.text


@pytest.mark.usefixtures("no_umask")
def test_the_web_process_makes_and_migrates_its_own_database_before_it_serves(
    web_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found: list[set[str]] = []

    async def serve(self: Any, *args: Any, **options: Any) -> None:
        found.append(tables_in(web_settings))

    monkeypatch.setattr("uvicorn.Server.serve", serve)
    assert main(["web"]) == 0
    (tables,) = found
    assert {"django_migrations", "web_setupcode"} <= tables
    assert {name for name in tables if name.startswith("runs_")} == set()
    assert stat.S_IMODE(web_settings.stat().st_mode) == 0o600
    assert main(["web"]) == 0  # a database that is there is opened and brought up to date
    assert found[1] == tables


@pytest.mark.usefixtures("no_umask")
def test_the_web_process_deletes_every_session_past_its_end_as_it_starts(
    web_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def serve(self: Any, *args: Any, **options: Any) -> None:
        return None

    monkeypatch.setattr("uvicorn.Server.serve", serve)
    assert main(["web"]) == 0  # makes the database
    with contextlib.closing(sqlite3.connect(web_settings)) as opened, opened:
        opened.executemany(
            "INSERT INTO web_personsession (session_key, session_data, expire_date, person) "
            "VALUES (?, '', ?, NULL)",
            [("ended", "2026-01-01 00:00:00"), ("live", "2999-01-01 00:00:00")],
        )
    found: list[list[str]] = []

    async def look(self: Any, *args: Any, **options: Any) -> None:
        with contextlib.closing(sqlite3.connect(f"{web_settings.as_uri()}?mode=ro", uri=True)) as f:
            found.append([key for (key,) in f.execute("SELECT session_key FROM web_personsession")])

    monkeypatch.setattr("uvicorn.Server.serve", look)
    assert main(["web"]) == 0
    assert found == [["live"]]


def test_the_web_process_will_not_serve_without_its_database(
    web_settings: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    served: list[Any] = []

    async def serve(self: Any, *args: Any, **options: Any) -> None:
        served.append(self.config)

    monkeypatch.setattr("uvicorn.Server.serve", serve)
    web_settings.symlink_to(web_settings.parent / "elsewhere.sqlite3")
    assert main(["web"]) == 1
    assert capsys.readouterr().err.splitlines() == [
        "footfall web: could not make the web database, which FOOTFALL_WEB_DATABASE names "
        "(OperationalError)"
    ]
    assert served == []
    assert not (web_settings.parent / "elsewhere.sqlite3").exists()
