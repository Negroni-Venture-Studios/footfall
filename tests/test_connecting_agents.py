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
TEMPLATES = "\n".join(
    path.read_text() for path in (ROOT / "footfall" / "web" / "templates").rglob("*.html")
)
ADDRESS = "https://footfall.yourcompany.com/mcp"


def doc() -> str:
    return (ROOT / "docs" / "connecting-agents.md").read_text()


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


def test_the_plugin_commands_name_this_repositorys_plugin() -> None:
    marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    plugin = marketplace["plugins"][0]["name"]
    text = doc()
    assert "claude plugin marketplace add Negroni-Venture-Studios/footfall" in text
    assert f"claude plugin install {plugin}@{marketplace['name']}" in text


def test_every_footfall_label_it_quotes_is_on_a_page() -> None:
    text = doc()
    for label in (
        "Tokens",
        "Make the token",
        "Start and read runs",
        "Approve",
        "Agents",
        "Allowed clients",
        "Revoke",
    ):
        assert f"**{label}**" in text, label
        assert label in TEMPLATES or label in LABELS.values(), label


def test_every_tool_it_names_exists() -> None:
    named = set(TOOL_WORD.findall(doc()))
    known = {tool.name for tool in TOOLS}
    assert named, "the document names no tool"
    assert named <= known, named - known
