"""docs/configuration.md describes every setting the code reads and every file on the server.

The code is the source: the table in footfall/__main__.py's docstring, the values Settings holds,
and the pins in deploy/compose.yaml. A setting added there and not here fails a test.
"""

import ast
import re
from pathlib import Path

from footfall.orchestrator.instance_settings import (
    DEFAULT_ACTIONS,
    ENVIRONMENT,
    LABELS,
    MOST_ACTIONS,
    PERSON_DAY_CEILING_USD,
)
from footfall.orchestrator.settings import load_limits
from footfall.runner.spec import MAX_PERSONAS
from footfall.spend import MOST_DOLLARS
from footfall.tester.model import DEFAULT_MODEL

ROOT = Path(__file__).resolve().parent.parent
DOCUMENT = (ROOT / "docs" / "configuration.md").read_text()
MAIN = ROOT / "footfall" / "__main__.py"


def docstring_rows() -> list[str]:
    docstring = ast.get_docstring(ast.parse(MAIN.read_text())) or ""
    return re.findall(r"^\| `FOOTFALL_[A-Z0-9_]+` \| [^|]+ \|", docstring, re.MULTILINE)


def test_every_setting_in_the_docstring_is_in_the_reference() -> None:
    rows = docstring_rows()
    assert len(rows) >= 20
    lines = DOCUMENT.splitlines()
    for row in rows:
        assert any(line.startswith(row + " ") for line in lines), row


def test_the_run_cost_ceiling_is_in_the_services_table() -> None:
    assert any(
        line.startswith("| `FOOTFALL_RUN_COST_CEILING_USD` | `12` | ")
        for line in DOCUMENT.splitlines()
    )


def test_every_value_in_settings_is_described() -> None:
    for label in LABELS.values():
        assert label in DOCUMENT, label
    for name in ENVIRONMENT.values():
        assert f"`{name}`" in DOCUMENT, name
    assert "$25" in DOCUMENT


def test_the_files_on_the_server_are_described() -> None:
    compose = (ROOT / "deploy" / "compose.yaml").read_text()
    pins = sorted(set(re.findall(r"\$\{(FOOTFALL_[A-Z]+_PIN):-\}", compose)))
    assert len(pins) == 4
    for name in (
        "footfall.env",
        "version.env",
        "FOOTFALL_DOMAIN",
        "FOOTFALL_SERVER_ADDRESSES",
        "FOOTFALL_SECRET_KEY",
        "FOOTFALL_VERSION",
        "FOOTFALL_REF",
        "FOOTFALL_COMMIT",
        *pins,
    ):
        assert f"`{name}`" in DOCUMENT, name


def test_the_footfall_commands_own_settings_are_described() -> None:
    for name in ("FOOTFALL_REF", "FOOTFALL_HOME", "FOOTFALL_BIN"):
        assert f"`{name}`" in DOCUMENT, name
    assert "--build" in DOCUMENT


def test_it_says_runc_is_never_for_a_server() -> None:
    assert "`FOOTFALL_RUNTIME=runc`" in DOCUMENT
    assert "never" in DOCUMENT.split("`FOOTFALL_RUNTIME=runc`", 1)[1].split("\n", 1)[0]


def test_it_links_what_footfall_never_logs_and_the_seed_steps_settings() -> None:
    assert "](security.md" in DOCUMENT
    assert "](manifest.md" in DOCUMENT


def test_the_document_has_no_dashes_for_prose() -> None:
    assert chr(0x2014) not in DOCUMENT
    assert chr(0x2013) not in DOCUMENT


def settings_defaults() -> dict[str, str]:
    """The Default column of the table under Settings, by its label."""
    section = DOCUMENT.split("\n## Settings\n", 1)[1].split("\n## ", 1)[0]
    rows = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 3 and cells[0] in LABELS.values():
            rows[cells[0]] = cells[1]
    return rows


def test_the_settings_defaults_are_the_codes() -> None:
    limits = load_limits({})
    defaults = settings_defaults()
    assert defaults[LABELS["model"]] == f"`{DEFAULT_MODEL}`"
    assert defaults[LABELS["personas_per_run"]] == (
        f"{limits.personas_per_run}, at most {MAX_PERSONAS}"
    )
    assert defaults[LABELS["personas_at_once"]] == str(limits.personas_at_once)
    assert defaults[LABELS["queued_runs"]] == str(limits.queued_runs)
    assert defaults[LABELS["max_actions"]] == f"{DEFAULT_ACTIONS}, at most {MOST_ACTIONS}"
    assert defaults[LABELS["run_ceiling_usd"]] == (
        f"${limits.run_ceiling_usd:.0f}, from $0.01 to ${MOST_DOLLARS:,.0f}"
    )
    assert defaults[LABELS["day_ceiling_usd"]] == f"${limits.day_ceiling_usd:.0f}"
    assert defaults[LABELS["retention_days"]] == str(limits.retention_days)
    assert f"Each person also has a daily ceiling of ${PERSON_DAY_CEILING_USD}." in DOCUMENT
