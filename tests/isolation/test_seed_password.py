"""That a run's throwaway password and authenticator secret stay out of what the commands print.

A seed step is the one place the password and the secret reach a container, in
`FOOTFALL_PASSWORD` and `FOOTFALL_TOTP_SECRET`. This test's app asks for a code after the
password, and has a seed that prints both and fails. The runner redacts them from the step's
log, and the orchestrator does again before it keeps or prints what the log held, so the
command line's output, and the results, must show `FOOTFALL-PW:` and `FOOTFALL-TOTP:` each
followed by a marker and nothing else. The workflow reads every service's log for the same
afterwards.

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

# A seed that prints the password and the secret and fails; the install, which the demo app
# has none of, has nothing to do. The TOML string's `\\n` is the shell's `\n`.
SEED = (
    """seed = "printf 'FOOTFALL-PW:%s\\\\nFOOTFALL-TOTP:%s\\\\n' """
    """\\"$FOOTFALL_PASSWORD\\" \\"$FOOTFALL_TOTP_SECRET\\"; exit 4"\n"""
)
CODE = 'code_label = "Authenticator code"\n'
MARKERS = {"[redacted]", "[password]"}  # the runner's, and the orchestrator's


LABELLED = re.compile(r"FOOTFALL-(PW|TOTP):([^\s\"\\]*)")


def shown_after_the_label(text: str, label: str) -> list[str]:
    """What follows each `FOOTFALL-<label>:` in `text`, up to the next space or quote."""
    return [value for name, value in LABELLED.findall(text) if name == label]


def cut(text: str) -> str:
    """`text` with whatever follows each label cut, for a failure's message."""
    return LABELLED.sub(r"FOOTFALL-\1:[cut]", text)


def test_the_seeds_password_and_secret_are_redacted_in_every_output(tmp_path: Path) -> None:
    folder = tmp_path / "leaky-seed"
    shutil.copytree(DEMO_APP, folder, ignore=shutil.ignore_patterns("__pycache__", "*.sqlite3"))
    manifest = folder / "footfall.toml"
    text = manifest.read_text()
    assert 'seed = "python3 seed.py"\n' in text
    assert 'submit = "Sign in"\n' in text
    text = text.replace('seed = "python3 seed.py"\n', SEED, 1)
    manifest.write_text(text.replace('submit = "Sign in"\n', 'submit = "Sign in"\n' + CODE, 1))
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
        for label in ("PW", "TOTP"):
            after = shown_after_the_label(output, label)
            if name != "stdout":  # the queue line and the table do not hold the seed's output
                seen = len(after)
                assert seen > 0, f"{name} lacks the seed's {label}: {cut(output)[-1500:]}"
            leaked = sum(1 for value in after if value not in MARKERS)
            assert leaked == 0, f"{name} shows {leaked} values after {label} that are not a marker"
