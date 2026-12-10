"""Reading and copying the folder under test into a run's workspace.

A run copies only the files git tracks, so that a `.env` the developer keeps out of git never
reaches a container (AGENTS.md rule 3), whatever the tested branch's own `.gitignore` says.
Untracked files that git does not ignore are copied only when the caller asks for them, and
each is named on standard error first, since the branch's `.gitignore` decides which they are.
A folder outside git is copied only when the caller asks for every file. The copy refuses
links, git folders, sparse checkouts and the files your own excludes name, and it opens every
file by descriptor, never following a link.
"""

import asyncio
import contextlib
import errno
import fcntl
import functools
import logging
import os
import shutil
import stat
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final, NoReturn

from footfall.actions import no_legacy_commands
from footfall.manifest import is_dot_git
from footfall.tester.report import clean_text, strip_invisible
from footfall.tester.screen import quote

LOG = logging.getLogger(__name__)

GIT_TIMEOUT: Final = 60.0
_FOLDER_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# A folder opened only to go through it, which needs search permission and not read: O_PATH
# on Linux, O_SEARCH on macOS, and a plain read where the system has neither.
SEARCH: Final = getattr(os, "O_PATH", 0) or getattr(os, "O_SEARCH", 0) or os.O_RDONLY
# The configuration files of a git folder, which can hold a token in a remote's address.
_GIT_CONFIGS: Final = ("config", "config.worktree")
_READ_FLAGS: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_WRITE_FLAGS: Final = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
_CHUNK: Final = 1024 * 1024
_GIT_PASSED: Final = ("PATH", "HOME", "XDG_CONFIG_HOME", "LANG", "LC_ALL")
# The errors that mean one part of a path is a link or a file, not a folder.
NOT_A_FOLDER: Final = frozenset({errno.ELOOP, errno.ENOTDIR, errno.EMLINK})
# How many times a new workspace is made when the orchestrator deletes it before it is locked.
# The orchestrator deletes such a folder only as it starts.
HOLD_TRIES: Final = 3


class LocalRunError(Exception):
    """A run that could not go ahead. `log_tail` holds the app's last output, if there is one."""

    def __init__(self, message: str, log_tail: str = "") -> None:
        super().__init__(message)
        self.log_tail = log_tail


class OutputError(LocalRunError):
    """The results folder already holds results that this run would overwrite, or a link
    where results would go."""


type Identity = tuple[int, int]  # (st_dev, st_ino)


class _Linked:
    """The files in the repository's git folders that have more than one name.

    A hostile archive, once extracted, can leave a hard link in the worktree to any file in
    the git folder: the repository's configuration, a submodule's in `modules/`, another
    worktree's in `worktrees/`, or, for a submodule, its superproject's, each of which can
    hold a token. Walking the git folders is costly, so they are walked only when a file to
    copy has another name too, and then once, each folder once: a folder that lies inside
    another, as a linked worktree's lies in the common one, is walked with it. The walk
    fails closed: a folder in it that cannot be read refuses the copy.
    """

    def __init__(self, folders: Sequence[Path] = (), problem: str | None = None) -> None:
        self._problem = problem  # why the git folders could not be found, if they could not
        tops: list[Path] = []
        for folder in sorted({Path(os.path.realpath(f)) for f in folders}, key=lambda p: p.parts):
            if not any(folder.is_relative_to(top) for top in tops):
                tops.append(folder)
        self._folders = tuple(tops)
        self._found: frozenset[Identity] | None = None

    def holds(self, info: os.stat_result) -> bool:
        """Whether the file `info` describes is also one of the git folders' files.

        A file with one name is never one of them. For a file with another name, when the
        git folders could not be found, LocalRunError refuses the copy.
        """
        if info.st_nlink <= 1:
            return False
        if self._problem is not None:
            raise LocalRunError(
                f"a file to copy has another name, and {self._problem}, so Footfall cannot "
                f"check that the other name is not in the repository's git folder; {_LINK_ADVICE}"
            )
        if not self._folders:
            return False
        if self._found is None:
            self._found = self._collect()
        return (info.st_dev, info.st_ino) in self._found

    def _collect(self) -> frozenset[Identity]:
        def unreadable(error: OSError) -> NoReturn:
            why = error.strerror or type(error).__name__
            raise LocalRunError(
                f"a file to copy has another name, and {shown(error.filename)}, in the "
                f"repository's git folder, could not be read to check that the other name is "
                f"not there ({why}); {_LINK_ADVICE}"
            )

        found: set[Identity] = set()
        for top in self._folders:
            for path, _, files in os.walk(top, onerror=unreadable):  # never into a link
                for name in files:
                    try:
                        info = (Path(path) / name).lstat()
                    except FileNotFoundError:
                        continue  # gone since the folder was read, as git tidies up
                    except OSError as error:
                        unreadable(error)
                    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                        found.add((info.st_dev, info.st_ino))
        return frozenset(found)


_NO_LINKS: Final = _Linked()


@dataclass(frozen=True)
class Listing:
    """The files git lists for a folder's copy, and the identities of the repository's git
    folder and its common folder, which differ for a linked worktree, and of the
    configuration files in them, with the files in those folders that have other names."""

    names: list[PurePosixPath]
    git_dirs: frozenset[Identity]
    untracked: frozenset[PurePosixPath] = frozenset()  # listed by --others, not in the index
    linked: _Linked = _NO_LINKS


_GIT_ADVICE: Final = "pass --all-files to copy every file in the folder, ignored ones included"
# Where --all-files was passed and still needs git's answer about superprojects.
_SUPERPROJECT_ADVICE: Final = (
    "--all-files still asks git whether the folder is in a submodule, to check that no file "
    "is another name for a superproject's configuration; make the repository and any "
    "superproject readable to git where Footfall runs"
)
# Where the hard-link check cannot run, --all-files does not help: it runs the same check.
_LINK_ADVICE: Final = (
    "remove the files' other names, the hard links, or make the repository's git folders "
    "readable where Footfall runs, for example by mounting them as well as the folder"
)
_SMALL_FILE: Final = 4096  # the most read of a .git file or a commondir file
_NAMED: Final = 5  # the most files a refusal names one by one
_MOST_LINKS: Final = 40  # the most links followed on the way to the tested folder, as Linux
_MOST_SUPERPROJECTS: Final = 32


def _git_env() -> dict[str, str]:
    """The only environment git is given.

    A repository's own configuration can make git run a program, as a lazy fetch through a
    promisor remote whose upload-pack is a shell command does, and that program would get
    git's environment. So git gets no key and nothing else of Footfall's: only where to find
    programs, the user's own configuration (whose excludes file may be what keeps their
    `.env` ignored), and the language. It may not fetch lazily, use any transport at all,
    ask at a terminal, or take a lock in the folder.
    """
    env = {name: os.environ[name] for name in _GIT_PASSED if name in os.environ}
    env |= {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
    }
    return env


def _run_git(
    git: str,
    folder: Path,
    arguments: Sequence[str],
    *,
    advice: str = _GIT_ADVICE,
    ok: frozenset[int] = frozenset({0}),
) -> bytes:
    """Run git in `folder` with `_git_env`, no input and a time limit; return its output.

    The filesystem monitor, which a repository's configuration could point at a program, and
    the untracked cache are off. git's own check of the repository's owner stays on: a
    repository someone else owns is read only where the system configuration trusts it, as
    the footfall image trusts its mount point, /repo. git runs in a session of its own, with
    no controlling terminal, so a configuration that names /dev/tty fails at once rather than
    read the developer's terminal. Raises LocalRunError when git hangs, cannot start or
    fails, with an exit status not in `ok`, ending with `advice`.
    """
    command = [git, "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", *arguments]
    try:
        done = subprocess.run(  # noqa: S603  # a fixed command, in the folder
            command,
            cwd=folder,
            env=_git_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=GIT_TIMEOUT,
            check=False,
            start_new_session=True,
        )
    except subprocess.TimeoutExpired:
        raise LocalRunError(
            f"git took more than {GIT_TIMEOUT:g} seconds to read {shown(folder)}; {advice}"
        ) from None
    except OSError as error:
        why = error.strerror or type(error).__name__
        raise LocalRunError(f"git could not be started ({why}); {advice}") from None
    if done.returncode not in ok:
        said = done.stderr.decode("utf-8", "replace").strip().splitlines()
        why = clean_text(said[0], 200, single_line=True) if said else "no reason given"
        raise LocalRunError(f"git cannot read the files in {shown(folder)} ({why}); {advice}")
    return done.stdout


def _git() -> str:
    git = shutil.which("git")
    if git is None:
        raise LocalRunError(
            f"git is not installed, so Footfall cannot tell which files to copy; {_GIT_ADVICE}"
        )
    return git


def _git_folder_paths(git: str, folder: Path, *, advice: str = _GIT_ADVICE) -> list[Path]:
    """The repository's git folder and its common folder, as git names them, with `advice`
    in the error if git cannot.

    Each path is taken exactly as git prints it, but for the newline: git keeps a trailing
    space in a .git file's path, and a folder with that name is not the one without it.
    """
    paths = []
    for which in ("--absolute-git-dir", "--git-common-dir"):
        where = _run_git(git, folder, ["rev-parse", "--path-format=absolute", which], advice=advice)
        paths.append(Path(os.fsdecode(where.removesuffix(b"\n"))))
    return paths


def _superproject_git_folders(git: str, folder: Path, *, advice: str = _GIT_ADVICE) -> list[Path]:
    """When `folder` is in a submodule, the git folders of its superproject, and of that
    one's when it is a submodule too, out to the outermost; otherwise none. Raises
    LocalRunError when there are more than `_MOST_SUPERPROJECTS` of them, and with `advice`
    when git cannot say."""
    found: list[Path] = []
    current = folder
    # One question more than the limit allows answers, so that the last says whether the
    # outermost allowed is the outermost there is.
    for level in range(_MOST_SUPERPROJECTS + 1):
        asked = ["rev-parse", "--show-superproject-working-tree"]
        where = _run_git(git, current, asked, advice=advice)
        superproject = os.fsdecode(where.removesuffix(b"\n"))
        if not superproject:
            return found
        if level == _MOST_SUPERPROJECTS:
            break
        current = Path(superproject)
        found += _git_folder_paths(git, current, advice=advice)
    raise LocalRunError(
        f"{shown(folder)} lies in submodules more than {_MOST_SUPERPROJECTS} levels deep"
    )


def _git_folders(
    git: str, folder: Path, paths: Sequence[Path] | None = None
) -> frozenset[Identity]:
    """The identities of the repository's git folder and of its common folder, which for a
    linked worktree is another folder and holds the configuration, and of the configuration
    files in each, `config` and `config.worktree`. No name may lead into such a folder, and
    no file that is one of those files, by a hard link under any name, is copied. `paths`
    are the folders, as `_git_folder_paths` finds them, when the caller has them already.
    """
    identities: set[Identity] = set()
    for path in _git_folder_paths(git, folder) if paths is None else paths:
        try:
            info = path.stat()
        except OSError as error:
            why = error.strerror or type(error).__name__
            raise LocalRunError(
                f"cannot find the git folder of {shown(folder)} ({why}); {_GIT_ADVICE}"
            ) from None
        identities.add((info.st_dev, info.st_ino))
        for name in _GIT_CONFIGS:
            try:
                config = (path / name).lstat()
            except OSError:
                continue  # not there, which is usual for config.worktree
            if stat.S_ISREG(config.st_mode):
                identities.add((config.st_dev, config.st_ino))
    return frozenset(identities)


def list_files(folder: Path, *, untracked: bool = False) -> Listing:
    """The files git tracks in `folder`, and with `untracked` the untracked files it does not
    ignore too, and the identities of the repository's git folders, which no name may lead
    into.

    Which untracked files git ignores is decided by the `.gitignore` files in the folder,
    which the tested branch writes, and a negation there outranks the developer's own
    exclude files. So they are listed only when asked for.

    A sparse checkout is refused, as is any file git skips in the working tree: there, a
    checkout leaves a file of the developer's in place under a name the branch tracks, and
    that file would be copied as the branch's.

    No file to copy may be another name for a file in the git folders git names, in its
    superprojects' when it is a submodule, or in those found as git finds them, as
    `_discovered_git_folders` does. git names no superproject for a nested repository that
    is not a submodule, and discovery finds the repository around it. When discovery cannot
    follow a `.git`, a file with another name is refused, and no other.

    Raises LocalRunError when git is missing, hangs, or cannot read the folder.
    """
    git = _git()

    def listed(*which: str) -> set[PurePosixPath]:
        output = _run_git(git, folder, ["ls-files", "-z", *which])
        return {PurePosixPath(os.fsdecode(n)) for n in output.split(b"\0") if n}

    # Each name behind its status tag: "S " for a file git skips in the working tree, and a
    # lower-case tag for one marked assume-unchanged, "s " for both.
    tagged = _run_git(git, folder, ["ls-files", "-z", "-v", "--cached"])
    entries = [entry for entry in tagged.split(b"\0") if entry]
    asked = ["config", "--bool", "--default", "false", "--get", "core.sparseCheckout"]
    sparse = _run_git(git, folder, asked).strip() == b"true"
    if sparse or any(entry[:2] in (b"S ", b"s ") for entry in entries):
        raise LocalRunError(
            f"{shown(folder)} is a sparse checkout, or git skips some of its files in the "
            "working tree, so a file there may be one of yours under a name the branch "
            "tracks rather than the branch's own; test a full checkout, or pass --all-files"
        )
    tracked = {PurePosixPath(os.fsdecode(entry[2:])) for entry in entries}
    assumed = {PurePosixPath(os.fsdecode(entry[2:])) for entry in entries if entry[:1].islower()}
    _refuse_yours(git, folder, listed, tracked, assumed)
    others = listed("--others", "--exclude-standard") - tracked if untracked else set()
    paths = _git_folder_paths(git, folder)
    named = [*paths, *_superproject_git_folders(git, folder)]
    try:
        linked = _Linked([*named, *_discovered_git_folders(folder)])
    except _Undiscoverable as problem:
        linked = _Linked(problem=str(problem))
    return Listing(
        sorted(tracked | others), _git_folders(git, folder, paths), frozenset(others), linked
    )


def _staged(git: str, folder: Path, tracked: Collection[PurePosixPath]) -> set[PurePosixPath]:
    """The files in `folder` whose staged content differs from the last commit's, by their
    names from `folder`; every one of `tracked` when there is no commit yet."""
    asked = ["rev-parse", "--verify", "--quiet", "HEAD"]
    if not _run_git(git, folder, asked, ok=frozenset({0, 1})).strip():
        return set(tracked)
    # The "--" keeps a tracked file named HEAD from being taken for the commit.
    asked = ["diff-index", "--cached", "--name-only", "-z", "--relative", "HEAD", "--"]
    output = _run_git(git, folder, asked)
    return {PurePosixPath(os.fsdecode(n)) for n in output.split(b"\0") if n}


def _composed(name: bytes) -> bytes | None:
    """`name` as a folder lists it, as git reads it with core.precomposeUnicode true, where
    that is known: `name` itself when it is composed already, and its NFC form when `name`
    is exactly that form decomposed. Any other name git may compose in some other way, so
    it is None, and matches no tracked name. A bare singleton such as the KELVIN SIGN is
    None as well, though git reads it unchanged."""
    text = os.fsdecode(name)
    nfc = unicodedata.normalize("NFC", text)
    if nfc == text:
        return name
    if unicodedata.normalize("NFD", nfc) == text:
        return os.fsencode(nfc)
    return None  # git may compose it otherwise: it matches no tracked name


def _refuse_other_names(git: str, folder: Path, names: Collection[PurePosixPath]) -> None:
    """Refuse each of `names`, tracked files in `folder`, that the disk holds under another
    name: one whose path has a part its folder does not list byte for byte.

    On a volume that folds case, or the form of a letter, a file of the developer's can sit
    under a name the branch tracks that is spelt differently from the file's own. git's
    excludes fold ASCII case at most, so they do not match the two. With every part listed
    as it is tracked, the excludes are matched against the names the disk holds. Each folder
    is listed once.

    With core.precomposeUnicode true, on macOS, where alone git honours it, git composes
    each name it reads from a folder, so a listed name is composed here too where the result
    is sure: a composed name is kept, and a name that is exactly its NFC form decomposed is
    replaced by that form. A name that is neither, such as one partly decomposed or one that
    holds a singleton like the KELVIN SIGN, is left out of the listing, since git may read
    it as some other name; the tracked name is then refused. git reads a bare singleton
    unchanged. Refusing a tracked name that holds one is stricter than git, and safe.
    Raises LocalRunError.
    """
    asked = ["config", "--bool", "--default", "false", "--get", "core.precomposeUnicode"]
    # git honours the setting on macOS alone.
    composes = sys.platform == "darwin" and _run_git(git, folder, asked).strip() == b"true"
    listings: dict[PurePosixPath, frozenset[bytes]] = {}

    def listing(inside: PurePosixPath) -> frozenset[bytes]:
        if inside not in listings:
            try:
                found = os.listdir(os.fsencode(folder / inside))  # noqa: PTH208  # as bytes
            except NotADirectoryError:
                found = []  # a file where the branch tracks a folder: nothing is as tracked
            except OSError as error:
                why = error.strerror or type(error).__name__
                where = f"{shown(inside)} in {shown(folder)}" if inside.parts else shown(folder)
                raise LocalRunError(
                    f"cannot list {where} ({why}), so Footfall cannot tell whether the "
                    "changed, staged, or assume-unchanged files the branch tracks there are "
                    "under their own names on disk; let it be listed, or pass --all-files"
                ) from None
            if composes:
                found = [c for n in found if (c := _composed(n)) is not None]
            listings[inside] = frozenset(found)
        return listings[inside]

    def as_tracked(name: PurePosixPath) -> bool:
        return all(
            os.fsencode(part) in listing(PurePosixPath(*name.parts[:depth]))
            for depth, part in enumerate(name.parts)
        )

    others = sorted(name for name in names if not as_tracked(name))
    if others:
        named = ", ".join(shown(name) for name in others[:_NAMED])
        more = f" and {len(others) - _NAMED} more" if len(others) > _NAMED else ""
        raise LocalRunError(
            f"{named}{more}: tracked by the branch and changed, staged, or marked "
            "assume-unchanged in this checkout, under a name that differs from the name on "
            "disk, by case or by the form of a letter, so your own git excludes cannot be "
            "matched to it and a file of yours may be under the branch's name; "
            "remove or rename it, and check the branch out again. If a fresh checkout is "
            "refused the same way, this volume cannot keep the name as the branch spells "
            "it: rename it on the branch, or test from a volume that keeps names exactly "
            "as they are spelt"
        )


def _refuse_yours(
    git: str,
    folder: Path,
    listed: Callable[..., set[PurePosixPath]],
    tracked: Collection[PurePosixPath],
    assumed: Collection[PurePosixPath],
) -> None:
    """Refuse a tracked file that is changed in the checkout and that the developer's own
    excludes name: the repository's info/exclude and core.excludesFile, never the tree's
    .gitignore, which the branch writes. A branch can track the name of a file the developer
    keeps out of git, and a checkout can leave the developer's file there, as one does once a
    sparse checkout is disabled; it would then be copied as the branch's.

    A file is changed when the working tree's differs from the index, or when the index
    differs from the last commit, as it does once `git add -u` has staged the developer's
    file; with no commit, every one of `tracked` is. A file marked assume-unchanged
    (`assumed`) counts as changed too, since git does not look at it to say. A file that is
    gone does not: the copy skips a tracked file that is missing.

    The excludes are matched with core.ignoreCase true, whatever the repository says, so
    that git folds the case of ASCII letters; it folds no other. A changed file whose
    tracked name is not the name on disk, by case of any kind or by the form of a letter,
    is refused before that, by `_refuse_other_names`, so the match is exact for
    every file that reaches it.
    """

    def present(names: Collection[PurePosixPath]) -> set[PurePosixPath]:
        return {name for name in names if os.path.lexists(folder / name)}

    changed = present(_staged(git, folder, tracked))
    modified = listed("-m")
    if modified:
        changed |= modified - listed("-d")
    marked = present(assumed) - changed
    if not changed and not marked:
        return
    _refuse_other_names(git, folder, changed | marked)
    # Unset, the setting exits 1, and git reads its default file instead.
    asked = ["config", "--type=path", "--get", "core.excludesFile"]
    configured = os.fsdecode(_run_git(git, folder, asked, ok=frozenset({0, 1})).strip(b"\n"))
    if configured:
        # git opens a relative one from the worktree's top, not from where Footfall runs.
        path = Path(configured)
        sources = [path if path.is_absolute() else worktree_top(folder) / path]
    else:
        sources = _default_excludes()
    # The repository's own file goes last: a later file's pattern wins, and git lets
    # info/exclude outrank the global file.
    where = _run_git(
        git, folder, ["rev-parse", "--path-format=absolute", "--git-path", "info/exclude"]
    )
    sources.append(Path(os.fsdecode(where.removesuffix(b"\n"))))
    readable = [path for path in sources if path.is_file()]
    if not readable:
        return
    asked = ["-c", "core.ignoreCase=true", "ls-files", "-z", "--cached", "--ignored"]
    output = _run_git(git, folder, [*asked, *(f"--exclude-from={path}" for path in readable)])
    excluded = {PurePosixPath(os.fsdecode(n)) for n in output.split(b"\0") if n}

    def named(yours: list[PurePosixPath]) -> str:
        names = ", ".join(shown(name) for name in yours[:_NAMED])
        return names + (f" and {len(yours) - _NAMED} more" if len(yours) > _NAMED else "")

    refusals = []
    yours = sorted(changed & excluded)
    if yours:
        refusals.append(
            f"{named(yours)}: tracked by the branch, changed or staged in this checkout, and "
            "named by your own git excludes, so a file of yours may be under the branch's "
            "name; remove or rename it, and check the branch out again"
        )
    yours = sorted(marked & excluded)
    if yours:
        refusals.append(
            f"{named(yours)}: tracked by the branch, marked assume-unchanged, so git does "
            "not say whether it has changed, and named by your own git excludes, so a file "
            "of yours may be under the branch's name; remove or rename it, or if it is the "
            "branch's own, clear the mark with git update-index --no-assume-unchanged"
        )
    if refusals:
        raise LocalRunError("; also ".join(refusals))


def refuse_a_link_into(folder: Path) -> None:
    """Refuse a tested folder whose path, as given, goes through a link inside a checkout.

    The branch can commit the tested folder, or a folder between it and the checkout's top,
    as a link out of the checkout. Every later step that resolves the path would then lose
    the checkout, and with it the folders where a link is refused. So the path is walked as
    it was given, from the root, one name at a time with lstat: once a folder on the way
    holds a `.git`, a link below it is refused. Links above any checkout, such as /tmp on a
    Mac or a link of the operator's to a checkout, are the operator's own: each is followed
    to where it leads, as the kernel follows it, by the same rules, so a checkout reached
    through one is still seen. Raises LocalRunError.
    """
    given = folder.absolute()
    here = Path(given.anchor)
    inside: Path | None = None
    ahead = list(given.parts[1:])
    followed = 0
    while ahead:
        part = ahead.pop(0)
        if part == "..":
            if here == inside:
                inside = None  # out of the checkout again, by the way in
            here = here.parent
            continue
        here = here / part
        try:
            linked = stat.S_ISLNK(here.lstat().st_mode)
            led = here.readlink() if linked else Path()
        except FileNotFoundError:
            return  # a folder that is not there; reading the manifest says so
        except OSError as error:
            why = error.strerror or type(error).__name__
            raise LocalRunError(f"cannot look at {shown(here)} ({why})") from None
        if not linked:
            if inside is None and os.path.lexists(here / ".git"):
                inside = here
            continue
        if inside is not None:
            raise LocalRunError(
                f"{shown(here.relative_to(inside))} in the checkout at {shown(inside)} is a "
                f"link, and the folder to test, {shown(folder)}, is reached through it; a "
                "branch's link could lead the run out of its checkout, so name the folder by "
                "its own path, if it is one to test at all"
            )
        followed += 1
        if followed > _MOST_LINKS:
            raise LocalRunError(
                f"the folder to test, {shown(folder)}, is reached through more than "
                f"{_MOST_LINKS} links; name it by its own path"
            )
        # The operator's own link: its target is walked from the folder that holds it, or
        # from the root, before the names that came after it.
        ahead[:0] = led.parts[1:] if led.is_absolute() else led.parts
        here = Path(led.anchor) if led.is_absolute() else here.parent


def _default_excludes() -> list[Path]:
    """Where git reads the global excludes when core.excludesFile is unset: in
    $XDG_CONFIG_HOME, or in $HOME/.config without it; nowhere when neither is set."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return [Path(xdg) / "git" / "ignore"]
    home = os.environ.get("HOME")
    return [Path(home) / ".config" / "git" / "ignore"] if home else []


def worktree_top(folder: Path) -> Path:
    """The top of the git worktree `folder` lies in, all of which the tested branch decides.

    git is asked first. When it cannot say, because it is missing or will not read the
    repository, as one another user owns, the nearest folder at or above `folder` that holds
    a `.git` is the top, found without git; with none, `folder` itself, as outside git.
    Raises OutputError when a folder on the way cannot be looked in.
    """
    git = shutil.which("git")
    if git is not None:
        try:
            where = _run_git(git, folder, ["rev-parse", "--show-toplevel"])
        except LocalRunError:
            pass
        else:
            top = os.fsdecode(where.removesuffix(b"\n"))
            if top:
                return Path(top)
    real = folder.resolve()
    for candidate in (real, *real.parents):
        try:
            (candidate / ".git").lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            why = error.strerror or type(error).__name__
            raise OutputError(
                f"cannot tell where the tested checkout's top is: {shown(candidate)} cannot "
                f"be looked in ({why})"
            ) from None
        return candidate
    return folder


def _known_git_folders(folder: Path) -> frozenset[Identity]:
    """The git folders of the repository `folder` is in, or none when git cannot say."""
    try:
        return _git_folders(_git(), folder)
    except LocalRunError:
        return frozenset()


class _Undiscoverable(Exception):
    """A `.git` that Footfall will not follow, or a git folder it names that is not one."""


def _read_small(path: Path) -> bytes:
    """At most `_SMALL_FILE` bytes of a regular file, never through a link and never from a
    FIFO or a device, which could block or never end. Raises _Undiscoverable otherwise, for
    any error in opening or reading it, and for a NUL, which no path holds."""

    def unreadable(error: OSError) -> _Undiscoverable:
        return _Undiscoverable(f"Footfall cannot read {shown(path)} ({error.strerror})")

    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise _Undiscoverable(f"{shown(path)} is not a plain file")
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise unreadable(error) from None
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise _Undiscoverable(f"{shown(path)} is not a plain file")
        data = os.read(handle, _SMALL_FILE)
    except OSError as error:
        raise unreadable(error) from None
    finally:
        os.close(handle)
    if b"\0" in data:
        raise _Undiscoverable(f"{shown(path)} holds a NUL")
    return data


def _first_line(data: bytes) -> str:
    return os.fsdecode(data.split(b"\n", 1)[0].removesuffix(b"\r"))


def _git_shaped(path: Path) -> bool:
    return _shaped_like_a_git_folder(lambda name: _kind(str(path / name)))


def _must_be_git_shaped(path: Path, named_by: Path | None = None) -> Path:
    """`path`, which `named_by` names, if it is shaped like a git folder; raises
    _Undiscoverable if not. A `.git` folder names itself, and is given no `named_by`."""
    if _git_shaped(path):
        return path
    if named_by is None:
        raise _Undiscoverable(f"{shown(path)} is not shaped like a git folder")
    raise _Undiscoverable(
        f"{shown(named_by)} names {shown(path)}, which is not shaped like a git folder"
    )


def _discovered_git_folders(folder: Path) -> list[Path]:
    """The git folders that `folder` and each folder above it name, found as git finds them,
    without git: a `.git` folder, the folder a `.git` file's `gitdir:` line names, with the
    folder its `commondir` names, and a folder that is itself shaped like a git folder, as an
    implicit bare repository is. None at all means `folder` is in no repository; for a
    submodule, the superproject's are among them.

    Only plain files are read, never through a link, and at most `_SMALL_FILE` bytes of
    each, and each folder named must be shaped like a git folder. Unlike git, Footfall does
    not follow a `.git` that is a link, and does not stop at the first repository or at a
    file system's edge, so an odd `.git` above the repository counts against it: where it
    differs from git it can only refuse more. Raises _Undiscoverable for what it will not
    follow or cannot read.
    """
    found: list[Path] = []
    try:
        start = folder.resolve()
        for here in (start, *start.parents):
            entry = here / ".git"
            try:
                info = entry.lstat()
            except FileNotFoundError:
                if _git_shaped(here):
                    found.append(here)
                continue
            except OSError as error:
                raise _Undiscoverable(
                    f"Footfall cannot read {shown(entry)} ({error.strerror})"
                ) from None
            if stat.S_ISDIR(info.st_mode):
                found.append(_must_be_git_shaped(entry))
                continue
            if not stat.S_ISREG(info.st_mode):
                raise _Undiscoverable(
                    f"{shown(entry)} is a link or another kind of file, which Footfall does "
                    "not follow"
                )
            line = _first_line(_read_small(entry))
            if not line.startswith("gitdir: "):
                raise _Undiscoverable(
                    f"Footfall cannot tell where the git folder {shown(entry)} names is"
                )
            gitdir = _must_be_git_shaped(here / line.removeprefix("gitdir: "), entry)
            found.append(gitdir)
            commondir = gitdir / "commondir"
            try:
                commondir.lstat()
            except FileNotFoundError:
                continue
            except OSError as error:
                raise _Undiscoverable(
                    f"Footfall cannot read {shown(commondir)} ({error.strerror})"
                ) from None
            common = gitdir / _first_line(_read_small(commondir))
            found.append(_must_be_git_shaped(common, commondir))
    except ValueError as error:  # a path the operating system cannot take
        raise _Undiscoverable(f"a git folder's path cannot be used ({error})") from None
    return found


def _known_linked(folder: Path) -> _Linked:
    """The linked files of the git folders of the repository `folder` is in, and of its
    superproject's when it is in a submodule, for a copy of every file in the folder.

    Footfall looks in the folder and each folder above it for a `.git`, or for a folder that
    is itself shaped like a git folder, as git does. Finding neither is the one case that
    adds nothing: `folder` is in no repository. Otherwise git is asked too. When git cannot
    read the repository at all, as when another user owns it, which is what --all-files is
    for, or git is not installed, the folders Footfall found stand in; when git reads it but
    cannot say whether it is a submodule, the copy is refused. When Footfall cannot find
    them, a file with another name is refused, and no other.
    """
    try:
        discovered = _discovered_git_folders(folder)
    except _Undiscoverable as problem:
        return _Linked(problem=str(problem))  # refuses only a file with another name
    if not discovered:
        return _NO_LINKS
    try:
        git = _git()
        own = _git_folder_paths(git, folder)
    except LocalRunError:  # git is missing, or cannot read the repository
        return _Linked(discovered)
    superprojects = _superproject_git_folders(git, folder, advice=_SUPERPROJECT_ADVICE)
    return _Linked([*own, *superprojects, *discovered])


def name_untracked(names: Iterable[PurePosixPath]) -> None:
    """Name each untracked file the copy takes on standard error, before it is copied, so
    that a person can see a `.env` arrive. Each name is quoted, made one line and cut short,
    without control or invisible characters and with any `##[` broken, since a name is the
    tested branch's to choose and could otherwise write to the terminal, forge a line, or
    give a GitHub Actions job a command."""
    cleaned = [no_legacy_commands(strip_invisible(shown(name))) for name in sorted(names)]
    if not cleaned:
        return
    print(
        "footfall test: --untracked copies these files, which git neither tracks nor ignores, "
        "as the folder's own .gitignore decides:",
        file=sys.stderr,
    )
    for name in cleaned:
        print(f"  {name}", file=sys.stderr)


def _refuse_a_git_folder(base: Path, git_dirs: frozenset[Identity]) -> None:
    """Refuse a folder to copy that is a git folder, or lies inside one."""
    for path in (base, *base.parents):
        info = path.stat()
        if (info.st_dev, info.st_ino) in git_dirs:
            raise LocalRunError(
                f"cannot copy {shown(base)}: it is, or is inside, the repository's git folder"
            )


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or path.is_relative_to(folder)


def shown(name: object) -> str:
    """A name from git's output or the disk, quoted and safe to print."""
    return quote(str(name), 120)


def _kind(name: str, folder: int | None = None) -> int | None:
    """The file type bits of `name`, in the open folder `folder` or as a path, never
    following a link; None for a name that is not there or cannot be read."""
    try:
        return stat.S_IFMT(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode)
    except OSError:
        return None


def _shaped_like_a_git_folder(at: Callable[[str], int | None]) -> bool:
    """Whether a folder looks like a git folder: a HEAD file and an objects folder, as a
    repository's own has, or a commondir file, as a linked worktree's has. Any of them may
    be a link, as HEAD is with `core.preferSymlinkRefs`. `at` gives the type of a name in
    the folder, never following a link."""
    file_or_link = (stat.S_IFREG, stat.S_IFLNK)
    has_objects = at("HEAD") in file_or_link and at("objects") in (stat.S_IFDIR, stat.S_IFLNK)
    return has_objects or at("commondir") in file_or_link


def _warn_left_out(where: object) -> None:
    LOG.warning(
        "left out %s: it is shaped like a git folder, with HEAD and objects or a commondir, "
        "and may hold a repository's configuration",
        shown(where),
    )


class _InAGitFolder(Exception):
    """An untracked name lies in a folder shaped like a git folder, and is left out."""

    def __init__(self, where: str) -> None:
        super().__init__(where)
        self.where = where


def _open_folders(
    top: int,
    parts: Sequence[str],
    *,
    create: bool,
    name: PurePosixPath,
    git_dirs: frozenset[Identity] = frozenset(),
    untracked: bool = False,
) -> int:
    """Open the folder `parts` below the open folder `top`, one name at a time and never
    through a link, making each that is missing when `create` is set.

    Raises FileNotFoundError for a missing folder when not creating, and LocalRunError when
    any part is a link or a file, cannot be opened, or is one of the git folders `git_dirs`.
    For an `untracked` name, raises _InAGitFolder when any part is shaped like a git folder.
    """
    current = os.dup(top)
    try:
        for index, part in enumerate(parts):
            where = "/".join(parts[: index + 1])
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o755, dir_fd=current)
            try:
                inner = os.open(part, _FOLDER_FLAGS, dir_fd=current)
            except FileNotFoundError:
                raise
            except OSError as error:
                if error.errno in NOT_A_FOLDER:
                    side = "workspace" if create else "folder"
                    raise LocalRunError(
                        f"cannot copy {shown(name)}: {shown(where)} in the {side} is a link "
                        "or a file, not a folder, and Footfall copies nothing through a link"
                    ) from None
                why = error.strerror or type(error).__name__
                raise LocalRunError(f"cannot open {shown(where)} ({why})") from None
            os.close(current)
            current = inner
            if git_dirs:
                info = os.fstat(current)
                if (info.st_dev, info.st_ino) in git_dirs:
                    raise LocalRunError(
                        f"cannot copy {shown(name)}: {shown(where)} is the repository's own "
                        "git folder"
                    )
            if untracked and _shaped_like_a_git_folder(functools.partial(_kind, folder=current)):
                raise _InAGitFolder(where)
    except BaseException:
        os.close(current)
        raise
    return current


def _refuse_a_git_config(
    name: object, info: os.stat_result, git_dirs: frozenset[Identity], linked: _Linked
) -> None:
    if (info.st_dev, info.st_ino) in git_dirs or linked.holds(info):
        raise LocalRunError(
            f"cannot copy {shown(name)}: it is the repository's git configuration, or another "
            "file of its git folder, linked under another name, and can hold a token"
        )


def _copy_file(
    source: int,
    target: int,
    leaf: str,
    name: PurePosixPath,
    git_dirs: frozenset[Identity] = frozenset(),
    linked: _Linked = _NO_LINKS,
) -> None:
    """Copy one regular file between two open folders, refusing one that changes kind, and
    one that is a git configuration file in `git_dirs`, whatever it is called."""
    reader = os.open(leaf, _READ_FLAGS, dir_fd=source)
    try:
        info = os.fstat(reader)
        if not stat.S_ISREG(info.st_mode):
            raise LocalRunError(f"cannot copy {shown(name)}: it changed while it was copied")
        _refuse_a_git_config(name, info, git_dirs, linked)
        mode = stat.S_IMODE(info.st_mode) & 0o777  # no set-id or sticky bits
        writer = os.open(leaf, _WRITE_FLAGS, mode, dir_fd=target)
        try:
            while chunk := os.read(reader, _CHUNK):
                view = memoryview(chunk)
                while view:
                    view = view[os.write(writer, view) :]
            os.fchmod(writer, mode)
            os.utime(writer, ns=(info.st_atime_ns, info.st_mtime_ns))
        finally:
            os.close(writer)
    finally:
        os.close(reader)


def _copy_files(
    folder: Path,
    workspace: Path,
    names: Sequence[PurePosixPath],
    out: Path | None,
    *,
    git_dirs: frozenset[Identity] = frozenset(),
    untracked: frozenset[PurePosixPath] = frozenset(),
    linked: _Linked = _NO_LINKS,
) -> None:
    """Copy the named files into a workspace, new or empty, links as links, leaving the results out.

    Every name is opened one folder at a time from an open folder, never through a link, on
    both sides, as the runner copies. A name below a link, which a crafted index or a folder
    swapped for a link can list, is refused. So is a name in a `.git` folder, however a
    crafted index spells it, and a name in any folder `git_dirs` identifies, whatever it is
    called, since a repository's configuration can hold a token. A folder to copy that is a
    git folder, or lies in one, is refused whole. So is a folder of its own, such as a
    submodule, whose files git does not list. An `untracked` name in a folder shaped like a
    git folder, such as a nested repository's git folder beside its worktree, is left out,
    with one warning for each such folder; a tracked one is copied, since a repository may
    commit a git folder as a fixture, and any clone would hold it. A file that is one of the
    git configuration files in `git_dirs`, by a hard link under another name, is refused. A
    name that is gone is skipped.
    """
    base = folder.resolve()
    results = out.resolve() if out is not None else None
    left_out = (
        results.relative_to(base).parts if results is not None and _inside(results, base) else None
    )
    _refuse_a_git_folder(base, git_dirs)
    _new_or_empty(workspace)
    source_top = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        top = os.fstat(source_top)
        if (top.st_dev, top.st_ino) in git_dirs:
            raise LocalRunError(f"cannot copy {shown(base)}: it is the repository's git folder")
        target_top = os.open(workspace, _FOLDER_FLAGS)
        warned: set[str] = set()
        try:
            for name in names:
                parts = name.parts
                if not parts or name.is_absolute() or any(p in (".", "..") for p in parts):
                    # git never adds such a name, but a crafted index can hold one, and it
                    # would lead out of the folder.
                    raise LocalRunError(
                        f"cannot copy {shown(name)}: it is not a name inside the folder"
                    )
                if any(is_dot_git(part) for part in parts):
                    raise LocalRunError(
                        f"cannot copy {shown(name)}: it is in the repository's git folder"
                    )
                if left_out is not None and parts[: len(left_out)] == left_out:
                    continue
                try:
                    _copy_name(
                        source_top,
                        target_top,
                        name,
                        git_dirs,
                        untracked=name in untracked,
                        linked=linked,
                    )
                except _InAGitFolder as shaped:
                    if shaped.where not in warned:
                        warned.add(shaped.where)
                        _warn_left_out(shaped.where)
        finally:
            os.close(target_top)
    finally:
        os.close(source_top)


def _copy_name(
    source_top: int,
    target_top: int,
    name: PurePosixPath,
    git_dirs: frozenset[Identity] = frozenset(),
    *,
    untracked: bool = False,
    linked: _Linked = _NO_LINKS,
) -> None:
    """Copy one name between two open folders, as `_copy_files` describes."""
    parents, leaf = name.parts[:-1], name.parts[-1]
    try:
        source = _open_folders(
            source_top, parents, create=False, name=name, git_dirs=git_dirs, untracked=untracked
        )
    except FileNotFoundError:
        return  # tracked, but its folder was deleted since
    try:
        try:
            info = os.stat(leaf, dir_fd=source, follow_symlinks=False)
        except FileNotFoundError:
            return  # tracked, but deleted since
        if stat.S_ISDIR(info.st_mode):
            raise LocalRunError(
                f"{shown(name)} is a folder git lists without its files, such as a "
                "submodule, another repository, or a tracked file now replaced by a folder; "
                f"{_GIT_ADVICE}"
            )
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            raise LocalRunError(f"cannot copy {shown(name)}: it is not a file, a link, or a folder")
        target = _open_folders(target_top, parents, create=True, name=name)
        try:
            if stat.S_ISLNK(info.st_mode):
                os.symlink(os.readlink(leaf, dir_fd=source), leaf, dir_fd=target)
            else:
                _copy_file(source, target, leaf, name, git_dirs, linked)
        finally:
            os.close(target)
    finally:
        os.close(source)


def _copy_folder(
    folder: Path,
    workspace: Path,
    out: Path | None,
    git_dirs: frozenset[Identity] = frozenset(),
    linked: _Linked = _NO_LINKS,
) -> None:
    """Copy all of the folder into its workspace, links as links, leaving out the results,
    any `.git`, however it is spelt, any folder `git_dirs` identifies, whatever it is
    called, and any folder shaped like a git folder, with a warning for each, since a
    repository's configuration can hold a token. A file with another name that is a file
    of the repository's git folders, as `linked` finds them, is refused. A folder is left
    out by its name, by its shape, or because `git_dirs`, git's own answer when it can read
    the repository, names it. So a git folder git does not name, such as a nested
    repository's moved one, or any git folder when git cannot read the repository, is left
    out by its name or its shape alone. The hard-link check does not depend on git, since
    `linked` finds the git folders as git would when git cannot."""
    base = folder.resolve()
    _refuse_a_git_folder(base, git_dirs)
    if _shaped_like_a_git_folder(lambda name: _kind(str(base / name))):
        raise LocalRunError(f"cannot copy {shown(base)}: it is shaped like a git folder")
    results = out.resolve() if out is not None else None

    def left_out(path: Path, name: str) -> bool:
        if is_dot_git(name) or (results is not None and _inside(path.resolve(), results)):
            return True
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            _refuse_a_git_config(path.relative_to(base), info, git_dirs, linked)
        if not stat.S_ISDIR(info.st_mode):
            return False
        if (info.st_dev, info.st_ino) in git_dirs:
            return True
        if _shaped_like_a_git_folder(lambda inner: _kind(str(path / inner))):
            _warn_left_out(path.relative_to(base))
            return True
        return False

    def ignore(where: str, names: list[str]) -> set[str]:
        return {name for name in names if left_out(Path(where) / name, name)}

    _new_or_empty(workspace)
    shutil.copytree(base, workspace, symlinks=True, ignore=ignore, dirs_exist_ok=True)


def hold_workspace(workspace: Path) -> int:
    """Make a new run's workspace and lock it, and return the open folder. Closing it lets go
    of the lock.

    As it starts, the orchestrator deletes the workspace of every run it does not have, but
    not one that is locked. The command line holds the lock from before its copy starts until
    the orchestrator answers. The orchestrator can delete the folder after it is made and
    before it is locked. The folder is then made again.
    """
    workspace.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(HOLD_TRIES):
        workspace.mkdir()
        with contextlib.suppress(FileNotFoundError):
            folder = os.open(workspace, _FOLDER_FLAGS)
            try:
                fcntl.flock(folder, fcntl.LOCK_EX)
                if os.path.samestat(os.fstat(folder), workspace.lstat()):
                    return folder
            except BaseException:
                os.close(folder)
                raise
            os.close(folder)
    raise LocalRunError(
        f"cannot make the workspace {shown(workspace)}: it was deleted {HOLD_TRIES} times"
    )


def _new_or_empty(workspace: Path) -> None:
    """Make the workspace, or take the empty folder `hold_workspace` made. A folder that holds
    anything, or a link, is refused, so that a copy never mixes with another."""
    try:
        workspace.mkdir()
    except FileExistsError:
        if not stat.S_ISDIR(workspace.lstat().st_mode):
            raise
        with os.scandir(workspace) as entries:
            if next(entries, None) is not None:
                raise


async def copy_folder(
    folder: Path, workspace: Path, listing: Listing | None, *, out: Path | None
) -> None:
    """Copy the folder under test into `workspace`, which must be new, or empty as
    `hold_workspace` leaves it.

    `listing` is the files git lists to copy, or None to copy every file in the folder. The
    results folder `out`, if it lies inside the folder, is left out of the copy.
    """
    workspace.parent.mkdir(parents=True, exist_ok=True)
    if listing is None:
        git_dirs = await asyncio.to_thread(_known_git_folders, folder)
        linked = await asyncio.to_thread(_known_linked, folder)
        await asyncio.to_thread(_copy_folder, folder, workspace, out, git_dirs, linked)
    else:
        await asyncio.to_thread(
            functools.partial(
                _copy_files,
                folder,
                workspace,
                listing.names,
                out,
                git_dirs=listing.git_dirs,
                untracked=listing.untracked,
                linked=listing.linked,
            )
        )
