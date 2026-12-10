"""The script that writes a release's files, run under dash as the release workflow's runner
would run it under sh.

`footfall update` downloads what this script writes, so tests/test_footfall_command.py
publishes its fake releases with it too.
"""

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "release_files.sh"
COMMAND = ROOT / "deploy" / "footfall"
SHELL = shutil.which("dash") or "sh"
# macOS keeps sha256sum in /sbin.
PATH = "/usr/bin:/bin:/usr/sbin:/sbin"

DIGESTS = {
    "footfall": "sha256:" + "a" * 64,
    "footfall-browsers": "sha256:" + "b" * 64,
    "footfall-python3.13": "sha256:" + "c" * 64,
    "footfall-node26": "sha256:" + "d" * 64,
}
FILES = ("compose.yaml", "Caddyfile", "footfall", "cloud-init.yaml")


def write(out: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [SHELL, str(SCRIPT), str(out), *args],
        capture_output=True,
        text=True,
        env={"PATH": PATH, "LC_ALL": "C"},
        cwd=cwd,
        check=False,
        timeout=30,
    )


def arguments(digests: dict[str, str]) -> list[str]:
    return [f"{name}={digest}" for name, digest in digests.items()]


def test_it_writes_the_files_their_checksums_and_each_digest(tmp_path: Path) -> None:
    out = tmp_path / "release"
    # Run from a folder of its own: the script finds deploy/ from where it lives.
    result = write(out, *arguments(DIGESTS), cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    names = {item.name for item in out.iterdir()}
    assert names == {*FILES, "deploy.sha256", *(f"{name}.digest" for name in DIGESTS)}
    assert len(names) == 9
    assert (out / "deploy.sha256").read_text() == "".join(
        f"{hashlib.sha256((ROOT / 'deploy' / name).read_bytes()).hexdigest()}  {name}\n"
        for name in FILES
    )
    for name, digest in DIGESTS.items():
        assert (out / f"{name}.digest").read_text() == digest + "\n"
    for name in FILES:
        assert (out / name).read_bytes() == (ROOT / "deploy" / name).read_bytes()


def test_it_writes_into_an_empty_folder_and_takes_a_relative_path(tmp_path: Path) -> None:
    (tmp_path / "release").mkdir()
    result = write(Path("release"), *arguments(DIGESTS), cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert len(list((tmp_path / "release").iterdir())) == 9


def test_the_lists_come_from_the_footfall_command() -> None:
    text = COMMAND.read_text()
    for line in (
        "RELEASES=https://github.com/Negroni-Venture-Studios/footfall/releases",
        'RELEASE_FILES="compose.yaml Caddyfile footfall"',
        'IMAGES="footfall footfall-browsers footfall-python3.13 footfall-node26"',
        r"RELEASE_PATTERN='v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})'",
    ):
        name = line.split("=", 1)[0]
        assert re.findall(rf"^{name}=.*$", text, re.MULTILINE) == [line], name
    script = SCRIPT.read_text()
    for name in ("RELEASE_FILES", "IMAGES"):
        assert f"s/^{name}=" in script, name


@pytest.mark.parametrize(
    "digest",
    [
        "sha256:" + "A" * 64,
        "sha256:" + "a" * 63,
        "a" * 64,
        "sha256:" + "a" * 64 + "\nsha256:" + "b" * 64,
        "",
    ],
)
def test_a_digest_that_is_not_one_is_refused(tmp_path: Path, digest: str) -> None:
    out = tmp_path / "release"
    result = write(out, *arguments({**DIGESTS, "footfall-browsers": digest}), cwd=tmp_path)
    assert result.returncode == 1
    assert "footfall-browsers" in result.stderr
    assert not out.exists()


@pytest.mark.parametrize(
    ("args", "named"),
    [
        (
            arguments({k: v for k, v in DIGESTS.items() if k != "footfall-node26"}),
            "No digest was given for footfall-node26.",
        ),
        (
            [*arguments(DIGESTS), "footfall-ruby=sha256:" + "e" * 64],
            "footfall-ruby is not one of Footfall's images.",
        ),
        ([*arguments(DIGESTS), "footfall=sha256:" + "e" * 64], "footfall is named twice."),
        ([*arguments(DIGESTS), "footfall"], "Give each image as <name>=sha256:<digest>"),
        (
            [*arguments(DIGESTS), "footfall footfall-browsers=sha256:" + "e" * 64],
            "footfall footfall-browsers is not one of Footfall's images.",
        ),
    ],
    ids=["missing", "unknown", "twice", "no-digest", "two-names"],
)
def test_each_image_must_be_named_exactly_once(tmp_path: Path, args: list[str], named: str) -> None:
    out = tmp_path / "release"
    result = write(out, *args, cwd=tmp_path)
    assert result.returncode == 1
    assert named in result.stderr
    assert not out.exists()


def test_it_will_not_write_into_a_folder_that_holds_files(tmp_path: Path) -> None:
    out = tmp_path / "release"
    out.mkdir()
    (out / "compose.yaml").write_text("an earlier run's\n")
    result = write(out, *arguments(DIGESTS), cwd=tmp_path)
    assert result.returncode == 1
    assert str(out) in result.stderr
    assert [item.name for item in out.iterdir()] == ["compose.yaml"]
    assert (out / "compose.yaml").read_text() == "an earlier run's\n"


@pytest.mark.parametrize(
    "args", [[], [""], ["", *arguments(DIGESTS)]], ids=["none", "empty", "blank"]
)
def test_it_needs_a_folder_to_write_into(tmp_path: Path, args: list[str]) -> None:
    result = subprocess.run(
        [SHELL, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env={"PATH": PATH, "LC_ALL": "C"},
        cwd=tmp_path,
        check=False,
        timeout=30,
    )
    assert result.returncode == 2
    assert "Usage: scripts/release_files.sh <folder> footfall=sha256:<digest>" in result.stderr
    assert list(tmp_path.iterdir()) == []


def test_the_script_has_no_dashes_for_prose() -> None:
    text = SCRIPT.read_text()
    assert chr(0x2014) not in text
    assert chr(0x2013) not in text
