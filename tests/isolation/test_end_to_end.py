"""`footfall run --wait` from start to finish in the dev stack, with a scripted model.

It runs the real commands in the orchestrator container, whose service answers on its socket,
against the demo app as the stack mounts it, at /repo/demo-app with the repository's .git, so
the copy is git's and needs no `--all-files`. Two personas on two engines sign in, walk the
app and report, and the scripted checks load its pages. The fake model gives the fake merge
client, which groups findings with one title, so the merge needs no model either. The
workflow measures each container's memory meanwhile, and `test_docker_host.py` checks
afterwards, on the host, that nothing labelled with the run is left.
"""

import json
import time
from pathlib import Path
from typing import Any

import pytest

from tests.isolation.live import (
    DEMO_APP,
    HERE,
    QUEUED,
    WORKSPACES,
    ProxyLog,
    footfall,
    record_result,
)

pytestmark = pytest.mark.isolation

SCRIPT = HERE.parent / "fixtures" / "scripts" / "demo-walkthrough.json"
PERSONAS = ("largest-text", "low-vision")
# Bug 12 in demo-app/BUGS.md: the settings page throws a JavaScript error, which only the
# scripted checks see, since they read the browser's console.
CONSOLE_ERRORS = "The page logged errors to the console"
WAY_BACK = "The settings page has no way back to the list"  # what the script's testers report


def test_footfall_run_tests_the_demo_app_end_to_end(tmp_path: Path, proxy_log: ProxyLog) -> None:
    done = footfall(
        "run",
        str(DEMO_APP),
        "--wait",
        "--model",
        f"fake:{SCRIPT}",
        "--personas",
        ",".join(PERSONAS),
        timeout=900,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    assert "--all-files" not in done.stderr
    queued = QUEUED.search(done.stdout)
    assert queued is not None, done.stdout[-2000:]
    run_id = queued.group(1)
    record_result("end-to-end", {"run_id": run_id})

    shown = footfall("results", run_id, "--json", timeout=120)
    assert shown.returncode == 0, shown.stderr[-2000:]
    results: dict[str, Any] = json.loads(shown.stdout)
    run = results["run"]
    assert (run["id"], run["state"], run["mode"]) == (run_id, "finished", "full")
    assert run["personas"] == list(PERSONAS)
    assert [(p["persona"], p["status"]) for p in results["personas"]] == [
        (persona, "finished") for persona in PERSONAS
    ]

    # The scripted checks found bug 12, on the settings page.
    findings = results["findings"]
    assert any(
        f["source"] == "scripted" and f["title"] == CONSOLE_ERRORS and f["page"] == "/settings"
        for f in findings
    ), findings
    for persona in PERSONAS:
        assert [f["title"] for f in findings if f["source"] == persona] == [WAY_BACK], persona
    # The export, which `footfall results --out` writes in footfall test's layout. Each
    # persona's trace has the page it ended each step on: /settings opened rather than the
    # sign-in page, so the account the seed step made worked.
    out = tmp_path / "results"
    exported = footfall("results", run_id, "--out", str(out), timeout=120)
    assert exported.returncode == 0, exported.stderr[-2000:]
    for persona in PERSONAS:
        steps = [
            json.loads(line) for line in (out / persona / "trace.jsonl").read_text().splitlines()
        ]
        assert [(s["tool"], s["path_after"]) for s in steps] == [
            ("go", "/settings"),
            ("go", "/"),
            ("finish", "/"),
        ]
        shots = sorted(p.name for p in (out / persona / "screenshots").iterdir())
        assert len(shots) >= 3, shots
    # The merge, which needed no model, grouped findings with one title: the two personas'.
    assert run["merge_status"] == "merged"
    assert results["groups"], results["groups"]
    way_back = [g for g in results["groups"] if g["title"] == WAY_BACK]
    assert len(way_back) == 1 and len(way_back[0]["findings"]) == len(PERSONAS), results["groups"]

    # The orchestrator writes no mask command, which `docker compose logs` would prefix and so
    # print in clear. (`test_seed_password.py` shows the password itself stays out.)
    for text in (done.stdout, done.stderr, shown.stdout, shown.stderr, exported.stdout):
        assert "::add-mask::" not in text

    # The run's workspace is gone too, which the orchestrator deletes as the run ends.
    deadline = time.monotonic() + 60
    while (WORKSPACES / run_id).exists() and time.monotonic() < deadline:
        time.sleep(1)
    assert not (WORKSPACES / run_id).exists()
    # The demo app names no egress and no assets, so nothing in the run asked the proxy for
    # anything: not the app, and not the browsers, whose calls to Google the policy stops.
    assert proxy_log.all_decisions() == []
