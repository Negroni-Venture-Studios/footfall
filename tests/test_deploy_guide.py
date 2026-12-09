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
