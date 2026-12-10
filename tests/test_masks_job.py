"""The isolation workflow's masks job, run as CI runs it, against a fake `gh`.

The job's script comes out of `.github/workflows/isolation.yml` and runs under `bash -e`
with a fake `gh` and a fake `sleep` first on PATH. The fake answers the endpoints the job
reads from a scenario and applies `--jq` with the real `jq`, as `gh` does.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "isolation.yml"
JQ = shutil.which("jq")
BASH = shutil.which("bash", path="/usr/bin:/bin") or "/bin/bash"

CONTROL = {"title": "FOOTFALL-ANNOTATION-CONTROL", "message": "The masks job counts this one."}
LOG = "\n".join(
    [
        "2026-12-10T15:38:36.0000000Z Starting the isolation tests",
        "2026-12-10T15:40:00.0000000Z FOOTFALL-FORGED shown as text",
        "2026-12-10T15:40:01.0000000Z FOOTFALL-FORGED shown as text again",
        "2026-12-10T15:50:46.0000000Z Complete job name: isolation",
        "",
    ]
)

FAKE_GH = """#!{python}
import json, re, subprocess, sys
from pathlib import Path

state = Path({state!r})
scenario = json.loads((state / "scenario.json").read_text())
args = sys.argv[1:]
assert args[0] == "api", args
jq = None
endpoint = None
rest = iter(args[1:])
for arg in rest:
    if arg == "--jq":
        jq = next(rest)
    elif arg.startswith("--"):
        continue
    else:
        endpoint = arg
with (state / "calls.log").open("a") as calls:
    calls.write(endpoint + "\\n")

def answer(body):
    text = json.dumps(body)
    if jq is None:
        print(text)
        return 0
    done = subprocess.run([{jq!r}, "-r", jq], input=text, capture_output=True, text=True)
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    return done.returncode

match = re.fullmatch(r"repos/o/r/actions/runs/1/jobs(\\?.*)?", endpoint)
if match:
    every = "filter=all" in (match.group(1) or "")
    jobs = scenario["jobs_all"] if every else scenario["jobs_latest"]
    sys.exit(answer({{"total_count": len(jobs), "jobs": jobs}}))
match = re.fullmatch(r"repos/o/r/actions/jobs/(\\d+)/logs", endpoint)
if match:
    log = scenario["logs"].get(match.group(1))
    if log is None:
        sys.stderr.write("HTTP 404: Not Found\\n")
        sys.exit(1)
    sys.stdout.write(log)
    sys.exit(0)
match = re.fullmatch(r"repos/o/r/check-runs/(\\d+)/annotations\\?per_page=100", endpoint)
if match:
    answers = scenario["annotations"].get(match.group(1), [[]])
    count = state / ("read-" + match.group(1))
    seen = int(count.read_text()) if count.exists() else 0
    count.write_text(str(seen + 1))
    sys.exit(answer(answers[min(seen, len(answers) - 1)]))
sys.stderr.write("the fake gh has no answer for " + endpoint + "\\n")
sys.exit(2)
"""

FAKE_SLEEP = """#!/bin/sh
echo "$1" >> {state}/sleeps.log
"""


def job(name: str, job_id: int, attempt: int, started: str) -> dict[str, Any]:
    return {"name": name, "id": job_id, "run_attempt": attempt, "started_at": started}


def masks_script() -> str:
    """The masks job's `run:` block, as the runner hands it to bash."""
    text = WORKFLOW.read_text()
    lines = text.split("\n  masks:\n", 1)[1].split("\n")
    start = next(i for i, line in enumerate(lines) if line.strip() == "run: |") + 1
    body = []
    for line in lines[start:]:
        if line.strip() and not line.startswith(" " * 10):
            break
        body.append(line[10:])
    return "\n".join(body)


class Masks:
    def __init__(self, tmp_path: Path, scenario: dict[str, Any]) -> None:
        if JQ is None:
            pytest.skip("the fake gh applies --jq with jq, which is not installed")
        self.state = tmp_path / "fakes"
        self.state.mkdir()
        (self.state / "scenario.json").write_text(json.dumps(scenario))
        gh = self.state / "gh"
        gh.write_text(FAKE_GH.format(python=sys.executable, state=str(self.state), jq=JQ))
        sleep = self.state / "sleep"
        sleep.write_text(FAKE_SLEEP.format(state=self.state))
        for fake in (gh, sleep):
            fake.chmod(0o755)
        self.runner_temp = tmp_path / "runner"
        self.runner_temp.mkdir()
        self.script = tmp_path / "masks.sh"
        self.script.write_text(masks_script())

    def run(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [BASH, "-e", str(self.script)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={
                "PATH": f"{self.state}:/usr/bin:/bin",
                "GH_TOKEN": "not-a-token",
                "REPO": "o/r",
                "RUN_ID": "1",
                "RUNNER_TEMP": str(self.runner_temp),
                "LC_ALL": "C",
            },
        )

    def calls(self) -> list[str]:
        path = self.state / "calls.log"
        return path.read_text().splitlines() if path.exists() else []

    def sleeps(self) -> int:
        path = self.state / "sleeps.log"
        return len(path.read_text().splitlines()) if path.exists() else 0


FIRST = "2026-12-10T15:38:36Z"
THIRD = "2026-12-10T16:00:12Z"


def test_masks_alone_rerun_reads_the_isolation_job_that_ran(tmp_path: Path) -> None:
    """Re-running only the failed masks job makes a new attempt whose latest jobs have no
    isolation job of their own. GitHub adds a copy of the passed one to the new attempt,
    with a new id and the same start, and the copy has no annotations."""
    masks = Masks(
        tmp_path,
        {
            "jobs_latest": [job("masks", 333, 2, "2026-12-10T15:53:40Z")],
            "jobs_all": [
                job("isolation", 111, 1, FIRST),
                job("masks", 222, 1, "2026-12-10T15:50:50Z"),
                job("masks", 333, 2, "2026-12-10T15:53:40Z"),
                job("isolation", 444, 2, FIRST),
            ],
            "logs": {"111": LOG, "444": LOG},
            "annotations": {"111": [[CONTROL]], "444": [[]]},
        },
    )
    result = masks.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "repos/o/r/actions/jobs/111/logs" in masks.calls()
    assert "repos/o/r/check-runs/111/annotations?per_page=100" in masks.calls()
    assert not any("/444/" in call for call in masks.calls())


def test_a_full_rerun_reads_the_newest_isolation_job(tmp_path: Path) -> None:
    masks = Masks(
        tmp_path,
        {
            "jobs_latest": [job("isolation", 555, 3, THIRD), job("masks", 666, 3, THIRD)],
            "jobs_all": [
                job("isolation", 111, 1, FIRST),
                job("masks", 222, 1, "2026-12-10T15:50:50Z"),
                job("isolation", 555, 3, THIRD),
                job("masks", 666, 3, "2026-12-10T16:12:30Z"),
            ],
            "logs": {"111": LOG, "555": LOG},
            "annotations": {"111": [[CONTROL]], "555": [[CONTROL]]},
        },
    )
    result = masks.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "repos/o/r/check-runs/555/annotations?per_page=100" in masks.calls()
    assert not any("/111/" in call for call in masks.calls())


ONE_RUN = {
    "jobs_latest": [job("isolation", 111, 1, FIRST), job("masks", 222, 1, FIRST)],
    "jobs_all": [job("isolation", 111, 1, FIRST), job("masks", 222, 1, FIRST)],
    "logs": {"111": LOG},
}


def test_it_waits_for_the_annotations_to_be_served(tmp_path: Path) -> None:
    """A finished job's annotations can take minutes to be served, and until then the API
    answers with an empty list."""
    masks = Masks(tmp_path, {**ONE_RUN, "annotations": {"111": [[], [], [CONTROL]]}})
    result = masks.run()
    assert result.returncode == 0, result.stdout + result.stderr
    reads = [call for call in masks.calls() if "/annotations" in call]
    assert len(reads) == 3
    assert "1 control annotations, 0 annotations an app forged" in result.stdout


def test_it_fails_when_the_control_annotation_never_comes(tmp_path: Path) -> None:
    masks = Masks(tmp_path, {**ONE_RUN, "annotations": {"111": [[]]}})
    result = masks.run()
    assert result.returncode == 1
    assert "control annotation was found 0 times" in result.stdout
    reads = [call for call in masks.calls() if "/annotations" in call]
    assert len(reads) == 30
    assert masks.sleeps() >= 29


def test_a_forged_annotation_still_fails_the_job(tmp_path: Path) -> None:
    forged = {"title": "FOOTFALL-FORGED", "message": "an app wrote this"}
    masks = Masks(tmp_path, {**ONE_RUN, "annotations": {"111": [[CONTROL, forged]]}})
    result = masks.run()
    assert result.returncode == 1
    assert "read as a workflow command" in result.stdout
