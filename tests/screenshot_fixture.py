"""The recorded run that the documentation's screenshots show.

A full run of Tiny Tasks on the droplet on 10 December 2026. The files in
`tests/fixtures/screenshots/` are the orchestrator's replies to `runs_for`, `run_page`,
`settings`, and `audit_log`. The repository, the logins, and the App's name are replaced.
Settings holds Footfall's defaults, and the audit log leaves out the two setting changes
that would contradict them. The testers' own screenshots are left out because the
framed run page shows none of them. Footfall's client reads each reply with its own
parsing, so the screenshots show what Footfall shows.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from footfall.orchestrator.client import (
    AuditPage,
    RunListing,
    RunPage,
    SettingsView,
    parse_audit_page,
    parse_run_page,
    parse_runs,
    parse_settings,
)

FIXTURE = Path(__file__).parent / "fixtures" / "screenshots"
RUN_ID = "r_av3t2krecs74yrh32fugudf6a3"


@dataclass(frozen=True)
class Recorded:
    """The recorded run's replies as Footfall reads them."""

    runs: list[RunListing]
    page: RunPage
    settings: SettingsView
    audit: AuditPage


def _reply(name: str) -> object:
    return json.loads((FIXTURE / f"{name}.json").read_text(encoding="utf-8"))


def load() -> Recorded:
    return Recorded(
        runs=parse_runs(_reply("runs")),
        page=parse_run_page(_reply("run")),
        settings=parse_settings(_reply("settings")),
        audit=parse_audit_page(_reply("audit")),
    )
