"""The documentation tells one story, from setting Footfall up to working on its code.

These tests hold the structure that docs/specs/2026-12-10-documentation-design.md sets out. The
wording is the writers' own; the tests check that each document is where the story needs it.
"""

import itertools
import json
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


WORK = ["design.md", "plans/", "specs/"]
INDEX = [
    ("Setting it up", ["deploy-digitalocean.md", "configuration.md"]),
    ("Using it", ["using-footfall.md"]),
    ("Connecting your agents", ["connecting-agents.md"]),
    ("Testing your app", ["manifest.md", "personas.md"]),
    ("What runs find and what they cost", ["measured-runs.md"]),
    ("Keeping it safe", ["security.md"]),
    ("How it works", ["architecture.md"]),
    ("Working on Footfall", ["../CONTRIBUTING.md", "../AGENTS.md", "../images/README.md", *WORK]),
]


def test_the_index_tells_the_story_in_order_and_links_every_document() -> None:
    text = read("docs/README.md")
    assert re.findall(r"^## (.+)$", text, re.MULTILINE) == [title for title, _ in INDEX]
    for title, links in INDEX:
        section = text.split(f"## {title}\n")[1].split("\n## ")[0]
        for link in links:
            assert f"]({link})" in section, (title, link)
    listed = {link for _, links in INDEX for link in links}
    assert {p.name for p in DOCS.glob("*.md")} - {"README.md"} <= listed


def test_the_readme_leads_with_a_run_and_the_server() -> None:
    text = read("README.md")
    headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
    assert headings[:4] == ["How it works", "Run it for your team", "Test your app", "Status"]
    assert text.index("screenshots/run-light.png") < text.index("## How it works")
    assert "](docs/deploy-digitalocean.md)" in text and "](docs/README.md)" in text
    team = text.split("## Run it for your team")[1].split("\n## ")[0]
    assert "](docs/connecting-agents.md)" in team
    assert "docker compose exec" not in text


def test_contributing_runs_the_development_stack_with_its_own_commands() -> None:
    text = read("CONTRIBUTING.md")
    assert "](deploy/dev/compose.yaml)" in text
    assert "FOOTFALL_RUNTIME=runc" in text
    compose = read("deploy/dev/compose.yaml").splitlines()
    header = itertools.takewhile(lambda line: line.startswith("#"), compose)
    commands = [line[4:] for line in header if line.startswith("#   ")]
    assert len(commands) == 5
    for command in commands:
        assert command in text, command


def test_the_designs_table_lists_every_document_there_is() -> None:
    table = read("docs/design.md").split("### Documentation")[1].split("\n\n")[2]
    listed = set(re.findall(r"`docs/([\w-]+\.md)`", table))
    assert {p.name for p in DOCS.glob("*.md")} <= listed
    assert listed - {p.name for p in DOCS.glob("*.md")} == set()


def test_the_design_says_where_the_plugin_is_for() -> None:
    design = read("docs/design.md")
    paragraph = next(p for p in design.split("\n\n") if "published as a Claude Code plugin" in p)
    assert "continuous integration" in paragraph
    assert "cloud sessions" not in paragraph


RUN = json.loads(read("tests/fixtures/screenshots/run.json"))
NUMBERS = {"Two": 2, "Three": 3, "Four": 4, "Five": 5, "Six": 6}
# A tester may draw the delete control as the multiplication sign it shows.
DELETE = re.compile("(?i)delete|\N{MULTIPLICATION SIGN}")
TINY = re.compile(r"(?i)tiny|16x16")
DUE_DATES = re.compile(r"(?i)due dates?")
CUT_OFF = re.compile(r"(?i)cut off|clipped")


def _sentences_by_persona() -> dict[str, list[str]]:
    persona = {t["description"]: t["persona"] for t in RUN["testers"]}
    found = [f for g in RUN["groups"] for f in g["findings"]] + RUN["ungrouped"]
    said: dict[str, list[str]] = {}
    for f in found:
        if f["tester"] in persona:
            text = " ".join(f.get(k) or "" for k in ("title", "actual"))
            said.setdefault(persona[f["tester"]], []).extend(re.split(r"(?<=[.!?])\s+", text))
    return said


def test_bug_8_on_10_december_counts_every_persona_that_called_delete_tiny() -> None:
    tiny = {
        who
        for who, sentences in _sentences_by_persona().items()
        if any(DELETE.search(s) and TINY.search(s) for s in sentences)
    }
    row = next(r for r in read("docs/measured-runs.md").splitlines() if r.startswith("| 8. "))
    cell = row.strip("|").split("|")[-1].strip()
    assert NUMBERS[cell.split()[0]] == len(tiny), (cell, sorted(tiny))


def test_only_the_runs_since_phase_1_had_a_daily_ceiling() -> None:
    text = read("docs/measured-runs.md")
    for sentence in re.split(r"(?<=\.)\s+", text):
        if "$50 a day" in sentence:
            assert "27 November" not in sentence and not sentence.startswith("Each ran"), sentence


def test_the_due_dates_line_gives_a_text_size_every_reporter_had() -> None:
    persona = {t["persona"]: t["description"] for t in RUN["testers"]}
    sizes = {
        (re.search(r"(\d+)% text", persona[who]) or [None, "100"])[1]
        for who, sentences in _sentences_by_persona().items()
        if any(DUE_DATES.search(s) and CUT_OFF.search(s) for s in sentences)
    }
    lines = read("docs/measured-runs.md").splitlines()
    line = next(x for x in lines if "due dates are cut off" in x)
    stated = re.search(r"At (\d+)% text", line)
    assert stated is None or sizes == {stated[1]}, (line, sizes)


def test_the_merged_report_says_which_groups_footfall_caused() -> None:
    text = read("docs/measured-runs.md")
    after = text.split("| Usability | Cosmetic | The settings page is nearly empty | 4 | 0 |")[1]
    paragraph = after.strip().split("\n\n")[0]
    assert "Mark done changed the wrong task" in paragraph
    assert "(#what-the-runs-found-in-footfall)" in paragraph


@pytest.mark.parametrize("name", ["README.md", "docs/README.md"])
def test_the_overview_caption_says_when_the_unbuilt_parts_arrive(name: str) -> None:
    text = read(name)
    caption = text.split("overview-light.svg")[1].split("</picture>")[1].strip().split("\n")[0]
    assert "phase 5" in caption and "phase 4" not in caption, caption


def test_the_guide_gives_both_ways_a_reached_ceiling_stops_a_run() -> None:
    assert "await self._refuse_a_reached_ceiling(by)" in read("footfall/orchestrator/server.py")
    assert "over.reason_before_start" in read("footfall/orchestrator/run.py")
    paragraphs = read("docs/using-footfall.md").split("\n\n")
    paragraph = next(p for p in paragraphs if "ceiling for the day" in p)
    assert "refuses" in paragraph and "queue" in paragraph, paragraph
