"""docs/deploy-digitalocean.md quotes commands and buttons that exist.

A person follows the guide click by click. A button renamed on a page, or a command renamed on
the server, would leave them stuck at that step.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUIDE = (ROOT / "docs" / "deploy-digitalocean.md").read_text()
TEMPLATES = "\n".join(
    path.read_text() for path in (ROOT / "footfall" / "web" / "templates").rglob("*.html")
)
COMMAND = (ROOT / "deploy" / "footfall").read_text()


def test_the_guide_names_each_command_it_relies_on() -> None:
    for command in (
        "cloud-init status --wait",
        "sudo footfall setup",
        "sudo footfall doctor",
        "sudo footfall update",
        "sudo footfall version",
    ):
        assert command in GUIDE, command
    for name in ("setup", "doctor", "update", "version"):
        assert re.search(rf"^  {name} ", COMMAND, re.MULTILINE), name


def test_the_guide_pastes_the_cloud_init_file_from_github() -> None:
    address = (
        "https://raw.githubusercontent.com/Negroni-Venture-Studios/footfall/main/"
        "deploy/cloud-init.yaml"
    )
    assert address in GUIDE
    assert "**Startup scripts (Free)**" in GUIDE


def test_the_guide_opens_the_firewall_and_asks_for_both_records() -> None:
    for text in ("80", "443", "`AAAA`", "`A`", "**Public IPv6 address**"):
        assert text in GUIDE, text


def test_every_footfall_label_the_guide_quotes_is_on_a_page() -> None:
    for label in (
        "Continue",
        "Use this organisation",
        "Use my own account",
        "Create the App on GitHub",
        "Install the App on GitHub",
        "Sign in with GitHub",
        "Add the key",
        "Start the run",
        "Approve",
    ):
        assert f"**{label}**" in GUIDE, label
        # The label is a whole element's text, after a tag or a template tag such as an icon.
        assert re.search(rf"(?:>|%\}}){re.escape(label)}(?:<|\{{%)", TEMPLATES), label


def test_the_guide_takes_both_kinds_of_owner() -> None:
    assert "organisation" in GUIDE
    assert "your own account" in GUIDE
    assert "](manifest.md#an-example)" in GUIDE


def test_the_guide_shows_the_memory_chart_from_the_architecture() -> None:
    architecture = (ROOT / "docs" / "architecture.md").read_text()
    chart = re.search(
        r"<picture>\n(?:(?!</picture>).*\n)*?.*memory-light\.svg.*\n</picture>", architecture
    )
    assert chart
    assert chart[0] in GUIDE


def test_the_guide_points_the_app_at_its_logo() -> None:
    logo = "design/logo/footfall-icon-campari.png"
    assert (ROOT / "docs" / logo).is_file()
    assert logo in GUIDE


def test_the_guide_has_no_dashes_for_prose() -> None:
    assert chr(0x2014) not in GUIDE
    assert chr(0x2013) not in GUIDE


def agents_section() -> str:
    text = (ROOT / "AGENTS.md").read_text()
    heading = "\n## Setting Footfall up with someone\n"
    assert heading in text
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def test_agents_md_has_a_setup_section_an_agent_can_follow() -> None:
    section = agents_section()
    assert "](docs/deploy-digitalocean.md)" in section
    assert "footfall setup-code" in section
    steps = re.findall(r"^## (\d+)\. ", GUIDE, re.MULTILINE)
    assert steps == [str(n) for n in range(1, 9)]
    numbered = re.findall(r"^(\d+)\. ", section, re.MULTILINE)
    assert numbered == steps


def test_the_last_step_connects_an_agent() -> None:
    step = GUIDE.split("\n## 8. Connect your agents\n")[1].split("\n## ")[0]
    assert "](connecting-agents.md#add-footfall-to-claude)" in step
    section = agents_section()
    assert re.search(r"^8\. \*\*Connect their agents\.\*\*", section, re.MULTILINE)
    assert "](docs/connecting-agents.md)" in section
    assert "arrives in phase 4" not in section
    assert "eight steps" in section
    step8 = next(line for line in section.splitlines() if line.startswith("8. "))
    assert "Team or Enterprise" in step8 and "connected" in step8


def test_the_designs_setup_list_ends_with_connecting_an_agent() -> None:
    design = (ROOT / "docs" / "design.md").read_text()
    steps = design.split("### Setup guided by an agent")[1].split("\n### ")[0]
    numbered = re.findall(r"^(\d+)\. (.+)$", steps, re.MULTILINE)
    assert [n for n, _ in numbered] == [str(n) for n in range(1, 9)]
    assert "Anthropic key" in numbered[4][1] and "footfall doctor" in numbered[5][1]
    assert "manifest" in numbered[6][1]
    assert "connector" in numbered[7][1]


def test_the_setup_section_comes_after_the_commands() -> None:
    text = (ROOT / "AGENTS.md").read_text()
    headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
    assert headings.index("Setting Footfall up with someone") == headings.index("Commands") + 1


def test_the_setup_section_names_every_credential_the_agent_never_handles() -> None:
    section = agents_section()
    for name in (
        "setup code",
        "Anthropic key",
        "`footfall.env`",
        "App's keys",
        "SSH key",
        "agent token",
    ):
        assert name in section, name


def test_the_guide_shows_the_parts_you_set_up() -> None:
    assert "images/diagrams/setup-light.svg" in GUIDE
    assert "images/diagrams/setup-dark.svg" in GUIDE
