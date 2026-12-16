import re
import shutil
import socket
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_version_is_set() -> None:
    import footfall

    assert footfall.__version__ == "0.3.0"


def test_the_package_and_the_project_have_one_version() -> None:
    """The footer shows the package's version, so a release changes both or the test fails."""
    import footfall

    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert footfall.__version__ == project["version"]


def test_stdmcp_is_a_workspace_member_that_footfall_depends_on() -> None:
    root = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "stdmcp" in root["project"]["dependencies"]
    assert root["tool"]["uv"]["workspace"]["members"] == ["stdmcp"]
    assert root["tool"]["uv"]["sources"]["stdmcp"] == {"workspace": True}
    member = tomllib.loads((ROOT / "stdmcp" / "pyproject.toml").read_text())["project"]
    assert member["license"] == "MIT"
    assert member["requires-python"] == ">=3.12"
    assert member["dependencies"] == []


def test_django_is_6_0_because_django_oauth_toolkit_supports_no_later() -> None:
    """django-oauth-toolkit 3.4.2 supports Django 6.0 and not yet 6.1."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    versions = {p["name"]: p["version"] for p in lock["package"]}
    for name in ("django", "django-stubs", "django-stubs-ext"):
        assert versions[name].startswith("6.0."), (name, versions[name])
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "django>=6.0.11,<6.1" in project["project"]["dependencies"]
    dev = project["dependency-groups"]["dev"]
    assert "django-stubs>=6.0.9,<6.1" in dev
    assert "django-stubs-ext>=6.0.9,<6.1" in dev


def test_django_oauth_toolkit_is_3_4_2() -> None:
    """3.5 moves the library's modules (django-oauth-toolkit#1765), so Footfall pins 3.4.2."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    versions = {p["name"]: p["version"] for p in lock["package"]}
    assert versions["django-oauth-toolkit"] == "3.4.2"
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "django-oauth-toolkit==3.4.2" in project["project"]["dependencies"]


def test_dependabot_leaves_django_at_6_0() -> None:
    """The weekly group would otherwise move Django and its stubs to 6.1 (issue #114)."""
    text = (ROOT / ".github" / "dependabot.yml").read_text()
    uv = text.split('package-ecosystem: "uv"', 1)[1].split("package-ecosystem:", 1)[0]
    for name in ("django", "django-stubs", "django-stubs-ext"):
        rule = rf'- dependency-name: "{re.escape(name)}"\n\s+versions: \[">=6\.1"\]'
        assert re.search(rule, uv), name


def test_network_is_blocked() -> None:
    with pytest.raises(OSError, match="blocked"):
        socket.create_connection(("192.0.2.1", 80), timeout=1)


def image_python() -> str:
    """The Python version Footfall's own image runs, as `X.Y`, from its Dockerfile."""
    dockerfile = (ROOT / "images" / "footfall" / "Dockerfile").read_text()
    found = re.findall(r"^FROM python:(\d+\.\d+)\.\d+-\S+ AS runtime$", dockerfile, re.MULTILINE)
    assert len(found) == 1, found
    return str(found[0])


def runtime_packages() -> set[str]:
    """Every package Footfall installs to run in its image, on Linux with the image's Python,
    as uv reads them from uv.lock, so that every test job checks the same set."""
    uv = shutil.which("uv")
    assert uv, "uv runs the tests, so it is on the path"
    done = subprocess.run(
        [
            uv,
            "tree",
            "--frozen",
            "--offline",
            "--no-dev",
            "--no-dedupe",
            "--python-platform",
            "x86_64-unknown-linux-gnu",
            "--python-version",
            image_python(),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    names = set(re.findall(r"([a-z0-9][a-z0-9._-]*) v\d", done.stdout))
    return names - {"footfall", "stdmcp"}


def test_the_runtime_packages_are_read_for_the_image() -> None:
    """uv leaves out what Linux never installs, such as httpx2-jsfetch, for the browser."""
    packages = runtime_packages()
    assert {"anthropic", "playwright", "typing-extensions", "truststore"} <= packages
    assert "httpx2-jsfetch" not in packages
    assert not packages & {"pytest", "mypy", "ruff"}


def test_third_party_licences_lists_every_runtime_package_on_its_own_row() -> None:
    text = (ROOT / "THIRD_PARTY_LICENCES.md").read_text()
    table = text.split("## Python packages Footfall runs on", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| ([^|]+?) \|", table, re.MULTILINE)[1:]  # after the heading row
    assert all(re.fullmatch(r"[a-z0-9-]+", row) for row in rows), rows
    assert sorted(rows) == sorted(runtime_packages())
