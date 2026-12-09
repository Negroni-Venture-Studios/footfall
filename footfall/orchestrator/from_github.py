"""Turning what a person gave into one commit of a repository on GitHub, and reading from it.

A person names a branch, a tag, a commit, or nothing. `resolve` turns that into a commit's
full SHA, and refuses a commit that only a fork reaches: the parent repository's API serves a
fork's commits too, and Footfall runs only what the repository's own branches and tags hold.
`read_source` then reads `footfall.toml` and the brief at that commit through the contents API.

A refusal is a `SourceRefused` whose message is for the person. A failure of GitHub itself is
a `GitHubError`, which these functions let through for the caller to answer.
"""

import re
from dataclasses import dataclass

from footfall.github import AnswerTooLarge, GitHub
from footfall.manifest import (
    MANIFEST_FILE,
    MAX_BRIEF_BYTES,
    MAX_MANIFEST_BYTES,
    Brief,
    Manifest,
    brief_path,
    parse_brief,
    parse_manifest,
)

__all__ = [
    "CANNOT_READ",
    "GONE",
    "MOST_COMPARES",
    "MOST_LISTED_PAGES",
    "NOT_INSTALLED",
    "NOT_SENT",
    "Resolved",
    "SourceRefused",
    "read_source",
    "resolve",
    "source_for",
]

# The most compares that a commit given by its SHA costs, so that a repository with a great
# many branches and tags cannot turn one request into hundreds of calls to GitHub.
MOST_COMPARES = 25

# The most pages of branches, and of tags, that the fork check reads: 1,000 of each. A commit
# that only a branch or a tag past those holds is refused, which fails safe.
MOST_LISTED_PAGES = 10

NOT_INSTALLED = "Footfall's GitHub App is not installed on {repository}."
NOT_SENT = "GitHub did not send the files at {sha7}."
SHORT_OF_DISK = (
    "The server has too little disk space free for this run's files. "
    "Try again when other runs have finished."
)
GONE = "Footfall's GitHub App is no longer installed on {repository}."
CANNOT_READ = "You cannot read {repository} on GitHub."
_PULL_REF = (
    "Footfall does not run pull request refs. Give a branch, a tag, or a commit of {repository}."
)
_NOT_A_REF = "That is not the name of a branch, a tag, or a commit."
_NO_SUCH_REF = "{repository} has no branch, tag, or commit called {ref}."
_UNREACHED = (
    "No branch or tag of {repository} reaches {sha7}. "
    "Footfall runs only commits on the repository's own branches and tags."
)
_NO_MANIFEST = "{repository} has no footfall.toml at {sha7}."
_NO_BRIEF = "{repository} has no brief called {name} at {sha7}."
_TOO_LARGE = "{path} at {sha7} is larger than {kib} KiB."
_NOT_TEXT = "{path} at {sha7} is not UTF-8 text."

_MOST_NAME = 255
_BAD_NAME_CHARACTER = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")
_HEX_NAME = re.compile(r"[0-9a-fA-F]{7,40}")


class SourceRefused(Exception):
    """A ref or a file that Footfall will not run, with the words to tell the person."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Resolved:
    """The commit a run tests. `ref` is the branch or tag's name, or `""` for a bare SHA."""

    ref: str
    commit: str


def _a_name_git_can_hold(name: str) -> bool:
    """Whether `name` passes the rules of `git check-ref-format` that GitHub applies, and
    can be written in UTF-8: `json.loads` gives a lone surrogate, which cannot."""
    return (
        0 < len(name) <= _MOST_NAME
        and _encodes(name)
        and name != "@"
        and not name.startswith(("/", "-"))
        and not name.endswith(("/", "."))
        and not any(part.startswith(".") or part.endswith(".lock") for part in name.split("/"))
        and not any(bad in name for bad in ("..", "//", "@{"))
        and _BAD_NAME_CHARACTER.search(name) is None
    )


def _encodes(name: str) -> bool:
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def resolve(
    github: GitHub,
    token: str,
    repository: str,
    ref: str,
    *,
    default_branch: str | None = None,
) -> Resolved:
    """The one commit that `ref` names in `repository`, or a `SourceRefused` saying why not.

    An empty `ref` is the default branch, and only a branch. A bare name is a branch before it
    is a tag, and a branch or tag before it is a commit, so that a branch called `deadbeef1`
    is that branch. A caller that has asked for the default branch's name already gives it as
    `default_branch`, and it is not asked for again.
    """
    given = ref.strip()
    if given.startswith("refs/pull/"):
        raise SourceRefused(_PULL_REF.format(repository=repository))
    kinds: tuple[str, ...] = ("heads", "tags")
    name = given
    if not given:
        default = default_branch or github.default_branch(token, repository)
        if default is None:
            raise SourceRefused(NOT_INSTALLED.format(repository=repository))
        given = name = default
        kinds = ("heads",)
    else:
        for kind in kinds:
            prefix = f"refs/{kind}/"
            if given.startswith(prefix):
                kinds, name = (kind,), given.removeprefix(prefix)
                break
        else:
            if given.startswith("refs/"):
                raise SourceRefused(_NOT_A_REF)
    if not _a_name_git_can_hold(name):
        raise SourceRefused(_NOT_A_REF)

    for kind in kinds:
        commit = github.commit(token, repository, f"refs/{kind}/{name}")
        if commit is not None:
            return Resolved(name, commit)
    if len(kinds) == 1 or not _HEX_NAME.fullmatch(name):
        raise SourceRefused(_NO_SUCH_REF.format(repository=repository, ref=given))

    sha = github.commit(token, repository, name.lower())
    if sha is None:
        raise SourceRefused(_NO_SUCH_REF.format(repository=repository, ref=given))
    if not _reached_by_a_branch_or_tag(github, token, repository, sha, default_branch):
        raise SourceRefused(_UNREACHED.format(repository=repository, sha7=sha[:7]))
    return Resolved("", sha)


def _reached_by_a_branch_or_tag(
    github: GitHub, token: str, repository: str, sha: str, default_branch: str | None
) -> bool:
    """Whether a branch or a tag of `repository` has `sha` at its head or in its history.

    A head is compared by its SHA and not by its name, since a tag and a branch may share a
    name. The default branch is compared first, as the likeliest to hold the commit; it is
    the caller's `default_branch` when that has it, and asked for otherwise. Only the first
    `MOST_LISTED_PAGES` pages of branches and of tags are read.
    """
    branches = github.branches(token, repository, most_pages=MOST_LISTED_PAGES)
    tags = github.tags(token, repository, most_pages=MOST_LISTED_PAGES)
    heads = [head for _, head in branches] + [head for _, head in tags]
    if sha in heads:
        return True

    first: list[str] = []
    default = default_branch or github.default_branch(token, repository)
    if default is not None:
        listed = dict(branches).get(default)
        head = listed or github.commit(token, repository, f"refs/heads/{default}")
        if head is not None:
            first.append(head)
    candidates = list(dict.fromkeys(first + heads))  # in order, and no head twice
    return any(github.reaches(token, repository, base, sha) for base in candidates[:MOST_COMPARES])


def _read(
    github: GitHub, token: str, repository: str, commit: str, path: str, limit: int
) -> str | None:
    """The text of `path` at `commit`, `None` if it is not a file there."""
    too_large = SourceRefused(_TOO_LARGE.format(path=path, sha7=commit[:7], kib=limit // 1024))
    try:
        data = github.file(token, repository, path, commit)
    except AnswerTooLarge:
        raise too_large from None  # GitHub leaves out a file over 1 MiB, over any limit here
    if data is None:
        return None
    if len(data) > limit:
        raise too_large
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SourceRefused(_NOT_TEXT.format(path=path, sha7=commit[:7])) from None


def read_source(
    github: GitHub, token: str, repository: str, commit: str, brief: str
) -> tuple[Manifest, Brief]:
    """The manifest and the brief called `brief`, as they are at `commit`.

    A `ManifestError` from a manifest or brief that does not parse goes through as it is.
    """
    sha7 = commit[:7]
    text = _read(github, token, repository, commit, MANIFEST_FILE, MAX_MANIFEST_BYTES)
    if text is None:
        raise SourceRefused(_NO_MANIFEST.format(repository=repository, sha7=sha7))
    manifest = parse_manifest(text)
    path = str(brief_path(manifest, brief))
    text = _read(github, token, repository, commit, path, MAX_BRIEF_BYTES)
    if text is None:
        raise SourceRefused(_NO_BRIEF.format(repository=repository, name=brief, sha7=sha7))
    return manifest, parse_brief(text, manifest, brief)


def source_for(
    github: GitHub, token: str, repository: str, ref: str, brief: str, login: str
) -> tuple[Resolved, Manifest, Brief]:
    """What a run of `repository` at `ref` needs from GitHub on behalf of `login`: the commit,
    the manifest, and the brief called `brief`.

    The App must be installed on the repository, and `login` must be able to read it. That is
    asked before any ref is, so that nobody learns what refs a repository they cannot read
    has. Refusals are `SourceRefused`; a `GitHubError` or a `ManifestError` goes through.
    """
    default = github.default_branch(token, repository)
    if default is None:
        raise SourceRefused(NOT_INSTALLED.format(repository=repository))
    if github.permission(token, repository, login) == "none":
        raise SourceRefused(CANNOT_READ.format(repository=repository))
    resolved = resolve(github, token, repository, ref, default_branch=default)
    manifest, found = read_source(github, token, repository, resolved.commit, brief)
    return resolved, manifest, found
