"""The release workflow, read as text a step at a time, as tests/test_workflows.py reads CI.

Its build and push first run for real with release 0.3.0. These tests pin what it builds,
where it pushes, what it attaches, and the order of its checks. tests/test_release_files.py
and tests/test_footfall_command.py prove that the files it writes install.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = (ROOT / ".github" / "workflows" / "release.yml").read_text()
COMMAND = (ROOT / "deploy" / "footfall").read_text()
REGISTRY = "ghcr.io/negroni-venture-studios"
IMAGES = {
    "footfall": ("footfall", "footfall"),
    "footfall-browsers": ("browsers", "browsers"),
    "footfall-python3.13": ("python", "python"),
    "footfall-node26": ("node", "node"),
}
DIGEST_VARIABLES = {
    "footfall": "FOOTFALL_DIGEST",
    "footfall-browsers": "BROWSERS_DIGEST",
    "footfall-python3.13": "PYTHON_DIGEST",
    "footfall-node26": "NODE_DIGEST",
}


def steps() -> list[str]:
    """Each step of the one job, from its `- ` to the next."""
    job = "\n" + WORKFLOW.split("\n    steps:\n", 1)[1].rstrip("\n")
    return ["      - " + step + "\n" for step in job.split("\n      - ")[1:]]


def step(name: str) -> str:
    found = [s for s in steps() if s.startswith(f"      - name: {name}\n")]
    assert len(found) == 1, name
    return found[0]


def block(text: str, key: str, indent: int) -> list[str]:
    """The lines under `key:` at INDENT spaces, one level deeper."""
    lines = text.split(f"\n{' ' * indent}{key}:\n", 1)[1].splitlines()
    inner = " " * (indent + 2)
    taken = []
    for line in lines:
        if not line.startswith(inner):
            break
        taken.append(line.strip())
    return taken


def test_it_runs_when_a_release_is_published_and_by_hand_with_a_tag() -> None:
    assert WORKFLOW.startswith("name: Release\n")
    assert (
        "\non:\n"
        "  release:\n"
        "    types: [published]\n"
        "  workflow_dispatch:\n"
        "    inputs:\n"
        "      tag:\n"
        '        description: "The release\'s tag, such as v0.3.0"\n'
        "        required: true\n"
    ) in WORKFLOW
    assert "\n  push:" not in WORKFLOW
    assert "pull_request" not in WORKFLOW
    group = "release-${{ github.event.release.tag_name || inputs.tag }}"
    assert f"concurrency:\n  group: {group}\n" in WORKFLOW
    assert "  cancel-in-progress: false\n" in WORKFLOW


def test_only_its_job_may_write_and_only_contents_and_packages() -> None:
    top = WORKFLOW.split("\njobs:\n", 1)[0]
    assert block(top, "permissions", 0) == ["contents: read"]
    jobs = re.findall(r"^  ([a-z-]+):$", WORKFLOW.split("\njobs:\n", 1)[1], re.MULTILINE)
    assert jobs == ["publish"]
    job = WORKFLOW.split("\njobs:\n", 1)[1]
    assert [line.split("  #")[0].strip() for line in block(job, "permissions", 4)] == [
        "contents: write",
        "packages: write",
    ]
    assert WORKFLOW.count("permissions:") == 2
    assert "id-token" not in WORKFLOW
    assert "pull_request" not in WORKFLOW


def test_the_job_has_its_name_runner_and_limit() -> None:
    job = WORKFLOW.split("\njobs:\n", 1)[1]
    assert "\n    name: publish the release\n" in job
    assert "\n    runs-on: ubuntu-24.04\n" in job
    assert "\n    timeout-minutes: 60\n" in job
    assert "\n      TAG: ${{ github.event.release.tag_name || inputs.tag }}\n" in job


def test_the_tag_pattern_is_the_one_footfall_update_uses() -> None:
    found = re.findall(r"^RELEASE_PATTERN='(.+)'$", COMMAND, re.MULTILINE)
    assert len(found) == 1
    assert WORKFLOW.count(found[0]) == 1
    check = step("A release's tag")
    assert f"grep -Eqx '{found[0]}'" in check
    assert 'echo "VERSION=${TAG#v}" >> "$GITHUB_ENV"' in check
    # The first step, so that nothing runs for a tag that is not a release's.
    assert steps()[0] == check


def test_the_tag_must_be_the_packages_version_and_have_its_changelog() -> None:
    check = step("The tag is the version Footfall says it is")
    for name in ("pyproject.toml", "footfall/__init__.py", "CHANGELOG.md"):
        assert name in check, name
    assert "$VERSION" in check
    names = [s.split("\n", 1)[0] for s in steps()]
    assert names.index("      - name: The tag is the version Footfall says it is") < min(
        i for i, s in enumerate(steps()) if "docker/build-push-action@" in s
    )


def test_it_builds_and_pushes_each_image_under_the_version() -> None:
    builds = [s for s in steps() if "uses: docker/build-push-action@" in s]
    assert len(builds) == 4
    for (name, (folder, ident)), build in zip(IMAGES.items(), builds, strict=True):
        assert f"        id: {ident}\n" in build, name
        assert "          context: .\n" in build, name
        assert f"          file: images/{folder}/Dockerfile\n" in build, name
        assert "          platforms: linux/amd64\n" in build, name
        assert "          push: true\n" in build, name
        assert f"          tags: {REGISTRY}/{name}:${{{{ env.VERSION }}}}\n" in build, name
        assert (
            "          labels: org.opencontainers.image.source="
            "https://github.com/Negroni-Venture-Studios/footfall\n"
        ) in build, name
        assert "          provenance: true\n" in build, name
        assert "          sbom: true\n" in build, name
    assert "latest" not in WORKFLOW


def test_the_image_list_is_the_one_footfall_update_pulls() -> None:
    images = re.findall(r'^IMAGES="(.+)"$', COMMAND, re.MULTILINE)
    assert images == [" ".join(IMAGES)]


def test_it_logs_in_to_the_registry_before_it_builds() -> None:
    every = steps()
    login = [i for i, s in enumerate(every) if "uses: docker/login-action@" in s]
    buildx = [i for i, s in enumerate(every) if "uses: docker/setup-buildx-action@" in s]
    builds = [i for i, s in enumerate(every) if "uses: docker/build-push-action@" in s]
    assert len(login) == 1
    assert len(buildx) == 1
    assert buildx[0] < builds[0]
    assert login[0] < builds[0]
    assert "          registry: ghcr.io\n" in every[login[0]]
    assert "          username: ${{ github.actor }}\n" in every[login[0]]
    assert "          password: ${{ secrets.GITHUB_TOKEN }}\n" in every[login[0]]


def test_it_writes_the_files_from_its_own_builds_digests() -> None:
    files = step("The release's files")
    for name, (_, ident) in IMAGES.items():
        variable = DIGEST_VARIABLES[name]
        assert f"          {variable}: ${{{{ steps.{ident}.outputs.digest }}}}\n" in files, name
        assert f'"{name}=${variable}"' in files, name
    assert "sh scripts/release_files.sh release " in files
    names = [s.split("\n", 1)[0] for s in steps()]
    builds = [i for i, s in enumerate(steps()) if "docker/build-push-action@" in s]
    assert names.index("      - name: The release's files") > max(builds)


def test_anyone_can_pull_each_image_before_the_files_are_uploaded() -> None:
    check = step("Anyone can pull each image")
    logout = WORKFLOW.index("docker logout ghcr.io")
    inspect = WORKFLOW.index("docker buildx imagetools inspect")
    upload = WORKFLOW.index("gh release upload")
    assert logout < inspect < upload
    assert "docker logout ghcr.io" in check
    assert "docker buildx imagetools inspect" in check
    assert "release/$name.digest" in check
    assert "::error::" in check
    for name in IMAGES:
        assert name in check, name
    names = [s.split("\n", 1)[0] for s in steps()]
    assert names.index("      - name: Anyone can pull each image") > names.index(
        "      - name: The release's files"
    )


def runs(text: str) -> list[str]:
    """Each `run:` of TEXT: its own line and every line indented under it."""
    found = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        match = re.match(r"^( *)(?:- )?run: ?(.*)$", line)
        if not match:
            continue
        indent = len(match[1])
        body = [match[2]]
        for after in lines[i + 1 :]:
            if after.strip() and len(after) - len(after.lstrip()) <= indent + 2:
                break
            body.append(after)
        found.append("\n".join(body))
    return found


def test_no_expression_reaches_a_shell() -> None:
    every = runs(WORKFLOW)
    assert len(every) >= 4
    for run in every:
        assert "${{" not in run, run


def test_checkout_takes_the_tag_and_keeps_no_credentials() -> None:
    checkout = [s for s in steps() if "uses: actions/checkout@" in s]
    assert len(checkout) == 1
    assert "          ref: refs/tags/${{ env.TAG }}\n" in checkout[0]
    assert "          persist-credentials: false\n" in checkout[0]


def test_the_upload_replaces_what_an_earlier_run_attached() -> None:
    upload = step("Attach them to the release")
    assert "          GH_TOKEN: ${{ github.token }}\n" in upload
    assert 'gh release upload "$TAG" --repo "$GITHUB_REPOSITORY" --clobber release/*' in upload
    assert steps()[-1] == upload


def test_the_comment_says_how_to_run_it_again() -> None:
    comment = WORKFLOW.split("\non:\n", 1)[0]
    assert "footfall update" in comment
    assert "by hand" in comment
    assert "tag" in comment
