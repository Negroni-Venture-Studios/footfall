"""The copy of the folder under test: which files git lists, what the copy refuses, and how
it copies.

These tests call `footfall.workspace` directly. The tests of a whole run, which copy the folder
as `footfall test` does, are in `test_orchestrator_run.py`.
"""

import contextlib
import errno
import fcntl
import os
import shutil
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from footfall import workspace
from footfall.workspace import LocalRunError
from tests.folders import (
    GIT,
    TOKEN_URL,
    app_files,
    commit_all,
    git,
    git_output,
    hostile_repository,
    linked_file,
    moved_git_folder,
    shaped_folder,
    tracked_two_pages,
    two_pages,
)


def test_outside_git_the_tested_folder_is_the_top(tmp_path: Path) -> None:
    folder = two_pages(tmp_path)
    assert workspace.worktree_top(folder) == folder


def test_a_tested_folder_reached_through_a_link_above_its_checkout_is_accepted(
    tmp_path: Path,
) -> None:
    """Fix round 4, item 5: a link above every checkout on the way is the operator's own, as
    /tmp is on a Mac, and the walk follows it without a refusal."""
    real = tmp_path / "real"
    top = real / "checkout"
    two_pages(top)
    git(top, "init", "-q")
    commit_all(top)
    (tmp_path / "above").symlink_to(real)
    (tmp_path / "relative").symlink_to("real")
    (tmp_path / "twice").symlink_to("above")
    for name in ("above", "relative", "twice"):
        workspace.refuse_a_link_into(tmp_path / name / "checkout" / "app")


def link_in_a_checkout(tmp_path: Path) -> Path:
    """A checkout whose branch commits `app` as a link out of it, to a folder that holds an
    app, and the checkout's top."""
    outside = tmp_path / "outside"
    two_pages(outside)
    top = tmp_path / "code" / "checkout"
    (top / "sub" / "real").mkdir(parents=True)
    (top / "real").mkdir()
    (top / "real" / "kept").write_text("")
    (top / "sub" / "real" / "kept").write_text("")
    (top / "app").symlink_to(outside / "app")
    (top / "sub" / "app").symlink_to(outside / "app")
    git(top, "init", "-q")
    commit_all(top)
    return top


@pytest.mark.parametrize(
    ("link", "target", "named"),
    [
        ("to-top", "code/checkout", "to-top/app"),
        ("to-top", "{tmp}/code/checkout", "to-top/app"),
        ("into", "code/checkout/sub", "into/app"),
        ("above", "code", "above/checkout/app"),
        ("chain", "to-top", "chain/app"),
    ],
)
def test_a_branchs_link_is_refused_when_the_operator_names_the_checkout_by_a_link(
    tmp_path: Path, link: str, target: str, named: str
) -> None:
    """Fix round 4, item 1: the operator names the folder through a link of their own, to
    the checkout's top, into a folder of it, or above it, by a relative or an absolute
    target or through a second link. The walk follows the operator's link to where the
    kernel would, finds the checkout there, and refuses the branch's link below it."""
    link_in_a_checkout(tmp_path)
    (tmp_path / "to-top").symlink_to("code/checkout")
    if link != "to-top" or "{tmp}" in target:
        (tmp_path / link).unlink(missing_ok=True)
        (tmp_path / link).symlink_to(target.format(tmp=tmp_path))
    with pytest.raises(LocalRunError, match="is a link") as refused:
        workspace.refuse_a_link_into(tmp_path / named)
    assert 'app" in the checkout at' in str(refused.value)
    # The control: the operator's own link is no reason to refuse a real folder below it.
    workspace.refuse_a_link_into((tmp_path / named).with_name("real"))


def test_a_link_that_leads_back_to_itself_is_refused_not_followed_for_ever(
    tmp_path: Path,
) -> None:
    (tmp_path / "one").symlink_to("two")
    (tmp_path / "two").symlink_to("one")
    with pytest.raises(LocalRunError, match="more than 40 links"):
        workspace.refuse_a_link_into(tmp_path / "one" / "app")


def test_a_path_that_climbs_out_of_a_checkout_leaves_it(tmp_path: Path) -> None:
    """`..` is followed as the kernel follows it: a path that goes into a checkout and out
    again is above it, where a link is the operator's own."""
    top = link_in_a_checkout(tmp_path)
    real = tmp_path / "real"
    two_pages(real)
    (tmp_path / "code" / "mine").symlink_to(real)
    workspace.refuse_a_link_into(top / ".." / "mine" / "app")
    with pytest.raises(LocalRunError, match="is a link"):
        workspace.refuse_a_link_into(top / "sub" / ".." / "app")


DEVELOPERS_SECRET = "DEVELOPERS_SECRET_5e1f\n"


@pytest.fixture
def own_git_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty home for git, so that the global excludes of whoever runs the tests, which
    may well name `*.env`, decide nothing in a test of the developer's excludes."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


@pytest.fixture
def on_a_mac(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for the platform, so that core.precomposeUnicode counts, as git makes it
    count on macOS alone."""
    monkeypatch.setattr(sys, "platform", "darwin")


def sparse_repository(tmp_path: Path) -> Path:
    """Part B's Minor 1, as the reviewer reproduced it with git 2.54.0: a sparse checkout of
    `app`, the developer's own secrets/prod.env kept out by .git/info/exclude, and a branch
    that tracks secrets/prod.env. Checking the branch out succeeds without a word and leaves
    the developer's file as it was, under a name git now lists as tracked."""
    folder = tmp_path / "repository"
    (folder / "app").mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    (folder / "app" / "serve.py").write_text("print('hi')\n")
    commit_all(folder)
    git(folder, "checkout", "-q", "-b", "tracks-it")
    (folder / "secrets").mkdir()
    (folder / "secrets" / "prod.env").write_text("FROM_THE_BRANCH=1\n")
    commit_all(folder)
    git(folder, "checkout", "-q", "main")
    git(folder, "sparse-checkout", "set", "--cone", "app")
    (folder / "secrets").mkdir()
    (folder / "secrets" / "prod.env").write_text(DEVELOPERS_SECRET)
    with (folder / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write("secrets/\n")
    git(folder, "checkout", "-q", "tracks-it")
    return folder


@pytest.mark.usefixtures("own_git_home")
def test_a_sparse_checkout_is_refused_without_all_files(tmp_path: Path) -> None:
    """Ruling R76: a sparse checkout can leave the developer's file under a name the branch
    tracks, which would then be copied, so outside --all-files it is refused."""
    folder = sparse_repository(tmp_path)
    # The reviewer's finding, as it stands: the developer's content, listed as tracked.
    assert (folder / "secrets" / "prod.env").read_text() == DEVELOPERS_SECRET
    assert "secrets/prod.env" in git_output(folder, "ls-files").splitlines()
    with pytest.raises(LocalRunError, match="sparse checkout") as refused:
        workspace.list_files(folder)
    assert "--all-files" in str(refused.value)
    assert "full checkout" in str(refused.value)


@pytest.mark.usefixtures("own_git_home")
def test_a_tracked_file_your_own_excludes_name_is_refused_once_changed(tmp_path: Path) -> None:
    """Ruling R77, after the reviewer's sequence: with the sparse checkout disabled, git
    leaves the developer's excluded secrets/prod.env in place under the branch's tracked
    name, as a changed file, with no skip-worktree left to refuse. A changed tracked file
    that the developer's own excludes name is refused, by name, whatever the tree's own
    .gitignore says."""
    folder = sparse_repository(tmp_path)
    git(folder, "sparse-checkout", "disable")
    assert (folder / "secrets" / "prod.env").read_text() == DEVELOPERS_SECRET
    assert git_output(folder, "status", "--porcelain").splitlines() == [" M secrets/prod.env"]
    with pytest.raises(LocalRunError) as refused:
        workspace.list_files(folder)
    said = str(refused.value)
    assert '"secrets/prod.env"' in said
    assert "remove or rename" in said
    # The branch cannot undo it with a negation in its own .gitignore.
    (folder / ".gitignore").write_text("!secrets/prod.env\n")
    git(folder, "add", ".gitignore")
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
    with pytest.raises(LocalRunError, match="remove or rename"):
        workspace.list_files(folder)


@pytest.mark.usefixtures("own_git_home")
def test_a_tracked_file_marked_assume_unchanged_counts_as_changed(tmp_path: Path) -> None:
    """Ruling R78, the reviewer's sequence on git 2.54.0: a repository tracks prod.env, which
    .git/info/exclude names; marked assume-unchanged and given new content, it is listed by
    neither `ls-files -m` nor as skip-worktree, so it was copied. An assume-unchanged entry
    counts as changed."""
    folder = tracked_two_pages(tmp_path)
    (folder / "prod.env").write_text("FROM_THE_BRANCH=1\n")
    commit_all(folder)
    with (folder / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write("prod.env\n")
    git(folder, "update-index", "--assume-unchanged", "prod.env")
    (folder / "prod.env").write_text(DEVELOPERS_SECRET)
    assert git_output(folder, "ls-files", "-m") == ""
    assert "H prod.env" in git_output(folder, "ls-files", "-t").splitlines()
    with pytest.raises(LocalRunError, match=r'"prod\.env"') as refused:
        workspace.list_files(folder)
    # Fix round 4, item 4: Footfall cannot know the file changed, and says how to clear the
    # mark if the file is the branch's own.
    said = str(refused.value)
    assert "marked assume-unchanged" in said
    assert "changed in this checkout" not in said
    assert "git update-index --no-assume-unchanged" in said
    assert "remove or rename" in said


@pytest.mark.usefixtures("own_git_home")
def test_a_refusal_tells_a_changed_file_from_one_marked_assume_unchanged(tmp_path: Path) -> None:
    """One refusal names both kinds, each with its own reason."""
    folder = tracked_two_pages(tmp_path)
    (folder / "prod.env").write_text("FROM_THE_BRANCH=1\n")
    commit_all(folder)
    with (folder / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write("prod.env\nserve.py\n")
    git(folder, "update-index", "--assume-unchanged", "prod.env")
    (folder / "serve.py").write_text("print('mine')\n")
    with pytest.raises(LocalRunError) as refused:
        workspace.list_files(folder)
    changed, _, marked = str(refused.value).partition("; also ")
    assert '"serve.py"' in changed
    assert '"prod.env"' not in changed
    assert "in this checkout" in changed
    assert '"prod.env"' in marked
    assert "--no-assume-unchanged" in marked


def reset_and_staged(tmp_path: Path) -> Path:
    """Ruling R79, the reviewer's sequence: the developer keeps app/prod.env out of git by
    .git/info/exclude; a branch tracks that name; after a mixed `git reset` to the branch, a
    routine `git add -u` stages the developer's file. Nothing is then modified in the
    working tree, and the developer's content is under the branch's tracked name. Returns
    the tested folder, one below the checkout's top."""
    top = tmp_path / "checkout"
    folder = two_pages(top)
    git(top, "init", "-q", "-b", "main")
    commit_all(top)
    git(top, "checkout", "-q", "-b", "evil")
    (folder / "prod.env").write_text("FROM_THE_BRANCH=1\n")
    commit_all(top)
    git(top, "checkout", "-q", "main")
    with (top / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write("prod.env\n")
    (folder / "prod.env").write_text(DEVELOPERS_SECRET)
    git(top, "reset", "-q", "evil")
    git(top, "add", "-u")
    assert git_output(top, "ls-files", "-m") == ""
    assert git_output(top, "status", "--porcelain").splitlines() == ["M  app/prod.env"]
    assert (folder / "prod.env").read_text() == DEVELOPERS_SECRET
    return folder


@pytest.mark.usefixtures("own_git_home")
def test_a_staged_file_your_own_excludes_name_is_refused(tmp_path: Path) -> None:
    """Ruling R79: a staged change counts as a change, by its name from the tested folder."""
    folder = reset_and_staged(tmp_path)
    with pytest.raises(LocalRunError, match=r'"prod\.env"') as refused:
        workspace.list_files(folder)
    assert "remove or rename" in str(refused.value)
    assert "app/prod.env" not in str(refused.value)


@pytest.mark.usefixtures("own_git_home")
def test_a_staged_file_nobodys_excludes_name_is_copied(tmp_path: Path) -> None:
    folder = reset_and_staged(tmp_path)
    (folder.parent / ".git" / "info" / "exclude").write_text("")
    assert PurePosixPath("prod.env") in workspace.list_files(folder).names


@pytest.mark.usefixtures("own_git_home")
def test_a_staged_file_that_is_gone_does_not_stop_the_run(tmp_path: Path) -> None:
    """The copy skips a tracked file that is missing, staged or not."""
    folder = reset_and_staged(tmp_path)
    (folder / "prod.env").unlink()
    workspace.list_files(folder)


@pytest.mark.usefixtures("own_git_home")
def test_before_the_first_commit_every_tracked_file_counts_as_changed(tmp_path: Path) -> None:
    """Ruling R79: with no HEAD to compare with, every entry in the index is a change."""
    folder = tracked_two_pages(tmp_path)
    with (folder / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write("serve.py\n")
    with pytest.raises(LocalRunError, match=r'"serve\.py"'):
        workspace.list_files(folder)
    commit_all(folder)
    workspace.list_files(folder)  # the control: committed and unchanged, it is the branch's own


@pytest.mark.usefixtures("own_git_home")
def test_a_tracked_file_named_head_does_not_stop_the_run(tmp_path: Path) -> None:
    """Fix round 5, Minor 1: without `--` after it, git cannot tell the commit HEAD from a
    tracked file of that name, and exits 128 for the whole tree."""
    folder = tracked_two_pages(tmp_path)
    (folder / "HEAD").write_text("a file, not a commit\n")
    commit_all(folder)
    (folder / "HEAD").write_text("changed and staged\n")
    git(folder, "add", "HEAD")
    assert PurePosixPath("HEAD") in workspace.list_files(folder).names
    with (folder / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write("HEAD\n")
    with pytest.raises(LocalRunError, match='"HEAD"'):
        workspace.list_files(folder)


@pytest.mark.usefixtures("own_git_home")
def test_your_repository_excludes_outrank_your_global_ones(tmp_path: Path) -> None:
    """Fix round 5, Minor 4: git reads core.excludesFile first and info/exclude last, so
    info/exclude wins. A negation in the global file does not undo the repository's own
    exclude, and the other way round it does."""
    folder = tracked_two_pages(tmp_path)
    (folder / "prod.env").write_text("FROM_THE_BRANCH=1\n")
    commit_all(folder)
    excludes = tmp_path / "global-ignore"
    git(folder, "config", "core.excludesFile", str(excludes))
    (folder / "prod.env").write_text(DEVELOPERS_SECRET)
    excludes.write_text("!prod.env\n")
    (folder / ".git" / "info" / "exclude").write_text("prod.env\n")
    git(folder, "check-ignore", "-q", "--no-index", "prod.env")  # git's own answer: ignored
    with pytest.raises(LocalRunError, match=r'"prod\.env"'):
        workspace.list_files(folder)
    excludes.write_text("prod.env\n")
    (folder / ".git" / "info" / "exclude").write_text("!prod.env\n")
    assert PurePosixPath("prod.env") in workspace.list_files(folder).names


@pytest.mark.usefixtures("own_git_home")
def test_a_case_variant_of_an_excluded_name_is_refused_on_any_volume(tmp_path: Path) -> None:
    """Ruling R79: with core.ignoreCase false, git matches the developer's `prod.env` to the
    branch's PROD.ENV on no volume, though on a volume that ignores case both names open
    the one file. The listing of excluded names folds the case of ASCII letters whatever
    the setting; ruling R80 sees to every other difference."""
    folder = tracked_two_pages(tmp_path)
    (folder / "PROD.ENV").write_text("FROM_THE_BRANCH=1\n")
    commit_all(folder)
    git(folder, "config", "core.ignoreCase", "false")
    with (folder / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write("prod.env\n")
    (folder / "PROD.ENV").write_text(DEVELOPERS_SECRET)
    assert git_output(folder, "ls-files", "-m").splitlines() == ["PROD.ENV"]
    with pytest.raises(LocalRunError, match=r'"PROD\.ENV"'):
        workspace.list_files(folder)


NFC_NAME = unicodedata.normalize("NFC", "caf\u00e9.env")
NFD_NAME = unicodedata.normalize("NFD", NFC_NAME)
ALIASES = [
    pytest.param("CAF\u00c9.env", NFC_NAME, id="unicode case"),
    pytest.param("PROD.ENV", "prod.env", id="ascii case"),
    pytest.param(NFD_NAME, NFC_NAME, id="nfd over nfc"),
    pytest.param(NFC_NAME, NFD_NAME, id="nfc over nfd"),
]


def tracked_under(folder: Path, tracked: str, sub: str = "") -> None:
    """Put `tracked` in the index of the repository at `folder`, in `sub`, whatever name the
    disk holds, as a checkout of a branch that tracks it leaves the index."""
    done = subprocess.run(
        [GIT, "-C", str(folder), "hash-object", "-w", "--stdin"],
        input=b"FROM_THE_BRANCH=1\n",
        check=True,
        capture_output=True,
    )
    blob = done.stdout.decode().strip()
    git(folder, "update-index", "--add", "--cacheinfo", f"100644,{blob},{sub}{tracked}")


@pytest.mark.parametrize(("tracked", "on_disk"), ALIASES)
@pytest.mark.parametrize("sub", ["", "footfall/"])
@pytest.mark.usefixtures("own_git_home")
def test_a_tracked_name_the_folder_lists_differently_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tracked: str, on_disk: str, sub: str
) -> None:
    """Ruling R80: on a volume that folds case or the form of a letter, the
    developer's file answers to the branch's tracked name, and git's excludes, which fold
    ASCII case at most, do not match the two. A changed tracked name that its folder does
    not list byte for byte is refused. The folder's listing is stood in for here, so that
    this runs on a volume that keeps every name apart."""
    folder = tracked_two_pages(tmp_path)
    git(folder, "config", "core.precomposeUnicode", "false")
    (folder / sub / tracked).write_text(DEVELOPERS_SECRET)
    tracked_under(folder, tracked, sub)
    workspace.list_files(folder)  # the control: the folder lists the tracked name itself
    with (folder / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write(f"{on_disk}\n")
    real = os.listdir

    def aliasing(where: Any) -> list[Any]:
        return [os.fsencode(on_disk) if n == os.fsencode(tracked) else n for n in real(where)]

    monkeypatch.setattr(os, "listdir", aliasing)
    with pytest.raises(LocalRunError, match="differs from the name on disk") as refused:
        workspace.list_files(folder)
    assert workspace.shown(PurePosixPath(sub + tracked)) in str(refused.value)
    # Pass 6, item 5: a clone of a branch that tracks both names would be refused the same
    # way, and checking it out again would not help, so the refusal says what would. So
    # would a clone of a branch that tracks one name this volume cannot keep as spelt.
    assert "by case or by the form of a letter," in str(refused.value)
    assert "this volume cannot keep the name as the branch spells it" in str(refused.value)
    assert "rename it on the branch" in str(refused.value)
    assert "a volume that keeps names exactly as they are spelt" in str(refused.value)


def listed_as(monkeypatch: pytest.MonkeyPatch, tracked: str, on_disk: str) -> None:
    """Stand in for os.listdir, so that every folder shows the name `tracked` as `on_disk`."""
    real = os.listdir

    def aliasing(where: Any) -> list[Any]:
        return [os.fsencode(on_disk) if n == os.fsencode(tracked) else n for n in real(where)]

    monkeypatch.setattr(os, "listdir", aliasing)


@pytest.mark.usefixtures("own_git_home")
def test_a_tracked_folder_the_disk_lists_differently_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling R80, pass 6: every part of the path is looked for, not the last alone. The
    branch tracks a file in a folder whose name the top lists in another case."""
    folder = tracked_two_pages(tmp_path)
    git(folder, "config", "core.precomposeUnicode", "false")
    (folder / "CAF\u00c9").mkdir()
    (folder / "CAF\u00c9" / "prod.env").write_text(DEVELOPERS_SECRET)
    tracked_under(folder, "prod.env", "CAF\u00c9/")
    workspace.list_files(folder)  # the control: the top lists the folder as it is tracked
    listed_as(monkeypatch, "CAF\u00c9", "caf\u00e9")
    with pytest.raises(LocalRunError, match="differs from the name on disk") as refused:
        workspace.list_files(folder)
    assert workspace.shown(PurePosixPath("CAF\u00c9/prod.env")) in str(refused.value)


KELVIN_NAME = "\u212aey.env"  # KELVIN SIGN, which NFC makes a plain K and git leaves alone


@pytest.mark.usefixtures("own_git_home", "on_a_mac")
def test_a_name_git_does_not_compose_is_not_composed_before_the_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pass 6, item 1: NFC also swaps a singleton for its equivalent, as the KELVIN SIGN
    for K, where git's precompose only joins a letter to its accent. A volume that holds
    both spellings as one file lists the developer's excluded file by the sign; the branch
    tracks the plain K. Composed by NFC the two looked alike, and the file was copied."""
    folder = tracked_two_pages(tmp_path)
    git(folder, "config", "core.precomposeUnicode", "true")
    (folder / "Key.env").write_text(DEVELOPERS_SECRET)
    tracked_under(folder, "Key.env")
    with (folder / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write(f"{KELVIN_NAME}\n")
    listed_as(monkeypatch, "Key.env", KELVIN_NAME)
    with pytest.raises(LocalRunError, match="differs from the name on disk") as refused:
        workspace.list_files(folder)
    assert '"Key.env"' in str(refused.value)


@pytest.mark.parametrize(
    ("raw", "as_git_reads_it"),
    [
        pytest.param("\u00e9e\u0301.env", "\u00e9\u00e9.env", id="partly decomposed"),
        pytest.param("a\u0301\u0323.env", "\u00e1\u0323.env", id="marks out of order"),
        pytest.param("\u212ae\u0301.env", "\u212a\u00e9.env", id="singleton by a decomposed"),
    ],
)
@pytest.mark.usefixtures("own_git_home", "on_a_mac")
def test_a_name_git_may_compose_some_other_way_matches_no_tracked_name(
    tmp_path: Path, raw: str, as_git_reads_it: str
) -> None:
    """Ruling R82: a listed name that is neither composed nor exactly its composed form
    decomposed is one git may still compose, into a name that is not the tracked one. The
    branch tracks the raw spelling, the developer's excludes name the spelling git reads,
    and the raw name, kept as it was, matched the tracked one. It now matches nothing."""
    assert unicodedata.normalize("NFC", raw) == unicodedata.normalize("NFC", as_git_reads_it)
    folder = tracked_two_pages(tmp_path)
    git(folder, "config", "core.precomposeUnicode", "false")
    (folder / raw).write_text("FROM_THE_BRANCH=1\n")
    commit_all(folder)
    assert (
        raw.encode()
        in subprocess.run(
            [GIT, "-C", str(folder), "ls-files", "-z"], check=True, capture_output=True
        ).stdout
    )
    with (folder / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write(f"{as_git_reads_it}\n")
    (folder / raw).write_text(DEVELOPERS_SECRET)
    workspace.list_files(folder)  # the control: uncomposed, the folder lists the tracked name
    git(folder, "config", "core.precomposeUnicode", "true")
    with pytest.raises(LocalRunError, match="differs from the name on disk") as refused:
        workspace.list_files(folder)
    assert workspace.shown(PurePosixPath(raw)) in str(refused.value)


@pytest.mark.parametrize("which", ["footfall/briefs", ""])
@pytest.mark.usefixtures("own_git_home")
def test_a_folder_that_cannot_be_listed_is_named_with_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    """Pass 6, item 4: a folder that can be searched but not listed holds no name that
    "differs"; the refusal names the folder, the tested one by its own name, and the
    error."""
    folder = tracked_two_pages(tmp_path)
    real = os.listdir

    def unlistable(where: Any) -> list[Any]:
        if Path(os.fsdecode(where)) == folder / which:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(where)

    monkeypatch.setattr(os, "listdir", unlistable)
    with pytest.raises(LocalRunError, match="cannot list") as refused:
        workspace.list_files(folder)
    said = str(refused.value)
    if which:
        assert said.startswith(f'cannot list "{which}" in {workspace.shown(folder)} (')
    else:
        assert said.startswith(f"cannot list {workspace.shown(folder)} (")
    assert "Permission denied" in said
    assert "the changed, staged, or assume-unchanged files" in said
    assert "differs from the name on disk" not in said


@pytest.mark.parametrize(("tracked", "on_disk"), ALIASES)
@pytest.mark.usefixtures("own_git_home")
def test_a_tracked_name_that_opens_your_file_by_another_name_is_refused(
    tmp_path: Path, tracked: str, on_disk: str
) -> None:
    """Ruling R80 on a real volume: the developer's excluded file is on disk under one name,
    the branch tracks another that opens it, and nothing is stood in for."""
    folder = tracked_two_pages(tmp_path)
    git(folder, "config", "core.precomposeUnicode", "false")
    (folder / on_disk).write_text(DEVELOPERS_SECRET)
    if not (folder / tracked).exists() or os.fsencode(tracked) in os.listdir(os.fsencode(folder)):  # noqa: PTH208  # the names as bytes
        pytest.skip("this volume keeps the two names apart, or stores one as the other")
    tracked_under(folder, tracked)
    with (folder / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write(f"{on_disk}\n")
    with pytest.raises(LocalRunError, match="differs from the name on disk") as refused:
        workspace.list_files(folder)
    assert workspace.shown(PurePosixPath(tracked)) in str(refused.value)


@pytest.mark.parametrize(("platform", "composes"), [("linux", False), ("darwin", True)])
@pytest.mark.usefixtures("own_git_home")
def test_listed_names_are_composed_only_where_git_composes_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, composes: bool
) -> None:
    """Ruling R82: git honours core.precomposeUnicode on macOS alone. Elsewhere a decomposed
    name the branch tracks is the name git reads from the folder, whatever the setting, and
    is no reason to refuse."""
    folder = tracked_two_pages(tmp_path)
    git(folder, "config", "core.precomposeUnicode", "false")
    (folder / NFD_NAME).write_text("FROM_THE_BRANCH=1\n")
    tracked_under(folder, NFD_NAME)
    git(folder, "config", "core.precomposeUnicode", "true")
    monkeypatch.setattr(sys, "platform", platform)
    if composes:
        with pytest.raises(LocalRunError, match="differs from the name on disk"):
            workspace.list_files(folder)
    else:
        assert PurePosixPath(NFD_NAME) in workspace.list_files(folder).names


@pytest.mark.usefixtures("own_git_home", "on_a_mac")
def test_a_decomposed_tracked_name_is_refused_where_git_composes_what_it_reads(
    tmp_path: Path,
) -> None:
    """Ruling R80: with core.precomposeUnicode true, git composes each name it reads from a
    folder before it matches an exclude, so a tree's decomposed name is matched to nothing.
    The folder's names are composed the same way before the tracked name is looked for."""
    folder = tracked_two_pages(tmp_path)
    git(folder, "config", "core.precomposeUnicode", "false")
    (folder / NFD_NAME).write_text(DEVELOPERS_SECRET)
    tracked_under(folder, NFD_NAME)
    assert (
        NFD_NAME.encode()
        in subprocess.run(
            [GIT, "-C", str(folder), "ls-files", "-z"], check=True, capture_output=True
        ).stdout
    )
    if NFD_NAME.encode() in os.listdir(os.fsencode(folder)):  # noqa: PTH208  # the names as bytes
        workspace.list_files(folder)  # the control: git reads the name as the folder holds it
    git(folder, "config", "core.precomposeUnicode", "true")
    with pytest.raises(LocalRunError, match="differs from the name on disk"):
        workspace.list_files(folder)


@pytest.mark.usefixtures("own_git_home", "on_a_mac")
def test_a_composed_tracked_name_over_a_decomposed_file_is_read_where_git_composes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The usual state on a Mac: the index holds the composed name, the folder lists the
    decomposed one, and git composes what it reads, so the two are one name to its
    excludes. The listing is stood in for, so that this is reached on any volume."""
    folder = tracked_two_pages(tmp_path)
    git(folder, "config", "core.precomposeUnicode", "true")
    (folder / NFC_NAME).write_text("FROM_THE_BRANCH=1\n")
    tracked_under(folder, NFC_NAME)
    listed_as(monkeypatch, NFC_NAME, NFD_NAME)
    assert PurePosixPath(NFC_NAME) in workspace.list_files(folder).names
    git(folder, "config", "core.precomposeUnicode", "false")
    with pytest.raises(LocalRunError, match="differs from the name on disk"):
        workspace.list_files(folder)  # the control: uncomposed, the listing differs


@pytest.mark.usefixtures("own_git_home")
def test_a_deleted_tracked_file_your_excludes_name_does_not_stop_the_run(tmp_path: Path) -> None:
    """Fix round 3, Minor 1: `ls-files -m` lists an unstaged deletion, but the copy skips a
    tracked file that is missing, so a deleted file your excludes name is no reason to stop."""
    folder = tracked_two_pages(tmp_path)
    (folder / "prod.env").write_text("FROM_THE_BRANCH=1\n")
    commit_all(folder)
    with (folder / ".git" / "info" / "exclude").open("a") as exclude:
        exclude.write("prod.env\n")
    (folder / "prod.env").unlink()
    assert git_output(folder, "ls-files", "-m").splitlines() == ["prod.env"]
    workspace.list_files(folder)


@pytest.mark.parametrize("where", ["XDG_CONFIG_HOME", "HOME"])
@pytest.mark.usefixtures("own_git_home")
def test_the_default_global_excludes_are_read_where_git_reads_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Fix round 3, Minor 2: with core.excludesFile unset, git reads
    $XDG_CONFIG_HOME/git/ignore, or $HOME/.config/git/ignore without it."""
    folder = tracked_two_pages(tmp_path)
    commit_all(folder)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    config = home / ".config"
    if where == "XDG_CONFIG_HOME":
        config = tmp_path / "xdg"
        monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    (config / "git").mkdir(parents=True)
    (config / "git" / "ignore").write_text("serve.py\n")
    (folder / "serve.py").write_text("print('mine')\n")
    with pytest.raises(LocalRunError, match=r'"serve\.py"'):
        workspace.list_files(folder)


@pytest.mark.usefixtures("own_git_home")
def test_with_no_home_a_changed_tracked_file_is_read_without_a_git_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix round 3, Minor 2: with HOME and XDG_CONFIG_HOME unset, a default of "~/..." made
    git exit 128, so any run with a changed tracked file stopped on git's error."""
    folder = tracked_two_pages(tmp_path)
    commit_all(folder)
    (folder / "serve.py").write_text("print('mine')\n")
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert PurePosixPath("serve.py") in workspace.list_files(folder).names


@pytest.mark.usefixtures("own_git_home")
def test_a_relative_core_excludes_file_is_read_from_the_checkouts_top(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix round 3, Minor 2: git opens a relative core.excludesFile from the worktree's top,
    not from wherever Footfall runs, and not from the tested folder, which here lies one
    folder below the top."""
    top = tmp_path / "checkout"
    folder = two_pages(top)
    git(top, "init", "-q")
    commit_all(top)
    (top / "my-excludes").write_text("serve.py\n")
    git(top, "config", "core.excludesFile", "my-excludes")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    (folder / "serve.py").write_text("print('mine')\n")
    with pytest.raises(LocalRunError, match=r'"serve\.py"'):
        workspace.list_files(folder)


@pytest.mark.usefixtures("own_git_home")
def test_a_changed_tracked_file_the_global_excludes_name_is_refused(tmp_path: Path) -> None:
    folder = tracked_two_pages(tmp_path)
    commit_all(folder)
    excludes = tmp_path / "global-ignore"
    excludes.write_text("serve.py\n")
    git(folder, "config", "core.excludesFile", str(excludes))
    workspace.list_files(folder)  # the control: unchanged, it is the branch's own
    (folder / "serve.py").write_text("print('mine')\n")
    with pytest.raises(LocalRunError, match=r'"serve\.py"'):
        workspace.list_files(folder)
    excludes.write_text("")
    workspace.list_files(folder)  # the control: changed, but nobody's excludes name it


@pytest.mark.parametrize("flags", [["--skip-worktree"], ["--skip-worktree", "--assume-unchanged"]])
@pytest.mark.usefixtures("own_git_home")
def test_a_file_git_skips_in_the_working_tree_is_refused_without_all_files(
    tmp_path: Path, flags: list[str]
) -> None:
    """A file marked skip-worktree by hand, with no sparse checkout, is the same hazard,
    and marking it assume-unchanged as well, which no exclude names here, does not hide it."""
    folder = tracked_two_pages(tmp_path)
    commit_all(folder)
    workspace.list_files(folder)  # the control: a full checkout is read as before
    for flag in flags:
        git(folder, "update-index", flag, "serve.py")
    tag = "s" if len(flags) > 1 else "S"
    assert f"{tag} serve.py" in git_output(folder, "ls-files", "-v").splitlines()
    with pytest.raises(LocalRunError, match="--all-files"):
        workspace.list_files(folder)


def test_the_copy_never_writes_through_a_link_in_the_workspace(tmp_path: Path) -> None:
    # A link already in the workspace, where a folder should be, is never written through.
    outside = tmp_path / "outside"
    outside.mkdir()
    target_tree = tmp_path / "workspace"
    target_tree.mkdir()
    (target_tree / "keys").symlink_to(outside)
    folder = tmp_path / "source"
    (folder / "keys").mkdir(parents=True)
    (folder / "keys" / "x").write_text("data\n")
    source = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    target = os.open(target_tree, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(LocalRunError, match="keys"):
            workspace._copy_name(source, target, PurePosixPath("keys/x"))
    finally:
        os.close(source)
        os.close(target)
    assert list(outside.iterdir()) == []


def test_a_repository_cannot_make_git_run_a_command(tmp_path: Path) -> None:
    marker = tmp_path / "marker"
    folder = tmp_path / "hostile"
    hostile_repository(folder, marker)
    # Footfall refuses the folder before it lists the untracked files, since git skips a file
    # in its working tree (ruling R76)...
    with pytest.raises(LocalRunError, match="--all-files"):
        workspace.list_files(folder, untracked=True)
    # ...and the listing that reads ignores, run as Footfall runs git, runs no command either.
    asked = ["ls-files", "-z", "--others", "--exclude-standard"]
    try:
        listed = workspace._run_git(workspace._git(), folder, asked)
    except LocalRunError as error:
        # Some versions of git refuse the folder rather than read it without the object.
        assert "git cannot read the files" in str(error)
    else:
        assert b"notes.txt" in listed.split(b"\0")  # git ran, and read the folder
    assert not marker.exists()


def test_git_runs_with_a_bare_environment_and_no_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = two_pages(tmp_path)
    git(folder, "init", "-q")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-a-real-key")  # gitleaks:allow
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("LANG", "en_GB.UTF-8")
    monkeypatch.setenv("SOMETHING_ELSE", "not for git")
    calls: list[tuple[list[str], dict[str, Any]]] = []
    real_run = subprocess.run

    def run(command: list[str], **options: Any) -> Any:
        calls.append((command, options))
        return real_run(command, **options)

    monkeypatch.setattr(subprocess, "run", run)
    listing = workspace.list_files(folder, untracked=True)
    assert PurePosixPath("footfall.toml") in listing.names
    # ls-files with each name's status, the sparse-checkout setting, rev-parse for the last
    # commit, of which there is none, ls-files for changed files, ls-files for the untracked
    # files, then rev-parse for the git folder, the common one and a superproject, each run
    # the same safe way.
    assert len(calls) == 8
    assert "--show-superproject-working-tree" in calls[-1][0]
    allowed = {"PATH", "HOME", "XDG_CONFIG_HOME", "LANG", "LC_ALL"}
    for command, options in calls:
        assert not any("safe.directory" in part for part in command)
        assert options["stdin"] is subprocess.DEVNULL
        assert options["start_new_session"] is True  # no terminal of the developer's to read
        env = options["env"]
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["GIT_OPTIONAL_LOCKS"] == "0"
        assert env["GIT_NO_LAZY_FETCH"] == "1"
        assert env["GIT_ALLOW_PROTOCOL"] == ""
        assert env["LANG"] == "en_GB.UTF-8"
        assert set(env) - allowed == {
            "GIT_TERMINAL_PROMPT",
            "GIT_OPTIONAL_LOCKS",
            "GIT_NO_LAZY_FETCH",
            "GIT_ALLOW_PROTOCOL",
        }


def test_the_git_folder_is_refused_whatever_it_is_called(tmp_path: Path) -> None:
    folder = tmp_path / "source"
    (folder / "meta").mkdir(parents=True)
    (folder / "meta" / "config").write_text("url = https://token-not-real@example.com\n")
    info = (folder / "meta").stat()
    with pytest.raises(LocalRunError, match="git folder"):
        workspace._copy_files(
            folder,
            tmp_path / "workspace",
            [PurePosixPath("meta/config")],
            tmp_path / "out",
            git_dirs=frozenset({(info.st_dev, info.st_ino)}),
        )
    assert not (tmp_path / "workspace" / "meta").exists()


def test_a_folder_that_cannot_be_opened_is_not_called_a_link(tmp_path: Path) -> None:
    folder = tmp_path / "source"
    (folder / "locked").mkdir(parents=True)
    (folder / "locked" / "x").write_text("data\n")
    (folder / "locked").chmod(0)
    try:
        with pytest.raises(LocalRunError) as caught:
            workspace._copy_files(
                folder, tmp_path / "workspace", [PurePosixPath("locked/x")], tmp_path / "out"
            )
    finally:
        (folder / "locked").chmod(0o755)
    assert 'cannot open "locked" (Permission denied)' in str(caught.value)
    assert "link" not in str(caught.value)


def copy_with(how: str, folder: Path, target: Path, out: Path) -> None:
    if how == "files":
        workspace._copy_files(folder, target, [PurePosixPath("page.html")], out)
    else:
        workspace._copy_folder(folder, target, out)


@pytest.mark.parametrize("how", ["files", "folder"])
def test_the_workspace_must_be_new_or_empty(tmp_path: Path, how: str) -> None:
    folder = tmp_path / "source"
    folder.mkdir()
    (folder / "page.html").write_text("<p>Copied</p>")
    full = tmp_path / "full"
    full.mkdir()
    (full / "stale").write_text("left from another copy")
    with pytest.raises(FileExistsError):
        copy_with(how, folder, full, tmp_path / "out")
    assert sorted(p.name for p in full.iterdir()) == ["stale"]
    (tmp_path / "empty").mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(tmp_path / "empty", target_is_directory=True)
    with pytest.raises(FileExistsError):
        copy_with(how, folder, linked, tmp_path / "out")
    assert list((tmp_path / "empty").iterdir()) == []


@pytest.mark.parametrize("how", ["files", "folder"])
def test_a_copy_fills_the_empty_workspace_a_hold_made(tmp_path: Path, how: str) -> None:
    folder = tmp_path / "source"
    folder.mkdir()
    (folder / "page.html").write_text("<p>Copied</p>")
    target = tmp_path / "workspaces" / "run"
    held = workspace.hold_workspace(target)
    try:
        copy_with(how, folder, target, tmp_path / "out")
    finally:
        os.close(held)
    assert (target / "page.html").read_text() == "<p>Copied</p>"


def can_lock(folder: Path) -> bool:
    """Whether a second open of the folder can take its lock, as the orchestrator's sweep does."""
    other = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        os.close(other)
    return True


def test_a_held_workspace_is_new_empty_and_locked_until_it_is_let_go(tmp_path: Path) -> None:
    target = tmp_path / "workspaces" / "run"
    held = workspace.hold_workspace(target)
    try:
        assert list(target.iterdir()) == []
        assert os.path.samestat(os.fstat(held), target.lstat())
        assert not can_lock(target)
    finally:
        os.close(held)
    assert can_lock(target)


def test_a_workspace_deleted_before_it_is_locked_is_made_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "workspaces" / "run"
    real = fcntl.flock
    deleted: list[Path] = []

    def deleted_first(fd: int, operation: int) -> None:
        if not deleted:  # the orchestrator's sweep deletes the folder before it is locked
            target.rmdir()
            deleted.append(target)
        real(fd, operation)

    monkeypatch.setattr(fcntl, "flock", deleted_first)
    held = workspace.hold_workspace(target)
    monkeypatch.undo()
    try:
        assert deleted == [target]
        assert os.path.samestat(os.fstat(held), target.lstat())
        assert not can_lock(target)
    finally:
        os.close(held)


def test_a_workspace_deleted_every_time_is_given_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "workspaces" / "run"
    deleted: list[Path] = []

    def always_deleted(fd: int, operation: int) -> None:
        target.rmdir()
        deleted.append(target)

    monkeypatch.setattr(fcntl, "flock", always_deleted)
    with pytest.raises(LocalRunError, match="deleted 3 times"):
        workspace.hold_workspace(target)
    assert len(deleted) == workspace.HOLD_TRIES == 3
    assert not target.exists()


# ---------------------------------------------------------------- git folders, cleanup pass


@pytest.mark.parametrize(
    ("head", "objects", "commondir"),
    [
        ("file", "folder", None),
        ("link", "folder", None),  # git -c core.preferSymlinkRefs=true makes HEAD a link
        ("file", "link", None),
        ("link", "link", None),
        (None, None, "file"),
        (None, None, "link"),
    ],
)
def test_a_git_folder_is_known_by_its_shape_whether_its_parts_are_links(
    tmp_path: Path, head: str | None, objects: str | None, commondir: str | None
) -> None:
    meta = tmp_path / "meta"
    (meta / "refs" / "heads").mkdir(parents=True)
    (meta / "refs" / "heads" / "main").write_text("0" * 40 + "\n")
    (meta / "store").mkdir()
    (meta / "common.txt").write_text("../other\n")
    for name, kind, target in (
        ("HEAD", head, "refs/heads/main"),
        ("objects", objects, "store"),
        ("commondir", commondir, "common.txt"),
    ):
        if kind == "link":
            (meta / name).symlink_to(target)
        elif kind == "file":
            (meta / name).write_text("ref: refs/heads/main\n")
        elif kind == "folder":
            (meta / name).mkdir()
    assert workspace._shaped_like_a_git_folder(lambda name: workspace._kind(str(meta / name)))


def test_an_ordinary_folder_is_not_shaped_like_a_git_folder(tmp_path: Path) -> None:
    # Any link counts as `objects`, even a dangling one, so the folder is not git-shaped only
    # because it has no HEAD: HEAD.md is not HEAD.
    (tmp_path / "objects").symlink_to("nowhere")
    (tmp_path / "HEAD.md").write_text("a heading\n")
    assert not workspace._shaped_like_a_git_folder(
        lambda name: workspace._kind(str(tmp_path / name))
    )


def test_a_head_beside_a_dangling_objects_link_is_shaped_like_a_git_folder(tmp_path: Path) -> None:
    (tmp_path / "objects").symlink_to("nowhere")
    (tmp_path / "HEAD").write_text("ref: refs/heads/main\n")
    assert workspace._shaped_like_a_git_folder(lambda name: workspace._kind(str(tmp_path / name)))


def test_all_files_warns_once_for_each_folder_shaped_like_a_git_folder(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "source"
    app_files(folder)
    shaped_folder(folder / "vendor" / "meta", "a", "b", "c")
    shaped_folder(folder / "lib" / "cache", "d")
    with caplog.at_level("WARNING", logger="footfall.workspace"):
        workspace._copy_folder(folder, tmp_path / "workspace", tmp_path / "out")
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 2, warnings
    assert any("vendor/meta" in w for w in warnings) and any("lib/cache" in w for w in warnings)
    assert all("shaped like a git folder" in w for w in warnings)
    assert not (tmp_path / "workspace" / "vendor" / "meta").exists()


def test_git_only_copy_warns_once_for_each_folder_it_leaves_out(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "source"
    app_files(folder)
    shaped_folder(folder / "vendor" / "meta", "a", "b", "c")
    names = [PurePosixPath("serve.py"), *(PurePosixPath(f"vendor/meta/{n}") for n in "abc")]
    with caplog.at_level("WARNING", logger="footfall.workspace"):
        workspace._copy_files(
            folder,
            tmp_path / "workspace",
            names,
            tmp_path / "out",
            untracked=frozenset(names[1:]),
        )
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1, warnings
    assert "vendor/meta" in warnings[0] and "shaped like a git folder" in warnings[0]
    assert (tmp_path / "workspace" / "serve.py").exists()
    assert not (tmp_path / "workspace" / "vendor").exists()


@pytest.mark.parametrize("tracked", [True, False])
@pytest.mark.parametrize("config", ["config", "config.worktree"])
def test_a_hard_link_to_the_git_configuration_is_refused(
    tmp_path: Path, config: str, tracked: bool
) -> None:
    """A hostile archive, once extracted, can leave a hard link to .git/config in the
    worktree, under any name, and an index that tracks it: it is the same file, token and
    all, so it is never copied."""
    folder = tmp_path / "source"
    app_files(folder)
    git(folder, "init", "-q")
    git(folder, "config", "remote.origin.url", TOKEN_URL)
    if config == "config.worktree":
        (folder / ".git" / "config.worktree").write_text(f"[remote]\n\turl = {TOKEN_URL}\n")
    os.link(folder / ".git" / config, folder / "settings.ini")
    if tracked:
        git(folder, "add", "settings.ini")
    listing = workspace.list_files(folder, untracked=not tracked)
    assert PurePosixPath("settings.ini") in listing.names
    with pytest.raises(LocalRunError, match="git configuration"):
        workspace._copy_files(
            folder,
            tmp_path / "git-only",
            listing.names,
            tmp_path / "out",
            git_dirs=listing.git_dirs,
            untracked=listing.untracked,
        )
    with pytest.raises(LocalRunError, match="git configuration"):
        workspace._copy_folder(
            folder, tmp_path / "all-files", tmp_path / "out", workspace._known_git_folders(folder)
        )


def test_a_copy_of_the_configuration_that_is_not_the_same_file_is_copied(tmp_path: Path) -> None:
    """Only the file itself is refused; a copy of its text is the app's own business."""
    folder = tmp_path / "source"
    app_files(folder)
    git(folder, "init", "-q")
    shutil.copy(folder / ".git" / "config", folder / "settings.ini")
    listing = workspace.list_files(folder, untracked=True)
    workspace._copy_files(
        folder,
        tmp_path / "workspace",
        listing.names,
        tmp_path / "out",
        git_dirs=listing.git_dirs,
        untracked=listing.untracked,
    )
    assert (tmp_path / "workspace" / "settings.ini").exists()


@pytest.mark.parametrize(
    "inside", ["modules/sub/config", "modules/a/b/config", "worktrees/other/config.worktree"]
)
@pytest.mark.parametrize("all_files", [False, True])
def test_a_hard_link_to_any_file_of_the_git_folder_is_refused(
    tmp_path: Path, inside: str, all_files: bool
) -> None:
    """A submodule's configuration, or another worktree's, holds its remote, token and all."""
    folder = tmp_path / "source"
    app_files(folder)
    git(folder, "init", "-q")
    target = folder / ".git" / inside
    target.parent.mkdir(parents=True)
    target.write_text(f"[remote]\n\turl = {TOKEN_URL}\n")
    os.link(target, folder / "notes.cfg")
    with pytest.raises(LocalRunError, match="git configuration"):
        if all_files:
            workspace._copy_folder(
                folder,
                tmp_path / "copy",
                tmp_path / "out",
                workspace._known_git_folders(folder),
                workspace._known_linked(folder),
            )
        else:
            listing = workspace.list_files(folder, untracked=True)
            workspace._copy_files(
                folder,
                tmp_path / "copy",
                listing.names,
                tmp_path / "out",
                git_dirs=listing.git_dirs,
                untracked=listing.untracked,
                linked=listing.linked,
            )


def test_files_linked_to_each_other_in_the_worktree_are_copied(tmp_path: Path) -> None:
    folder = tmp_path / "source"
    app_files(folder)
    git(folder, "init", "-q")
    os.link(folder / "serve.py", folder / "serve-again.py")
    listing = workspace.list_files(folder, untracked=True)
    workspace._copy_files(
        folder,
        tmp_path / "copy",
        listing.names,
        tmp_path / "out",
        git_dirs=listing.git_dirs,
        untracked=listing.untracked,
        linked=listing.linked,
    )
    assert (tmp_path / "copy" / "serve-again.py").read_text() == "print('not run in these tests')\n"


def walked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every folder the linked-file walk starts from."""
    tops: list[str] = []
    real_walk = os.walk

    def recording(top: Any, *args: Any, **kwargs: Any) -> Any:
        tops.append(str(top))
        return real_walk(top, *args, **kwargs)

    monkeypatch.setattr(os, "walk", recording)
    return tops


def test_the_git_folder_is_walked_once_for_linked_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository's own git folder is its common folder too; walk it once."""
    folder = tmp_path / "source"
    app_files(folder)
    git(folder, "init", "-q")
    os.link(folder / "serve.py", folder / "serve-again.py")
    tops = walked(monkeypatch)
    listing = workspace.list_files(folder)
    assert not listing.linked.holds((folder / "serve-again.py").lstat())
    assert tops == [str((folder / ".git").resolve())]


def test_a_worktrees_git_folder_inside_the_common_one_is_not_walked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = tmp_path / "main"
    app_files(main)
    git(main, "init", "-q")
    commit_all(main)
    git(main, "worktree", "add", "-q", str(tmp_path / "other"))
    other = tmp_path / "other"
    os.link(other / "serve.py", other / "serve-again.py")
    tops = walked(monkeypatch)
    listing = workspace.list_files(other)
    assert not listing.linked.holds((other / "serve-again.py").lstat())
    assert tops == [str((main / ".git").resolve())]


def test_a_git_folder_that_cannot_be_read_refuses_the_copy_of_a_linked_file(
    tmp_path: Path,
) -> None:
    """The walk fails closed: a folder it cannot read might hold the file's other name."""
    folder = tmp_path / "source"
    app_files(folder)
    git(folder, "init", "-q")
    locked = folder / ".git" / "modules"
    locked.mkdir()
    os.link(folder / "serve.py", folder / "serve-again.py")
    listing = workspace.list_files(folder, untracked=True)
    locked.chmod(0)
    try:
        with pytest.raises(LocalRunError, match="could not be read"):
            workspace._copy_files(
                folder,
                tmp_path / "copy",
                listing.names,
                tmp_path / "out",
                git_dirs=listing.git_dirs,
                untracked=listing.untracked,
                linked=listing.linked,
            )
    finally:
        locked.chmod(0o755)


def test_a_file_with_one_name_needs_no_walk_however_unreadable_the_git_folder(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "source"
    app_files(folder)
    git(folder, "init", "-q")
    locked = folder / ".git" / "modules"
    locked.mkdir()
    listing = workspace.list_files(folder, untracked=True)
    locked.chmod(0)
    try:
        workspace._copy_files(
            folder,
            tmp_path / "copy",
            listing.names,
            tmp_path / "out",
            git_dirs=listing.git_dirs,
            untracked=listing.untracked,
            linked=listing.linked,
        )
    finally:
        locked.chmod(0o755)
    assert (tmp_path / "copy" / "serve.py").exists()


def test_a_link_to_the_superprojects_git_configuration_is_refused(tmp_path: Path) -> None:
    """Testing a submodule's folder, a hard link to the superproject's configuration, whose
    remote can hold a token, is refused like one to the submodule's own."""
    source = tmp_path / "library"
    app_files(source)
    git(source, "init", "-q")
    commit_all(source)
    outer = tmp_path / "outer"
    outer.mkdir()
    git(outer, "init", "-q")
    (outer / "README.md").write_text("outer\n")
    commit_all(outer)
    git(outer, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "lib")
    git(outer, "config", "remote.origin.url", TOKEN_URL)
    folder = outer / "lib"
    os.link(outer / ".git" / "config", folder / "notes.cfg")
    listing = workspace.list_files(folder, untracked=True)
    with pytest.raises(LocalRunError, match="git configuration"):
        workspace._copy_files(
            folder,
            tmp_path / "copy",
            listing.names,
            tmp_path / "out",
            git_dirs=listing.git_dirs,
            untracked=listing.untracked,
            linked=listing.linked,
        )


def test_a_failed_superproject_lookup_refuses_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under --all-files, git reads the repository but cannot say whether it is a submodule:
    the copy is refused, rather than made with no hard-link check at all."""
    folder = tmp_path / "source"
    app_files(folder)
    git(folder, "init", "-q")
    git(folder, "config", "remote.origin.url", TOKEN_URL)
    os.link(folder / ".git" / "config", folder / "settings.ini")

    def fails(git: str, folder: Path, **options: Any) -> list[Path]:
        raise LocalRunError("git cannot read the files in the folder (it failed)")

    monkeypatch.setattr(workspace, "_superproject_git_folders", fails)
    with pytest.raises(LocalRunError, match="it failed"):
        workspace._known_linked(folder)


@pytest.mark.parametrize("untracked", [False, True])
def test_a_link_to_the_config_of_the_repository_around_a_nested_one_is_refused(
    tmp_path: Path, untracked: bool
) -> None:
    """Testing a nested repository that is not a submodule, git names no superproject, so the
    repository around it is found as git would find it, and a hard link to its configuration
    is refused, as --all-files refuses it. Untracked, the link is copied only on request."""
    outer = tmp_path / "outer"
    outer.mkdir()
    git(outer, "init", "-q")
    git(outer, "config", "remote.origin.url", TOKEN_URL)
    folder = outer / "nested"
    app_files(folder)
    git(folder, "init", "-q")
    git(folder, "add", ".")
    os.link(outer / ".git" / "config", folder / "notes.cfg")
    # The control: git names no superproject here.
    assert git_output(folder, "rev-parse", "--show-superproject-working-tree") == ""
    listing = workspace.list_files(folder, untracked=untracked)
    assert (PurePosixPath("notes.cfg") in listing.names) is untracked
    with contextlib.ExitStack() as refused:
        if untracked:
            refused.enter_context(pytest.raises(LocalRunError, match="git configuration"))
        workspace._copy_files(
            folder,
            tmp_path / "git-only",
            listing.names,
            tmp_path / "out",
            git_dirs=listing.git_dirs,
            untracked=listing.untracked,
            linked=listing.linked,
        )
    if not untracked:
        assert (tmp_path / "git-only" / "serve.py").exists()
        assert not (tmp_path / "git-only" / "notes.cfg").exists()
    with pytest.raises(LocalRunError, match="git configuration"):
        workspace._copy_folder(
            folder,
            tmp_path / "all-files",
            tmp_path / "out",
            workspace._known_git_folders(folder),
            workspace._known_linked(folder),
        )


def test_git_mode_refuses_a_linked_file_when_a_git_entry_above_cannot_be_followed(
    tmp_path: Path,
) -> None:
    """git reads the repository, but a `.git` above it is a link discovery will not follow,
    so the folders around it are unknown: a file with another name is refused, no other."""
    above = tmp_path / "above"
    above.mkdir()
    (above / ".git").symlink_to(shaped_folder(tmp_path / "elsewhere"))
    folder = above / "app"
    app_files(folder)
    git(folder, "init", "-q")
    git(folder, "add", ".")
    listing = workspace.list_files(folder)
    assert not listing.linked.holds((folder / "serve.py").lstat())
    info = linked_file(folder)
    with pytest.raises(LocalRunError, match="is a link or another kind"):
        listing.linked.holds(info)


def a_chain_of_superprojects(depth: int) -> Callable[..., bytes]:
    """git's answers for a folder /levels/0 inside `depth` superprojects, /levels/1 and on."""

    def run_git(
        git: str, folder: Path, arguments: Sequence[str], *rest: Any, **options: Any
    ) -> bytes:
        if "--show-superproject-working-tree" in arguments:
            level = int(folder.name)
            return f"/levels/{level + 1}\n".encode() if level < depth else b""
        return f"{folder}/.git\n".encode()

    return run_git


@pytest.mark.parametrize("extra", [0, 1])
def test_superprojects_are_followed_up_to_the_limit_and_no_further(
    monkeypatch: pytest.MonkeyPatch, extra: int
) -> None:
    depth = workspace._MOST_SUPERPROJECTS + extra
    monkeypatch.setattr(workspace, "_run_git", a_chain_of_superprojects(depth))
    if extra:
        with pytest.raises(LocalRunError, match=f"more than {depth - 1} levels deep"):
            workspace._superproject_git_folders("git", Path("/levels/0"))
        return
    found = workspace._superproject_git_folders("git", Path("/levels/0"))
    assert len(found) == 2 * depth  # each superproject's git folder and its common one
    assert found[-1] == Path(f"/levels/{depth}/.git")


@pytest.mark.parametrize("failure", ["hangs", "fails"])
def test_a_failed_superproject_lookup_under_all_files_gives_advice_that_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """--all-files still asks git whether the folder is in a submodule; when that fails, the
    advice cannot be to pass --all-files, which was passed."""
    folder = tmp_path / "source"
    app_files(folder)
    git(folder, "init", "-q")
    real_run = subprocess.run

    def run(command: list[str], **options: Any) -> Any:
        if "--show-superproject-working-tree" in command:
            if failure == "hangs":
                raise subprocess.TimeoutExpired(command, 60)
            return subprocess.CompletedProcess(command, 1, b"", b"fatal: f08-marker\n")
        return real_run(command, **options)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(LocalRunError) as caught:
        workspace._known_linked(folder)
    message = str(caught.value)
    assert "--all-files" in message  # named, as what still asks git
    assert "pass --all-files" not in message
    assert "readable to git" in message
    if failure == "fails":
        assert "f08-marker" in message


def test_a_folder_outside_git_is_copied_with_all_files(tmp_path: Path) -> None:
    folder = tmp_path / "source"
    app_files(folder)
    os.link(folder / "serve.py", folder / "serve-again.py")
    linked = workspace._known_linked(folder)
    workspace._copy_folder(folder, tmp_path / "copy", tmp_path / "out", frozenset(), linked)
    assert (tmp_path / "copy" / "serve-again.py").exists()


def test_a_repository_git_cannot_read_still_refuses_a_link_to_its_config(tmp_path: Path) -> None:
    """--all-files is the way to test a repository git cannot read, such as one another user
    owns; its git folder is then found as git would find it, so the check still holds."""
    folder = tmp_path / "source"
    app_files(folder)
    git(folder, "init", "-q")
    with (folder / ".git" / "config").open("a") as config:
        config.write(f"[core]\n\trepositoryformatversion = 99\n[remote]\n\turl = {TOKEN_URL}\n")
    os.link(folder / ".git" / "config", folder / "settings.ini")
    linked = workspace._known_linked(folder)
    with pytest.raises(LocalRunError, match="git configuration"):
        workspace._copy_folder(folder, tmp_path / "copy", tmp_path / "out", frozenset(), linked)


def test_a_moved_git_folder_git_cannot_read_is_found_through_its_git_file(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "source"
    app_files(folder)
    moved = moved_git_folder(folder, "meta")
    with (moved / "config").open("a") as config:
        config.write("[core]\n\trepositoryformatversion = 99\n")
    os.link(moved / "config", folder / "settings.ini")
    linked = workspace._known_linked(folder)
    assert linked.holds((folder / "settings.ini").lstat())


@pytest.mark.parametrize("call", ["fstat", "read"])
def test_a_git_file_that_fails_as_it_is_read_cannot_be_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    """An error once the file is open, from the disk say, is a reason not to follow it,
    reported as one, and the file is closed all the same."""
    folder = tmp_path / "source"
    app_files(folder)
    path = folder / ".git"
    path.write_text("gitdir: g\n")
    opened: list[int] = []
    real_open, real_call = os.open, getattr(os, call)

    def recording(name: Any, flags: int, *rest: Any, **options: Any) -> int:
        fd = real_open(name, flags, *rest, **options)
        if str(name) == str(path):
            opened.append(fd)
        return fd

    def failing(fd: int, *rest: Any) -> Any:
        if fd in opened:
            raise OSError(errno.EIO, "Input/output error")
        return real_call(fd, *rest)

    monkeypatch.setattr(os, "open", recording)
    monkeypatch.setattr(os, call, failing)
    with pytest.raises(workspace._Undiscoverable, match=r"cannot read .*\(Input/output error\)"):
        workspace._read_small(path)
    monkeypatch.undo()
    assert len(opened) == 1
    with pytest.raises(OSError, match="Bad file descriptor"):
        os.fstat(opened[0])


def test_a_git_folder_not_shaped_like_one_is_named_once(tmp_path: Path) -> None:
    folder = tmp_path / "source"
    app_files(folder)
    (folder / ".git").mkdir()  # no HEAD, no objects
    info = linked_file(folder)
    with pytest.raises(LocalRunError) as caught:
        workspace._known_linked(folder).holds(info)
    message = str(caught.value)
    assert '" is not shaped like a git folder' in message
    assert " names " not in message


def test_only_the_start_of_a_git_file_is_read(tmp_path: Path) -> None:
    """A .git file is read only as far as `_SMALL_FILE`, so a huge one, sparse or not, costs
    nothing. Its line names one folder in its first bytes and another in the whole line, so
    which one is found says how much was read."""
    folder = tmp_path / "source"
    app_files(folder)
    first = shaped_folder(folder / "first")
    shaped_folder(first / "whole")
    # "first/./././...": however much of the dots is read, it names first; only the whole
    # line, ending in "whole", names the folder inside it.
    dots = "./" * workspace._SMALL_FILE
    (folder / ".git").write_text(f"gitdir: first/{dots}whole\n")
    found = workspace._discovered_git_folders(folder)
    assert found[0] == first, found[0]


def test_a_file_with_one_name_is_copied_however_odd_the_git_entry(tmp_path: Path) -> None:
    """The check runs only for a file with another name, so nothing else is held back."""
    folder = tmp_path / "source"
    app_files(folder)
    (folder / ".git").write_text("gitdir: /\n")
    workspace._copy_folder(
        folder, tmp_path / "copy", tmp_path / "out", frozenset(), workspace._known_linked(folder)
    )
    assert (tmp_path / "copy" / "serve.py").exists()


def test_a_linked_worktrees_common_folder_is_found_without_git(tmp_path: Path) -> None:
    """The commondir a worktree's git folder names is walked too, when git cannot help."""
    main = tmp_path / "main"
    app_files(main)
    git(main, "init", "-q")
    commit_all(main)
    git(main, "worktree", "add", "-q", str(tmp_path / "other"))
    found = workspace._discovered_git_folders(tmp_path / "other")
    assert (main / ".git").resolve() in {path.resolve() for path in found}


def test_an_implicit_bare_repository_is_a_git_folder(tmp_path: Path) -> None:
    bare = tmp_path / "bare"
    git(tmp_path, "init", "-q", "--bare", "bare")
    folder = bare / "app"
    app_files(folder)
    assert bare.resolve() in {path.resolve() for path in workspace._discovered_git_folders(folder)}


def test_a_nested_submodule_refuses_links_to_every_superprojects_config(tmp_path: Path) -> None:
    """outer contains lib, which contains inner: testing inner, a hard link to outer's
    configuration is refused, as one to lib's is."""
    for name in ("inner", "lib", "outer"):
        app_files(tmp_path / name)
        git(tmp_path / name, "init", "-q")
        commit_all(tmp_path / name)
    allow = ("-c", "protocol.file.allow=always")
    git(tmp_path / "lib", *allow, "submodule", "add", "-q", str(tmp_path / "inner"), "inner")
    commit_all(tmp_path / "lib")
    git(tmp_path / "outer", *allow, "submodule", "add", "-q", str(tmp_path / "lib"), "lib")
    git(tmp_path / "outer", *allow, "submodule", "update", "--init", "--recursive", "-q")
    folder = tmp_path / "outer" / "lib" / "inner"
    os.link(tmp_path / "outer" / ".git" / "config", folder / "notes.cfg")
    info = (folder / "notes.cfg").lstat()
    assert workspace.list_files(folder).linked.holds(info)
    assert workspace._known_linked(folder).holds(info)


@pytest.mark.parametrize("listed", [True, False])
async def test_copy_folder_copies_everything_when_there_are_no_results_to_leave_out(
    tmp_path: Path, listed: bool
) -> None:
    folder = two_pages(tmp_path)
    git(folder, "init")
    git(folder, "add", "-A")
    (folder / "results").mkdir()
    (folder / "results" / "summary.json").write_text("{}\n")
    git(folder, "add", "-f", "results/summary.json")
    listing = workspace.list_files(folder) if listed else None
    target = tmp_path / "made" / "workspace"
    await workspace.copy_folder(folder, target, listing, out=None)
    assert (target / "results" / "summary.json").read_text() == "{}\n"
    assert (target / "serve.py").is_file()
    assert not (target / ".git").exists()


@pytest.mark.parametrize("listed", [True, False])
async def test_copy_folder_leaves_out_results_inside_the_folder(
    tmp_path: Path, listed: bool
) -> None:
    folder = two_pages(tmp_path)
    git(folder, "init")
    git(folder, "add", "-A")
    (folder / "results").mkdir()
    (folder / "results" / "summary.json").write_text("{}\n")
    git(folder, "add", "-f", "results/summary.json")
    listing = workspace.list_files(folder) if listed else None
    target = tmp_path / "made" / "workspace"
    await workspace.copy_folder(folder, target, listing, out=folder / "results")
    assert not (target / "results").exists()
    assert (target / "serve.py").is_file()
