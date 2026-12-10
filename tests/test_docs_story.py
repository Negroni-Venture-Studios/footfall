"""The documentation tells one story, from setting Footfall up to working on its code.

These tests hold the structure that docs/specs/2026-12-10-documentation-design.md sets out. The
wording is the writers' own; the tests check that each document is where the story needs it.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"


def read(path: str) -> str:
    return (ROOT / path).read_text()


def test_no_document_is_named_after_a_phase() -> None:
    assert not list(DOCS.glob("phase-*.md"))


def test_measured_runs_dates_each_run_and_names_the_recorded_one() -> None:
    text = read("docs/measured-runs.md")
    for day in ("27 November 2026", "2 December 2026", "10 December 2026"):
        assert day in text
    assert "r_av3t2krecs74yrh32fugudf6a3" in text
    headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
    assert headings[:4] == ["What the runs found", "What they cost", "Memory", "Time"]
