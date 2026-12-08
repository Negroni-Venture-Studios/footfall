"""Turning a ref into one commit, and reading the manifest and brief at it, through GitHub."""

import pytest

from footfall.manifest import MAX_BRIEF_BYTES, MAX_MANIFEST_BYTES, ManifestError
from footfall.orchestrator.from_github import (
    MOST_COMPARES,
    Resolved,
    SourceRefused,
    read_source,
    resolve,
)
from tests.github_fake import FakeGitHub, client_for, github_fake

REPO = "Negroni-Venture-Studios/shop"
TOKEN = "ghs_fake_token"
SHA_A = "3f9a1c07b2d84e5ab6c0197de2f43a8b5c6d7e90"
SHA_B = "b81e5d02c94f7a36e0d1582fa7c3946d0e1b2a78"
SHA_C = "0c5d7e19a3b64f28d9e0a1b7c8f3426e5d1a9b03"
HEAD_TRUNK = "11aa22bb33cc44dd55ee66ff7788990011223344"
HEAD_OTHER = "99ff88ee77dd66cc55bb44aa3322110099887766"

MANIFEST = b"""name = "Shop"

[app]
runtime = "python3.13"
start = "python3 serve.py 8080"
port = 8080
"""
BRIEF = b"Wander about the shop and buy something.\n"


def _fake_with_token(fake: FakeGitHub) -> None:
    fake.accept_installation_token(TOKEN)


def _resolve(fake: FakeGitHub, ref: str) -> Resolved:
    return resolve(client_for(fake), TOKEN, REPO, ref)


def _refused(fake: FakeGitHub, ref: str) -> str:
    with pytest.raises(SourceRefused) as caught:
        _resolve(fake, ref)
    assert str(caught.value) == caught.value.message
    return caught.value.message


def _compares(fake: FakeGitHub) -> list[str]:
    return [r.path for r in fake.requests if "/compare/" in r.path]


def test_no_ref_runs_the_default_branch() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "trunk"
        fake.refs[(REPO, "refs/heads/trunk")] = SHA_A
        fake.refs[(REPO, "refs/heads/main")] = SHA_B
        assert _resolve(fake, "") == Resolved("trunk", SHA_A)
        assert _resolve(fake, "  ") == Resolved("trunk", SHA_A)


def test_a_given_default_branch_is_not_asked_for_again() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "trunk"
        fake.refs[(REPO, "refs/heads/release-9")] = SHA_A
        found = resolve(client_for(fake), TOKEN, REPO, "", default_branch="release-9")
        assert found == Resolved("release-9", SHA_A)
        assert not [r for r in fake.requests if r.path == f"/repos/{REPO}"]


def test_no_ref_where_the_app_is_not_installed_is_refused() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        assert _refused(fake, "") == (
            "Footfall's GitHub App is not installed on Negroni-Venture-Studios/shop."
        )


def test_a_branch_with_a_slash_and_a_tag_resolve_by_name_and_by_full_ref() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.refs[(REPO, "refs/heads/feature/x")] = SHA_A
        fake.refs[(REPO, "refs/tags/v1.0")] = SHA_B
        assert _resolve(fake, "feature/x") == Resolved("feature/x", SHA_A)
        assert _resolve(fake, "refs/heads/feature/x") == Resolved("feature/x", SHA_A)
        assert _resolve(fake, "v1.0") == Resolved("v1.0", SHA_B)
        assert _resolve(fake, " refs/tags/v1.0 ") == Resolved("v1.0", SHA_B)


def test_a_full_ref_of_one_kind_does_not_fall_back_to_the_other() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.refs[(REPO, "refs/tags/v1.0")] = SHA_B
        assert _refused(fake, "refs/heads/v1.0") == (
            f"{REPO} has no branch, tag, or commit called refs/heads/v1.0."
        )


def test_a_branch_wins_over_a_tag_of_the_same_name() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.refs[(REPO, "refs/heads/release")] = SHA_A
        fake.refs[(REPO, "refs/tags/release")] = SHA_B
        assert _resolve(fake, "release") == Resolved("release", SHA_A)


def test_a_branch_named_like_a_sha_is_the_branch() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.refs[(REPO, "refs/heads/deadbeef1")] = SHA_B
        fake.refs[(REPO, "deadbeef1")] = SHA_A  # as a commit it would be this one
        assert _resolve(fake, "deadbeef1") == Resolved("deadbeef1", SHA_B)


def test_pull_request_refs_and_other_refs_are_refused() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.refs[(REPO, "refs/pull/1/head")] = SHA_A
        assert _refused(fake, "refs/pull/1/head") == (
            f"Footfall does not run pull request refs. Give a branch, a tag, or a commit of {REPO}."
        )
        not_a_ref = "That is not the name of a branch, a tag, or a commit."
        assert _refused(fake, "refs/remotes/x") == not_a_ref
        assert _refused(fake, "a..b") == not_a_ref
        assert fake.requests == []


@pytest.mark.parametrize(
    "name",
    [
        "a b",
        "a\tb",
        "a\x7fb",
        "a~b",
        "a^b",
        "a:b",
        "a?b",
        "a*b",
        "a[b",
        "a\\b",
        "/a",
        "-a",
        "x" * 256,
        "a/",
        "a.",
        "a.lock",
        "a/b.lock",
        "a.lock/b",
        "a@{b",
        "a//b",
        ".a",
        "a/.b",
        "@",
        "a\ud800b",  # a lone surrogate, which json.loads can produce and UTF-8 cannot hold
    ],
)
def test_names_git_cannot_hold_are_refused_without_asking_github(name: str) -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        assert _refused(fake, name) == "That is not the name of a branch, a tag, or a commit."
        assert fake.requests == []


def test_a_sha_at_a_branch_head_needs_no_compare() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "trunk"
        fake.branch_list[REPO] = [("trunk", HEAD_TRUNK), ("other", HEAD_OTHER)]
        fake.tag_list[REPO] = [("v2", SHA_C)]
        for head in (HEAD_OTHER, SHA_C):
            fake.refs[(REPO, head)] = head
            assert _resolve(fake, head) == Resolved("", head)
        assert _compares(fake) == []


def test_a_sha_the_default_branch_reaches_is_accepted_and_its_short_form_resolves() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "trunk"
        fake.branch_list[REPO] = [("other", HEAD_OTHER), ("trunk", HEAD_TRUNK)]
        fake.refs[(REPO, "abcdef1")] = SHA_A
        fake.reachable.add((REPO, HEAD_TRUNK, SHA_A))
        assert _resolve(fake, "abcdef1") == Resolved("", SHA_A)
        assert _resolve(fake, "ABCDEF1") == Resolved("", SHA_A)  # asked for in lower case
        assert _compares(fake)[0] == f"/repos/{REPO}/compare/{HEAD_TRUNK}...{SHA_A}"


def test_a_sha_a_tag_reaches_is_accepted() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "trunk"
        fake.branch_list[REPO] = [("trunk", HEAD_TRUNK)]
        fake.tag_list[REPO] = [("v2", SHA_C)]
        fake.refs[(REPO, SHA_A)] = SHA_A
        fake.reachable.add((REPO, SHA_C, SHA_A))
        assert _resolve(fake, SHA_A) == Resolved("", SHA_A)
        assert [p.rsplit("/", 1)[1].split("...")[0] for p in _compares(fake)] == [
            HEAD_TRUNK,
            SHA_C,
        ]


def test_the_default_branch_head_is_asked_for_when_the_list_leaves_it_out() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "trunk"
        fake.refs[(REPO, "refs/heads/trunk")] = HEAD_TRUNK
        fake.branch_list[REPO] = [("other", HEAD_OTHER)]
        fake.refs[(REPO, SHA_A)] = SHA_A
        fake.reachable.add((REPO, HEAD_TRUNK, SHA_A))
        assert _resolve(fake, SHA_A) == Resolved("", SHA_A)


def test_a_sha_does_not_ask_again_for_the_default_branch_that_resolve_has() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "trunk"
        fake.branch_list[REPO] = [("trunk", HEAD_TRUNK)]
        fake.refs[(REPO, SHA_A)] = SHA_A
        fake.reachable.add((REPO, HEAD_TRUNK, SHA_A))
        # source_for has asked already, and gives the answer to resolve.
        found = resolve(client_for(fake), TOKEN, REPO, SHA_A, default_branch="trunk")
        assert found == Resolved("", SHA_A)
        assert not [r for r in fake.requests if r.path == f"/repos/{REPO}"]


def test_branches_and_tags_are_listed_to_ten_pages_each_for_the_fork_check() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "b0"
        fake.branch_list[REPO] = [(f"b{n}", f"{n + 1:040x}") for n in range(1230)]
        fake.tag_list[REPO] = [(f"v{n}", f"{n + 5000:040x}") for n in range(1230)]
        fake.refs[(REPO, SHA_A)] = SHA_A
        assert _refused(fake, SHA_A).startswith("No branch or tag of")
        listed = [
            (r.path, r.query) for r in fake.requests if r.path.endswith(("/branches", "/tags"))
        ]
    assert len(listed) == 20
    assert [q for p, q in listed if p.endswith("/branches")][-1] == "per_page=100&page=10"
    assert [q for p, q in listed if p.endswith("/tags")][-1] == "per_page=100&page=10"


def test_a_sha_at_the_head_of_a_branch_past_the_thousandth_is_refused() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "b0"
        heads = [f"{n + 1:040x}" for n in range(1230)]
        heads[1100] = SHA_A
        fake.branch_list[REPO] = [(f"b{n}", head) for n, head in enumerate(heads)]
        fake.refs[(REPO, SHA_A)] = SHA_A
        assert _refused(fake, SHA_A).startswith("No branch or tag of")
        heads[900] = SHA_B  # a head within the first thousand is found
        fake.branch_list[REPO] = [(f"b{n}", head) for n, head in enumerate(heads)]
        fake.refs[(REPO, SHA_B)] = SHA_B
        assert _resolve(fake, SHA_B) == Resolved("", SHA_B)


def test_a_sha_from_a_fork_is_refused() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "trunk"
        fake.branch_list[REPO] = [("trunk", HEAD_TRUNK)]
        fake.tag_list[REPO] = [("v2", SHA_C)]
        fake.refs[(REPO, SHA_A)] = SHA_A  # the parent's API serves a fork's commit
        assert _refused(fake, SHA_A) == (
            f"No branch or tag of {REPO} reaches 3f9a1c0. Footfall runs only commits on the "
            "repository's own branches and tags."
        )


def test_compares_stop_at_the_most() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        heads = [f"{n:040x}" for n in range(1, 31)]
        fake.default_branches[REPO] = "branch-7"
        fake.branch_list[REPO] = [(f"branch-{n}", head) for n, head in enumerate(heads)]
        fake.refs[(REPO, SHA_A)] = SHA_A
        assert MOST_COMPARES == 25
        assert _refused(fake, SHA_A).startswith("No branch or tag of")
        bases = [p.rsplit("/", 1)[1].split("...")[0] for p in _compares(fake)]
    assert len(bases) == 25
    assert bases[0] == heads[7]  # the default branch first
    assert bases[1:] == [head for head in heads if head != heads[7]][:24]


def test_an_unknown_name_is_refused() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        assert (
            _refused(fake, " nonesuch ") == f"{REPO} has no branch, tag, or commit called nonesuch."
        )
        assert _refused(fake, "refs/tags/nonesuch") == (
            f"{REPO} has no branch, tag, or commit called refs/tags/nonesuch."
        )
        assert _refused(fake, "cafe123") == f"{REPO} has no branch, tag, or commit called cafe123."


def _source(fake: FakeGitHub) -> None:
    _fake_with_token(fake)
    fake.files[(REPO, SHA_A, "footfall.toml")] = MANIFEST
    fake.files[(REPO, SHA_A, "footfall/briefs/default.md")] = BRIEF


def test_read_source_reads_both_files_at_the_commit() -> None:
    with github_fake() as fake:
        _source(fake)
        manifest, brief = read_source(client_for(fake), TOKEN, REPO, SHA_A, "default")
        asked = [(r.path, r.query) for r in fake.requests]
    assert manifest.name == "Shop"
    assert brief.name == "default"
    assert brief.text == BRIEF.decode()
    assert asked == [
        (f"/repos/{REPO}/contents/footfall.toml", f"ref={SHA_A}"),
        (f"/repos/{REPO}/contents/footfall%2Fbriefs%2Fdefault.md", f"ref={SHA_A}"),
    ]


def test_read_source_takes_a_byte_order_mark() -> None:
    with github_fake() as fake:
        _source(fake)
        fake.files[(REPO, SHA_A, "footfall.toml")] = b"\xef\xbb\xbf" + MANIFEST
        manifest, _ = read_source(client_for(fake), TOKEN, REPO, SHA_A, "default")
    assert manifest.name == "Shop"


def test_read_source_lets_a_bad_manifest_through_as_a_manifest_error() -> None:
    with github_fake() as fake:
        _source(fake)
        fake.files[(REPO, SHA_A, "footfall.toml")] = b"name = 3\n"
        with pytest.raises(ManifestError):
            read_source(client_for(fake), TOKEN, REPO, SHA_A, "default")
        fake.files[(REPO, SHA_A, "footfall.toml")] = MANIFEST
        with pytest.raises(ManifestError):
            read_source(client_for(fake), TOKEN, REPO, SHA_A, "Not A Name")


def test_read_source_refusals() -> None:
    sha7 = SHA_A[:7]
    with github_fake() as fake:
        client = client_for(fake)

        def refusal(brief: str = "default") -> str:
            with pytest.raises(SourceRefused) as caught:
                read_source(client, TOKEN, REPO, SHA_A, brief)
            return caught.value.message

        _source(fake)
        assert refusal("other") == f"{REPO} has no brief called other at {sha7}."
        del fake.files[(REPO, SHA_A, "footfall/briefs/default.md")]
        assert refusal() == f"{REPO} has no brief called default at {sha7}."
        fake.files[(REPO, SHA_A, "footfall/briefs/default.md")] = b"\xff\xfe not utf-8 \x80"
        assert refusal() == f"footfall/briefs/default.md at {sha7} is not UTF-8 text."
        fake.files[(REPO, SHA_A, "footfall/briefs/default.md")] = b"x" * (MAX_BRIEF_BYTES + 1)
        assert refusal() == f"footfall/briefs/default.md at {sha7} is larger than 256 KiB."
        fake.files[(REPO, SHA_A, "footfall/briefs/default.md")] = "large"
        assert refusal() == f"footfall/briefs/default.md at {sha7} is larger than 256 KiB."

        fake.files[(REPO, SHA_A, "footfall.toml")] = b"x" * (MAX_MANIFEST_BYTES + 1)
        assert refusal() == f"footfall.toml at {sha7} is larger than 64 KiB."
        fake.files[(REPO, SHA_A, "footfall.toml")] = "large"
        assert refusal() == f"footfall.toml at {sha7} is larger than 64 KiB."
        fake.files[(REPO, SHA_A, "footfall.toml")] = b"\xc3\x28"
        assert refusal() == f"footfall.toml at {sha7} is not UTF-8 text."
        # Only a symlink that GitHub does not follow reads as one here. The contents API
        # answers a symlink to a file in the repository with that file's content, so such a
        # manifest passes this read, and the reader of the unpacked folder refuses it later.
        fake.files[(REPO, SHA_A, "footfall.toml")] = "symlink"
        assert refusal() == f"{REPO} has no footfall.toml at {sha7}."
        del fake.files[(REPO, SHA_A, "footfall.toml")]
        assert refusal() == f"{REPO} has no footfall.toml at {sha7}."


def test_a_brief_of_exactly_the_most_bytes_is_read() -> None:
    with github_fake() as fake:
        _source(fake)
        text = "a" * (MAX_BRIEF_BYTES - 1) + "\n"
        fake.files[(REPO, SHA_A, "footfall/briefs/default.md")] = text.encode()
        with pytest.raises(ManifestError, match="characters long"):
            read_source(client_for(fake), TOKEN, REPO, SHA_A, "default")


def test_the_default_branch_is_only_ever_a_branch() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "deadbeef1"
        fake.refs[(REPO, "refs/tags/deadbeef1")] = SHA_B
        fake.refs[(REPO, "deadbeef1")] = SHA_A
        assert _refused(fake, "") == f"{REPO} has no branch, tag, or commit called deadbeef1."
        assert all("/commits/deadbeef1" not in r.path for r in fake.requests)
        assert all("/commits/refs%2Ftags" not in r.path for r in fake.requests)


def test_a_full_ref_of_the_wrong_kind_is_not_tried_as_a_commit() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.refs[(REPO, "refs/tags/deadbeef1")] = SHA_B
        fake.refs[(REPO, "deadbeef1")] = SHA_A
        assert _refused(fake, "refs/heads/deadbeef1") == (
            f"{REPO} has no branch, tag, or commit called refs/heads/deadbeef1."
        )
        assert [r.path for r in fake.requests] == [
            f"/repos/{REPO}/commits/refs%2Fheads%2Fdeadbeef1"
        ]


def test_a_tag_at_a_branch_head_costs_one_compare() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "trunk"
        fake.branch_list[REPO] = [("trunk", HEAD_TRUNK), ("other", HEAD_OTHER)]
        fake.tag_list[REPO] = [("v1", HEAD_OTHER), ("v0", HEAD_TRUNK)]
        fake.refs[(REPO, SHA_A)] = SHA_A
        assert _refused(fake, SHA_A).startswith("No branch or tag of")
        bases = [p.rsplit("/", 1)[1].split("...")[0] for p in _compares(fake)]
    assert bases == [HEAD_TRUNK, HEAD_OTHER]


def test_a_default_branch_left_out_of_the_list_is_compared_first() -> None:
    with github_fake() as fake:
        _fake_with_token(fake)
        fake.default_branches[REPO] = "trunk"
        fake.refs[(REPO, "refs/heads/trunk")] = HEAD_TRUNK
        fake.branch_list[REPO] = [("other", HEAD_OTHER)]
        fake.refs[(REPO, SHA_A)] = SHA_A
        assert _refused(fake, SHA_A).startswith("No branch or tag of")
        bases = [p.rsplit("/", 1)[1].split("...")[0] for p in _compares(fake)]
        asked = [r.path for r in fake.requests]
    assert f"/repos/{REPO}/commits/refs%2Fheads%2Ftrunk" in asked
    assert bases == [HEAD_TRUNK, HEAD_OTHER]
