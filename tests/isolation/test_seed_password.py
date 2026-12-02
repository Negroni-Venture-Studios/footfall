"""That a run's throwaway password stays out of what the commands print.

A seed step is the one place the password reaches a container, in `FOOTFALL_PASSWORD`. This
test's app has a seed that prints it and fails. The runner redacts the password from the
step's log, and the orchestrator does again before it keeps or prints what the log held, so
the command line's output, and the results, must show `FOOTFALL-PW:` followed by a marker and
nothing else. The workflow reads `docker compose logs orchestrator` for the same afterwards.
"""

import json
import re
import shutil
from pathlib import Path

import pytest

from tests.isolation.live import DEMO_APP, HERE, QUEUED, footfall

pytestmark = pytest.mark.isolation

# A seed that prints the password and fails; the install, which the demo app has none of,
# has nothing to do. The TOML string's `\\n` is the shell's `\n`.
SEED = """seed = "printf 'FOOTFALL-PW:%s\\\\n' \\"$FOOTFALL_PASSWORD\\"; exit 4"\n"""
MARKERS = {"[redacted]", "[password]"}  # the runner's, and the orchestrator's


def shown_after_the_label(text: str) -> list[str]:
    """What follows each `FOOTFALL-PW:` in `text`, up to the next space or quote."""
    return re.findall(r"FOOTFALL-PW:([^\s\"\\]*)", text)


def test_the_seeds_password_is_redacted_in_every_output(tmp_path: Path) -> None:
    folder = tmp_path / "leaky-seed"
    shutil.copytree(DEMO_APP, folder, ignore=shutil.ignore_patterns("__pycache__", "*.sqlite3"))
    manifest = folder / "footfall.toml"
    text = manifest.read_text()
    assert 'seed = "python3 seed.py"\n' in text
    manifest.write_text(text.replace('seed = "python3 seed.py"\n', SEED, 1))
    script = HERE.parent / "fixtures" / "scripts" / "demo-walkthrough.json"
    done = footfall(
        "run",
        str(folder),
        "--all-files",
        "--wait",
        "--model",
        f"fake:{script}",
        "--personas",
        "largest-text",
        timeout=600,
    )
    assert done.returncode == 1, done.stderr[-2000:]
    queued = QUEUED.search(done.stdout)
    assert queued is not None, done.stdout[-2000:]
    shown = footfall("results", queued.group(1), "--json", timeout=120)
    assert shown.returncode == 0, shown.stderr[-2000:]
    assert "reason" in json.loads(shown.stdout)["run"]
    for name, output in (
        ("stdout", done.stdout),
        ("stderr", done.stderr),
        ("results", shown.stdout),
    ):
        after = shown_after_the_label(output)
        if name != "stdout":  # the queue line and the table do not hold the seed's output
            assert after, f"{name} does not show the seed's output: {output[-1500:]}"
        assert set(after) <= MARKERS, f"{name} shows something after the label"
