"""docs/connecting-agents.md: what a person copies from it has to work against this Footfall.

A command, a label, or a tool name the document gets wrong leaves an agent without Footfall and
with no error that says why, so each is checked against the code or the plugin it names.
"""

import json
import re
from pathlib import Path

from footfall.orchestrator.instance_settings import LABELS
from footfall.web.endpoint import TOOLS
from tests.test_plugin import TOOL_WORD

ROOT = Path(__file__).resolve().parent.parent
PAGES = ROOT / "footfall" / "web" / "templates" / "footfall"
ADDRESS = "https://footfall.yourcompany.com/mcp"


def doc() -> str:
    return (ROOT / "docs" / "connecting-agents.md").read_text()


def section(title: str) -> str:
    return doc().split(f"\n## {title}\n")[1].split("\n## ")[0]


def test_the_document_leads_with_the_connector() -> None:
    text = doc()
    assert re.findall(r"^## (.+)$", text, re.MULTILINE) == [
        "Add Footfall to Claude",
        "Claude Code in a terminal",
        "Scripts and continuous integration",
        "Footfall's skills",
        "After Footfall is updated",
        "Fixing problems",
    ]
    assert ADDRESS in text.split("\n## ")[1]


def test_the_mcp_json_example_reads_the_token_from_the_environment() -> None:
    blocks = re.findall(r"```json\n(.*?)```", doc(), re.DOTALL)
    config = json.loads(next(block for block in blocks if "mcpServers" in block))
    assert config == {
        "mcpServers": {
            "footfall": {
                "type": "http",
                "url": ADDRESS,
                "headers": {"Authorization": "Bearer ${FOOTFALL_TOKEN}"},
            }
        }
    }


def test_the_document_holds_no_token() -> None:
    text = doc()
    assert not re.search(r"footfall_[A-Za-z0-9_-]{8,}", text)
    assert "--header" not in text


def test_a_server_you_add_takes_the_connectors_place() -> None:
    # Claude Code's own servers outrank a claude.ai connector at the same address, which
    # /mcp then lists as hidden. A committed .mcp.json does that for everyone in the project.
    text = doc()
    assert "twice" not in section("Claude Code in a terminal")
    assert "takes the connector's place" in section("Claude Code in a terminal")
    assert "takes the connector's place" in section("Scripts and continuous integration")
    rows = [line for line in section("Fixing problems").splitlines() if line.startswith("| ")]
    assert any("as failed" in row and "`FOOTFALL_TOKEN`" in row for row in rows), rows
    assert any("as hidden" in row and "reset-project-choices" in row for row in rows), rows
    assert "Skills over MCP" in text


def test_the_plugin_commands_name_this_repositorys_plugin() -> None:
    marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    plugin = marketplace["plugins"][0]["name"]
    manifest = json.loads(
        (ROOT / "plugins" / plugin / ".claude-plugin" / "plugin.json").read_text()
    )
    repository = manifest["repository"].removeprefix("https://github.com/")
    text = doc()
    assert f"claude plugin marketplace add {repository}" in text
    assert f"claude plugin install {plugin}@{marketplace['name']}" in text


def test_every_footfall_label_it_quotes_is_on_its_page() -> None:
    text = doc()
    for label, page in (
        ("Tokens", "tokens.html"),
        ("Make the token", "tokens.html"),
        ("Start and read runs", "tokens.html"),
        ("Revoke", "tokens.html"),
        ("Approve", "consent.html"),
        ("Agents", "settings.html"),
        ("Save", "settings.html"),
    ):
        assert f"**{label}**" in text, label
        # The whole text of an element on that page, as test_deploy_guide.py checks the guide's.
        html = (PAGES / page).read_text()
        assert re.search(rf"(?:>|%\}}){re.escape(label)}(?:<|\{{%)", html), (label, page)
    assert "**Allowed clients**" in text
    assert LABELS["allowed_clients"] == "Allowed clients"


def test_every_tool_it_names_exists() -> None:
    named = set(TOOL_WORD.findall(doc()))
    known = {tool.name for tool in TOOLS}
    assert named, "the document names no tool"
    assert named <= known, named - known
