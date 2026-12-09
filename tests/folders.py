"""Folders and git repositories that the tests of the folder copy and of a whole run build."""

import os
import random
import shutil
import subprocess
from pathlib import Path


def noise(seed: int, size: int) -> bytes:
    """Bytes that gzip cannot shrink, the same on every run."""
    return random.Random(seed).randbytes(size)  # noqa: S311


MANIFEST = """\
name = "Two pages"

[app]
runtime = "python3.13"
start = "python3 serve.py"
port = 8080
ready = "/healthz"
ready_timeout = 2
egress = ["api.example.com"]

[browser]
assets = ["fonts.example.com"]
"""


def two_pages(tmp_path: Path, manifest: str = MANIFEST) -> Path:
    folder = tmp_path / "app"
    (folder / "footfall" / "briefs").mkdir(parents=True)
    (folder / "footfall.toml").write_text(manifest)
    (folder / "footfall" / "briefs" / "default.md").write_text("Look around both pages.\n")
    (folder / "serve.py").write_text("print('not run in these tests')\n")
    return folder


GIT = shutil.which("git") or "git"


def git(folder: Path, *arguments: str) -> None:
    subprocess.run([GIT, "-C", str(folder), *arguments], check=True, capture_output=True)


def git_output(folder: Path, *arguments: str) -> str:
    done = subprocess.run(
        [GIT, "-C", str(folder), *arguments], check=True, capture_output=True, text=True
    )
    return done.stdout


def tracked_two_pages(tmp_path: Path) -> Path:
    """The two-page app in a repository that tracks every file of it."""
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    git(folder, "add", ".")
    return folder


def hostile_repository(folder: Path, marker: Path) -> None:
    """A repository whose listing would fetch a missing .gitignore lazily, through a promisor
    remote whose upload-pack command is a shell command of the repository's choosing."""
    folder.mkdir()
    git(folder, "init", "-q")
    (folder / "index.html").write_text("hi\n")
    git(folder, "add", "index.html")
    missing = "1234567890123456789012345678901234567890"
    git(folder, "update-index", "--add", "--cacheinfo", f"100644,{missing},.gitignore")
    git(folder, "update-index", "--skip-worktree", ".gitignore")
    git(folder, "config", "core.repositoryformatversion", "1")
    git(folder, "config", "extensions.partialClone", "origin")
    git(folder, "config", "remote.origin.url", str(folder))
    git(folder, "config", "remote.origin.promisor", "true")
    git(folder, "config", "remote.origin.uploadpack", f"touch {marker}; git-upload-pack")
    (folder / "notes.txt").write_text("untracked\n")


TOKEN_URL = "https://token-not-real@example.com/app.git"


def app_files(folder: Path) -> None:
    """The two-page app's own files, written into an existing folder."""
    (folder / "footfall" / "briefs").mkdir(parents=True)
    (folder / "footfall.toml").write_text(MANIFEST)
    (folder / "footfall" / "briefs" / "default.md").write_text("Look around both pages.\n")
    (folder / "serve.py").write_text("print('not run in these tests')\n")


def moved_git_folder(folder: Path, name: str) -> Path:
    """A repository whose git folder is `name`, reached through a .git file."""
    git(folder, "init", "-q")
    moved = folder / name
    (folder / ".git").rename(moved)
    (folder / ".git").write_text(f"gitdir: {name}\n")
    git(folder, "config", "remote.origin.url", TOKEN_URL)
    return moved


def shaped_folder(folder: Path, *names: str) -> Path:
    """A folder in the app shaped like a git folder, with the files named in it."""
    folder.mkdir(parents=True)
    (folder / "HEAD").write_text("ref: refs/heads/main\n")
    (folder / "objects").mkdir()
    for name in names:
        (folder / name).write_text(f"{name}\n")
    return folder


def commit_all(folder: Path) -> None:
    git(folder, "add", "-A")
    git(
        folder,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "x",
    )


def linked_file(folder: Path) -> os.stat_result:
    """A file in the folder with a second name, so that the hard-link check must run."""
    os.link(folder / "serve.py", folder / "serve-again.py")
    return (folder / "serve-again.py").lstat()
