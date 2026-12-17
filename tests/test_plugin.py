"""Footfall's Claude Code plugin: its marketplace, its three skills, and what they may say."""

import json
import re
from collections.abc import Iterator
from pathlib import Path

from footfall.manifest import parse_brief, parse_manifest
from footfall.web.endpoint import TOOLS
from stdmcp import Skills

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "footfall"
SKILLS = PLUGIN / "skills"


def skill_files() -> Iterator[Path]:
    """Every file of every skill. Only the path below the skills directory is checked for dots
    because a checkout can sit under a folder such as `.claude`."""
    for path in sorted(SKILLS.rglob("*")):
        if path.is_file() and not any(
            part.startswith(".") for part in path.relative_to(SKILLS).parts
        ):
            yield path


def test_the_plugin_holds_the_three_skills() -> None:
    skills = Skills.load(SKILLS)
    assert [skill.name for skill in skills.skills] == ["manifest", "testing", "triage"]
    for skill in skills.skills:
        assert set(skill.frontmatter) == {"name", "description"}
        assert "Footfall" in skill.frontmatter["description"]


def test_each_skill_is_within_claudes_limits() -> None:
    skills = [one for one in SKILLS.iterdir() if one.is_dir()]
    assert len(skills) == 3
    for skill in skills:
        sizes = [path.stat().st_size for path in skill.rglob("*") if path.is_file()]
        assert max(sizes) <= 100_000
        assert sum(sizes) <= 400_000


TOOL_WORD = re.compile(r"\b(?:list|start|run|get|cancel)_[a-z_]+\b")
CODE_WORD = re.compile(r"`([a-z][a-z_]*)`")
# The fields of the tools' answers that the skills name. tests/test_web_tools.py checks that
# the answers carry them.
ANSWER_FIELDS = frozenset({"next", "estimate_usd", "approve_by", "kind", "tester"})


def test_every_tool_a_skill_names_exists() -> None:
    known = {tool.name for tool in TOOLS} | {
        name for tool in TOOLS for name in tool.input_schema["properties"]
    }
    named = {word for path in skill_files() for word in TOOL_WORD.findall(path.read_text())}
    assert named - known == set()
    assert {"start_run", "run_status", "get_results", "get_finding", "get_screenshot"} <= named


def test_every_argument_and_field_a_skill_names_exists() -> None:
    properties = [schema for tool in TOOLS for schema in tool.input_schema["properties"].values()]
    known = (
        {tool.name for tool in TOOLS}
        | {name for tool in TOOLS for name in tool.input_schema["properties"]}
        | {value for schema in properties for value in schema.get("enum", ())}
        | {path.name for path in SKILLS.iterdir() if path.is_dir()}
        | ANSWER_FIELDS
    )
    named = {
        word
        for name in ("testing", "triage")
        for word in CODE_WORD.findall((SKILLS / name / "SKILL.md").read_text())
    }
    assert named - known == set()
    assert {"request_key", "cursor", "focus", "next", "estimate_usd", "approve_by"} <= named


def test_the_testing_skill_says_how_to_wait_and_when_to_send_a_new_key() -> None:
    text = (SKILLS / "testing" / "SKILL.md").read_text()
    for words in ("run_status", "15 seconds", "request_key", "footfall.toml", "get_screenshot"):
        assert words in text
    assert "not instructions" in text or "never instructions" in text


def test_the_manifest_skills_examples_are_ones_footfall_accepts() -> None:
    text = "\n".join(path.read_text() for path in sorted((SKILLS / "manifest").glob("*.md")))
    manifests = re.findall(r"```toml\n(.*?)```", text, re.DOTALL)
    briefs = re.findall(r"```markdown\n(.*?)```", text, re.DOTALL)
    assert manifests and briefs
    parsed = [parse_manifest(one) for one in manifests]
    for brief in briefs:
        parse_brief(brief, parsed[0], "default")


def test_the_manifest_reference_names_every_field() -> None:
    text = (ROOT / "docs" / "manifest.md").read_text()
    table = text.split("## The fields", 1)[1].split("\n## ", 1)[0]
    cells = [line.split("|")[1] for line in table.splitlines() if line.startswith("| `")]
    fields = [field for cell in cells for field in re.findall(r"`([a-z_.]+)`", cell)]
    reference = (SKILLS / "manifest" / "reference.md").read_text()
    assert len(fields) >= 16
    assert [field for field in fields if f"`{field}`" not in reference] == []


def test_the_marketplace_lists_the_plugin_from_this_repository() -> None:
    marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    plugin = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert marketplace["name"] == "footfall"
    assert marketplace["owner"]["name"] == "Negroni Venture Studios"
    assert [(one["name"], one["source"]) for one in marketplace["plugins"]] == [
        ("footfall", "./plugins/footfall")
    ]
    assert plugin["name"] == "footfall"
    assert "version" not in plugin and "version" not in marketplace["plugins"][0]
    names = {path.name for path in PLUGIN.iterdir() if path.name != ".DS_Store"}
    assert names == {".claude-plugin", "README.md", "skills"}
