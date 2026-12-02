"""That a run's throwaway password stays out of what the commands print.

A seed step is the one place the password reaches a container, in `FOOTFALL_PASSWORD`. This
test's app has a seed that prints it and fails. The runner redacts the password from the
step's log, and the orchestrator does again before it keeps or prints what the log held, so
the command line's output, and the results, must show `FOOTFALL-PW:` followed by a marker and
nothing else. The workflow reads every service's log for the same afterwards.

A failed assertion prints the values it compares and the message it is given. Each assertion
here compares a count or a code, and each message has whatever follows the label cut, so that
a failure never prints a password that leaked.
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


LABELLED = re.compile(r"FOOTFALL-PW:([^\s\"\\]*)")


def shown_after_the_label(text: str) -> list[str]:
    """What follows each `FOOTFALL-PW:` in `text`, up to the next space or quote."""
    return LABELLED.findall(text)


def cut(text: str) -> str:
    """`text` with whatever follows each `FOOTFALL-PW:` cut, for a failure's message."""
    return LABELLED.sub("FOOTFALL-PW:[cut]", text)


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
    code = done.returncode
    assert code == 1, cut(done.stderr)[-2000:]
    queued = QUEUED.search(done.stdout)
    assert queued is not None, cut(done.stdout)[-2000:]
    shown = footfall("results", queued.group(1), "--json", timeout=120)
    code = shown.returncode
    assert code == 0, cut(shown.stderr)[-2000:]
    has_reason = "reason" in json.loads(shown.stdout)["run"]
    assert has_reason
    for name, output in (
        ("stdout", done.stdout),
        ("stderr", done.stderr),
        ("results", shown.stdout),
    ):
        after = shown_after_the_label(output)
        if name != "stdout":  # the queue line and the table do not hold the seed's output
            seen = len(after)
            assert seen > 0, f"{name} does not show the seed's output: {cut(output)[-1500:]}"
        leaked = sum(1 for value in after if value not in MARKERS)
        assert leaked == 0, f"{name} shows {leaked} values after the label that are not a marker"
