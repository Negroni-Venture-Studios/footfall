"""The documentation tells one story, from setting Footfall up to working on its code.

These tests hold the structure that docs/specs/2026-12-10-documentation-design.md sets out. The
wording is the writers' own; the tests check that each document is where the story needs it.
"""

import pathlib
import re

import pytest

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


def desc(chart: str) -> str:
    found = re.search(r"<desc[^>]*>(.*?)</desc>", read(f"docs/diagrams/{chart}.svg"), re.DOTALL)
    assert found
    return found[1]


@pytest.mark.parametrize("chart", ("cost", "bugs-found", "memory"))
def test_measured_runs_shows_each_chart(chart: str) -> None:
    text = read("docs/measured-runs.md")
    assert f"images/diagrams/{chart}-light.svg" in text
    assert f"images/diagrams/{chart}-dark.svg" in text


@pytest.mark.parametrize("chart", ("cost", "bugs-found"))
def test_every_figure_a_new_chart_gives_is_in_measured_runs(chart: str) -> None:
    text = read("docs/measured-runs.md")
    for figure in re.findall(r"\$?\d[\d,]*(?:\.\d+)?", desc(chart)):
        assert figure in text, figure


def test_the_memory_chart_gives_phase_2s_peaks() -> None:
    for peak in ("2,098", "67", "392", "113", "110", "28"):
        assert peak in desc("memory"), peak


def test_security_says_where_gvisor_differs_and_no_note_is_left() -> None:
    section = read("docs/security.md").split("## Where gVisor differs from Linux")[1]
    section = section.split("\n## ")[0]
    for difference in ("name service", "fork bomb", "file://", "nodev"):
        assert difference in section
    assert not (DOCS / "notes").exists()
    for path in (ROOT / "tests").rglob("*.py"):
        if path != pathlib.Path(__file__):
            assert "gvisor-differences" not in path.read_text(), path.name


SHOTS = ("run", "runs", "settings", "audit", "signin", "setup")
PICTURE = re.compile(
    r'<source media="\(prefers-color-scheme: dark\)" srcset="([^"]+)">\s*'
    r'<img alt="([^"]+)" src="([^"]+)">'
)


def test_every_screenshot_is_shown_with_its_dark_copy_and_alt_text() -> None:
    shown = {}
    for path in [ROOT / "README.md", *DOCS.glob("*.md")]:
        for dark, alt, light in PICTURE.findall(path.read_text()):
            if "/screenshots/" in light:
                assert dark == light.replace("-light.png", "-dark.png"), path.name
                assert len(alt) > 40, path.name
                shown[light.rsplit("/", 1)[1]] = path.name
    assert {f"{name}-light.png" for name in SHOTS} <= set(shown)


def test_every_label_using_footfall_quotes_is_on_a_page() -> None:
    templates = (ROOT / "footfall" / "web" / "templates").rglob("*.html")
    pages = "\n".join(path.read_text() for path in templates)
    labels = re.findall(r"\*\*([^*]+)\*\*", read("docs/using-footfall.md"))
    assert labels
    for label in labels:
        # The whole text of an element, as test_deploy_guide.py checks the guide's labels.
        assert re.search(rf"(?:>|%\}}){re.escape(label)}(?:<|\{{%)", pages), label
