"""The CI workflows, read as text a step at a time. No YAML library is needed."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
SETUP_UV = "- uses: astral-sh/setup-uv@"
# The step before each setup-uv. It reads the version from the footfall image's Dockerfile.
# It fails if it finds none. An empty version would give setup-uv the latest uv.
READ_UV = """\
      - name: Read the uv the footfall image copies in
        id: uv
        run: |
          image=images/footfall/Dockerfile
          version=$(sed -nE 's#^FROM ghcr\\.io/astral-sh/uv:([0-9.]+)@sha256:.*#\\1#p' "$image")
          test -n "$version"
          echo "version=$version" >> "$GITHUB_OUTPUT"
"""


def test_ci_sets_up_the_uv_the_footfall_image_copies_in() -> None:
    """Each job takes uv's version from the footfall image. Dependabot's update to the image
    then moves CI's uv with it. A version written into a workflow falls behind unnoticed.
    """
    image = (ROOT / "images" / "footfall" / "Dockerfile").read_text()
    found = re.findall(r"^FROM ghcr\.io/astral-sh/uv:([0-9.]+)@sha256:", image, re.MULTILINE)
    assert len(found) == 1, "the sed in READ_UV must find exactly one version"
    setups = 0
    for workflow in WORKFLOWS:
        text = workflow.read_text()
        assert not re.search(r"^\s+version: \"?\d+\.\d+\.\d+", text, re.MULTILINE), workflow.name
        for before, after in zip(text.split(SETUP_UV)[:-1], text.split(SETUP_UV)[1:], strict=True):
            setups += 1
            assert before.endswith(READ_UV + "      "), f"{workflow.name}: read uv's version first"
            step = after.split("\n      - ", 1)[0]
            assert "          version: ${{ steps.uv.outputs.version }}\n" in step, workflow.name
    assert setups == 7


def test_stdmcp_is_built_and_tested_without_footfall() -> None:
    """stdmcp's own job installs its wheel alone, so a test that imports Footfall or a
    dependency fails there."""
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    job = re.split(r"\n  [a-z-]+:\n", ci.split("\n  stdmcp:\n", 1)[1], maxsplit=1)[0]
    assert 'uv build --package stdmcp --out-dir "$RUNNER_TEMP/dist"' in job
    assert 'uv venv "$RUNNER_TEMP/alone"' in job
    assert (
        'uv pip install --python "$RUNNER_TEMP/alone" --no-index '
        '--find-links "$RUNNER_TEMP/dist" stdmcp'
    ) in job
    assert '"$RUNNER_TEMP/alone/bin/python" -m unittest discover -s tests -v' in job
    assert "working-directory: stdmcp" in job
    assert "uv sync" not in job
    assert "persist-credentials: false" in job


def test_stdmcp_is_installed_from_the_wheel_just_built() -> None:
    """uv takes a wheel of the same name and version for the same file. A cache restored
    from an earlier run would then install the old stdmcp in place of the one just built."""
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    job = re.split(r"\n  [a-z-]+:\n", ci.split("\n  stdmcp:\n", 1)[1], maxsplit=1)[0]
    setup = job.split(SETUP_UV, 1)[1].split("\n      - ", 1)[0]
    assert "          enable-cache: false" in setup.split("\n")


def test_a_slow_browser_install_leaves_the_tests_their_time() -> None:
    """The browsers' install has a limit of its own because a slow Ubuntu mirror can stall it.
    Even if the install uses its whole limit, the job's limit leaves the tests at least 20 minutes.
    """
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    job = ci.split("\n  test:\n", 1)[1].split("\n  security:\n", 1)[0]
    install = job.split("- name: Install Chromium and WebKit", 1)[1].split("\n      - ", 1)[0]
    job_limit = re.search(r"^    timeout-minutes: (\d+)$", job, re.MULTILINE)
    install_limit = re.search(r"^        timeout-minutes: (\d+)$", install, re.MULTILINE)
    assert job_limit, "the test job needs a limit"
    assert install_limit, "the browsers' install needs a limit of its own"
    # The suite takes 9 to 12 minutes on CI's runners.
    assert int(job_limit[1]) - int(install_limit[1]) >= 20


def test_the_browser_install_fetches_from_archive_ubuntu_com() -> None:
    """GitHub's runners fetch Ubuntu's packages from a nearby mirror first. When that mirror is
    slow, apt stays on it (https://github.com/actions/runner-images/issues/14823). The step before
    the install points apt at archive.ubuntu.com. It fails if the runner's apt sources are not in
    the form it expects.
    """
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    job = ci.split("\n  test:\n", 1)[1].split("\n  security:\n", 1)[0]
    before = job.split("- name: Install Chromium and WebKit", 1)[0]
    step = before.rsplit("\n      - name: ", 1)[1]
    assert "sudo sed -i" in step
    assert "/etc/apt/sources.list.d/ubuntu.sources" in step
    assert "http://archive.ubuntu.com/ubuntu/" in step
    assert "if grep -q 'mirror+file' \"$sources\"; then" in step
    assert "exit 1" in step


def test_the_browser_install_drops_microsofts_package_repository() -> None:
    """GitHub's runners list Microsoft's package repository, which has answered apt with 403 and
    failed the browsers' install. Footfall needs nothing from it. The step before the install
    removes it and fails if it is still listed.
    """
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    job = ci.split("\n  test:\n", 1)[1].split("\n  security:\n", 1)[0]
    before = job.split("- name: Install Chromium and WebKit", 1)[0]
    step = before.rsplit("\n      - name: ", 1)[1]
    listed = "grep -l 'packages\\.microsoft\\.com' /etc/apt/sources.list.d/*"
    assert f"{{ {listed} 2>/dev/null || true; }} | xargs -r sudo rm -f" in step
    still = "grep -rqs 'packages\\.microsoft\\.com' /etc/apt/sources.list /etc/apt/sources.list.d"
    assert still in step


# A step that fetches Ubuntu's package lists names the command once, in a shell function, and
# calls it up to three times, half a minute apart.
THREE_TRIES = re.compile(
    r"^ +(?P<name>[a-z_]+)\(\) \{ (?P<command>[^\n]+); \}\n"
    r" +(?P=name) \|\| \{ sleep 30; (?P=name); \} \|\| \{ sleep 30; (?P=name); \}$",
    re.MULTILINE,
)
FETCHES_PACKAGE_LISTS = ("apt-get update", "playwright install --with-deps")


def test_every_fetch_of_ubuntus_package_lists_is_tried_three_times() -> None:
    """A server behind archive.ubuntu.com part-way through a sync serves package lists that do
    not match its index, and apt fails with "Mirror sync in progress?". Another server usually
    answers, so each step that fetches the lists tries three times, half a minute apart.
    """
    found = 0
    for workflow in WORKFLOWS:
        for step in workflow.read_text().split("\n      - ")[1:]:
            lines = [
                line
                for line in step.splitlines()
                if any(fetch in line for fetch in FETCHES_PACKAGE_LISTS)
            ]
            if not lines:
                continue
            found += len(lines)
            wrapped = [m["command"] for m in THREE_TRIES.finditer(step)]
            for line in lines:
                assert any(command in line for command in wrapped), (
                    f"{workflow.name}: {line.strip()} is not tried three times"
                )
            assert len(lines) == len(wrapped), f"{workflow.name}: a fetch runs outside its tries"
    assert found >= 3, "the browsers' install, the lint job's apt, and gVisor's apt"


def _step(job: str, name: str) -> str:
    """The text of the step called NAME in JOB, up to the next step or the end of the job."""
    return job.split(f"- name: {name}\n", 1)[1].split("\n      - ", 1)[0]


def test_ci_checks_the_compose_file_with_a_releases_pins() -> None:
    """A release's version.env pins each image by digest. Compose must then give each service
    and the runner's three settings the version followed by the pin, with no space or slash
    between them, as Docker reads a reference.
    """
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    job = ci.split("\n  images:\n", 1)[1]
    names = re.findall(r"^      - name: (.+)$", job, re.MULTILINE)
    check = "Check the production compose file"
    pinned = "Check the production compose file with a release's pins"
    assert names.index(pinned) == names.index(check) + 1
    step = _step(job, pinned)
    assert 'echo "FOOTFALL_VERSION=0.3.0"' in step
    digests = {}
    for pin, letter in (("IMAGE", "a"), ("BROWSERS", "b"), ("PYTHON", "c"), ("NODE", "d")):
        found = re.findall(rf"^ +{pin.lower()}=sha256:(.+)$", step, re.MULTILINE)
        assert found == [f"$(printf '%064d' 0 | tr 0 {letter})"], pin
        assert f'echo "FOOTFALL_{pin}_PIN=@${pin.lower()}"' in step
        digests[pin] = letter
    assert len(set(digests.values())) == 4
    assert "config >" in step
    registry = "ghcr.io/negroni-venture-studios"
    for line in (
        f"image: {registry}/footfall:0.3.0@$image",
        f"FOOTFALL_BROWSERS_IMAGE: {registry}/footfall-browsers:0.3.0@$browsers",
        f"FOOTFALL_PYTHON_IMAGE: {registry}/footfall-python3.13:0.3.0@$python",
        f"FOOTFALL_NODE_IMAGE: {registry}/footfall-node26:0.3.0@$node",
    ):
        assert f'grep -F "{line}" ' in step, line


def test_ci_shellchecks_both_shell_scripts() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    lint = ci.split("\n  lint:\n", 1)[1].split("\n  typecheck:\n", 1)[0]
    for script in ("deploy/footfall", "scripts/release_files.sh"):
        assert f"shellcheck --shell=sh {script}\n" in lint, script


def test_every_action_is_pinned_to_a_commit_with_its_version() -> None:
    for workflow in WORKFLOWS:
        for line in workflow.read_text().splitlines():
            if "uses:" in line:
                assert re.search(r"uses: \S+@[0-9a-f]{40}  # v\d+\.\d+\.\d+$", line), (
                    workflow.name,
                    line,
                )


def test_an_action_has_one_commit_in_every_workflow() -> None:
    """Dependabot moves an action in every workflow at once. Two commits for one action mean
    a workflow was written by hand with another.
    """
    commits: dict[str, set[str]] = {}
    for workflow in WORKFLOWS:
        for action, commit in re.findall(r"uses: (\S+)@([0-9a-f]{40})", workflow.read_text()):
            commits.setdefault(action, set()).add(commit)
    assert commits
    assert {action: found for action, found in commits.items() if len(found) > 1} == {}


def test_isolation_skips_only_what_the_changes_job_rules_out() -> None:
    """A pull request made only of documents and static files skips isolation and masks.
    A push to main runs them, and so does a changes job that failed or said nothing.
    """
    workflow = (ROOT / ".github" / "workflows" / "isolation.yml").read_text()
    runs = "if: ${{ !cancelled() && needs.changes.outputs.isolation != 'false' }}"
    changes = workflow.split("\n  changes:\n", 1)[1].split("\n  isolation:\n", 1)[0]
    isolation = workflow.split("\n  isolation:\n", 1)[1].split("\n  masks:\n", 1)[0]
    masks = workflow.split("\n  masks:\n", 1)[1]
    assert "    needs: changes\n" in isolation
    assert runs in isolation
    assert "    needs: [changes, isolation]\n" in masks
    assert runs in masks
    assert "fetch-depth: 2" in changes
    assert 'if [ "$EVENT" != pull_request ]; then' in changes
    # Without --no-renames, a file moved into docs/ would list only its new path.
    command = (
        "git diff --no-renames --name-only HEAD^1 HEAD | python3 -I scripts/isolation_needed.py"
    )
    assert command in changes


def test_ci_loads_the_skills_in_the_built_footfall_image() -> None:
    """The endpoint reads the skills from beside Footfall's code. Only a built image shows
    that they are there."""
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    job = ci.split("\n  images:\n", 1)[1]
    assert "docker run --rm --entrypoint python footfall-footfall:dev -I -c" in job
    assert "Skills.load(SKILLS_DIRECTORY)" in job
    assert 'test "$(cat "$RUNNER_TEMP/skills.txt")" = "manifest testing triage"' in job
