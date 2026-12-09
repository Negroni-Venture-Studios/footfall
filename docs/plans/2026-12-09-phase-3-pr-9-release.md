# The release implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Footfall publishes releases and installs them: a workflow builds and publishes each release's four images and files, `footfall update` installs the latest release checked and pinned by digest, `cloud-init` installs it on a new droplet, and a guide takes a stranger from a DigitalOcean account to a first run.

**Architecture:** Publishing a release on GitHub runs `.github/workflows/release.yml`. It builds the four images, pushes each under the release's version, and runs `scripts/release_files.sh`, which writes the deployment files, `deploy.sha256`, and a digest file for each image. Those become the release's assets. `footfall update` finds the latest release from the redirect of GitHub's latest-release address, downloads the assets, checks them, pulls each image by its published digest, and replaces its files as a set. It writes the four digests to `version.env` as pins. `deploy/compose.yaml` names each image by its version followed by its pin, so the stack and the runner's environment both carry digests. `runner/spec.py` does not change. The update waits for `/health` before it says it is done (issue #96). The guide, the configuration reference, and a setup section in AGENTS.md describe it all.

**Tech stack:** POSIX sh run by dash, GitHub Actions with Docker Buildx, GitHub's container registry, pytest. No dependency is added.

**Spec:** [docs/specs/2026-12-07-phase-3-droplet-design.md](../specs/2026-12-07-phase-3-droplet-design.md): "The footfall command", "The release path", "Setting up an instance", the goals and anti-goals, and pull request 9 under "The pull requests". The model is Snug: `.github/workflows/image.yml`, `.github/workflows/release-checksums.yml`, `deploy/update.sh`, `deploy/cloud-init.yaml`, and `docs/deploy-digitalocean.md` in Snug's repository.

## Global constraints

- "`update` installs the latest release from GitHub's latest-release address and never falls back to `main`. It checks every file against the `deploy.sha256` published with the release and each image against its published digest. It refuses a release older than the one installed. It replaces the files as a set, pulls the images by digest, and restarts the stack. With `FOOTFALL_REF` set to a branch and `--build`, it fetches that branch's source and builds its images on the droplet."
- "`version` prints the installed release or the branch and commit. It also prints each image's digest."
- "A workflow runs when a release is published on GitHub. It builds the four images: `footfall`, `browsers`, `python3.13`, and `node26`. It pushes each to `ghcr.io/negroni-venture-studios/` under the release's version and records its digest. It attaches the deployment files to the release with `deploy.sha256` and a digest file for each image."
- "Each image appears in the compose file by its version. `footfall update` pins each one by digest. The runner gets the digests of the browsers and runtime images through its environment. Every container of a run therefore starts from a pinned image."
- The `cloud-init` file "installs the `footfall` command" and "runs `footfall update` to install the latest release". It "holds no secrets".
- Anti-goals: "An update that installs unreleased code or an older release without the deployer asking for it." "A setup step that shows a credential to an agent helping someone through it."
- Goal: "Someone with a DigitalOcean account, a domain, and an Anthropic API key can set up Footfall for an organisation or a personal account by following `docs/deploy-digitalocean.md`."
- "The guide says to allow ports 80 and 443 in any DigitalOcean firewall the droplet already has." The droplet is Ubuntu 24.04, 4 vCPUs and 8 GB or more, an SSH key, and IPv6. The name needs an A record and an AAAA record.
- From docs/design.md: "The agent never reads, prints, stores, or asks for a credential. The person types each one into the server or into GitHub. The agent can still check each step by looking up the DNS record, asking the health endpoint whether the server answers, and running `footfall doctor`."
- AGENTS.md security rule 2 holds: container settings come only from `runner/spec.py`.
- Actions are pinned by commit SHA with the version in a comment. Use only SHAs Footfall or Snug already pin. No runtime dependency is added. No test reaches the internet.
- Run everything with `uv run`. Run only the focused tests locally; CI runs the full suite.
- Documentation, interface text, and commit messages are in British English, in sentence case, and free of em and en dashes. They are written with the writing-voice skill and checked with its `voice_audit.py`.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.

## Decisions the spec leaves open

These are rulings made while planning. Each says what it costs if it is wrong.

1. **The pins live in `version.env`.** A release's `version.env` holds `FOOTFALL_VERSION=0.3.0` and four pins, each `@sha256:` and 64 hex digits: `FOOTFALL_IMAGE_PIN`, `FOOTFALL_BROWSERS_PIN`, `FOOTFALL_PYTHON_PIN`, and `FOOTFALL_NODE_PIN`. The compose file names each image as `<registry>/<name>:${FOOTFALL_VERSION:?}${<PIN>:-}`. A build writes no pins, so its references stay `:build-<12 hex>`. The compose file stays byte for byte the file the release published. Wrong, a release whose pins were lost would run by tag alone. Only `footfall update` writes them, from checked digests, and `footfall version` shows them.
2. **The runner learns the digests from its existing variables.** `FOOTFALL_BROWSERS_IMAGE`, `FOOTFALL_PYTHON_IMAGE`, and `FOOTFALL_NODE_IMAGE` become `<name>:<version>@sha256:<hex>`. `Settings.from_env` already accepts that shape. `runner/spec.py` is untouched: the image is a parameter of `container_config`, not one of the settings rule 2 fixes. Wrong, a Docker image store that cannot find a tag-and-digest reference fails each run at its first container. The trial after 0.3.0 starts a run to find out. The fix is to drop the tag from the references.
3. **The latest release comes from a redirect.** `footfall update` asks for `https://github.com/Negroni-Venture-Studios/footfall/releases/latest` with a HEAD request that follows redirects and reads the final address, as Snug does. That needs no API, no token, and no rate limit. The address must be exactly `<releases>/tag/<tag>`, and the tag must match `v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})`. Wrong, a change to GitHub's redirect stops every update. Each says so and changes nothing.
4. **The release's assets.** `compose.yaml`, `Caddyfile`, `footfall`, `cloud-init.yaml`, `deploy.sha256` with a line for each of those four, and `footfall.digest`, `footfall-browsers.digest`, `footfall-python3.13.digest`, and `footfall-node26.digest`, each one line `sha256:<64 hex>`. `footfall update` downloads and checks the three it installs.
5. **One script writes the assets, and the tests are the dry run.** `scripts/release_files.sh` reads `RELEASE_FILES` and `IMAGES` from `deploy/footfall`, so the workflow and `footfall update` agree by construction. The tests publish a fake release with that script and install it with `footfall update`. The workflow has no dry-run mode. Its build and push run for real first with 0.3.0. Wrong, a mistake in the build steps shows at 0.3.0. Running the workflow again by hand with the tag recovers.
6. **One job, amd64 only.** The workflow uses Snug's `docker/setup-buildx-action`, `docker/login-action`, and `docker/build-push-action` at Snug's SHAs, with provenance and an SBOM as Snug has them. It pushes no `latest` tag because `footfall update` never uses one. Wrong, nobody can run Footfall on an arm64 server until a later release adds the platform.
7. **The workflow checks that anyone can pull each image before it uploads the files.** It logs out of the registry and compares each tag's digest, read anonymously, with the one its build pushed. The four packages start private. Alasdair makes each public once and runs the workflow again. Wrong, the first release takes one extra run of about 20 minutes.
8. **Pull first, then switch.** `footfall update` pulls all four images before it touches a file. It stages the new files beside the old as `.new`, writes the marker `.switching`, moves them in, and removes the marker. `update` and `setup` both finish a switch they find marked, after taking the lock, and throw away `.new` files without a marker. Wrong, a crash between two moves that the marker misses would leave two releases' files. The test in Task 5 pins the recovery.
9. **The same release installs again, and going back means building.** A latest release equal to the installed one reinstalls. `compose up` recreates nothing that is unchanged. An older one is refused. `FOOTFALL_REF` without `--build` exits with 2. To go back, `sudo env FOOTFALL_REF=v0.3.0 footfall update --build` builds the older tag from source. Wrong, a rollback takes the time of a build and runs images with no published digest.
10. **The update waits for `/health` (issue #96).** Both paths wait after `compose up` and any Caddy recreation, only when `footfall.env` exists. They ask `https://<domain>/health` as `doctor` does, with `--max-time 5`, up to 60 times, 2 seconds apart. On no answer the files stay installed, the update exits with 1, and it says to run `sudo footfall doctor`. Wrong, a server that takes longer than two minutes to start reports a failure that `doctor` then clears.
11. **This pull request bumps no version.** A follow-up "Release 0.3.0" pull request sets the version in `pyproject.toml`, `footfall/__init__.py`, `tests/test_package.py`, and `uv.lock`, and turns `[Unreleased]` into `[0.3.0] - <date>`. The workflow refuses a tag that differs from those or lacks the changelog heading. So the bump and the tag travel together. Wrong, the release takes one more small pull request.
12. **`cloud-init` bootstraps through the latest release's own script.** It downloads `releases/latest/download/footfall` to a temporary file and runs `sh <file> update`. That update checks and installs everything, the command itself included. The guide links the raw `cloud-init.yaml` on `main`, as Snug's does, because a browser shows it as text. CONTRIBUTING says a change to `cloud-init.yaml` must work with the latest release. Wrong, a `cloud-init` change that needs an unreleased fix breaks new droplets until the next release.
13. **No image pruning.** Old releases' and builds' images stay on the disk. Pruning could remove the browsers or runtime images between runs. An issue tracks a safe clean-up. Wrong, the disk fills after many updates. `doctor`'s 5 GiB check warns first.
14. **The guide is text, without screenshots or prices.** DigitalOcean's labels come from Snug's guide. Pass 1 checks them. The guide embeds the measured memory chart from `docs/architecture.md`. A chart of memory against persona counts needs runs not yet measured. An issue tracks it.
15. **The setup section in AGENTS.md leaves out the MCP token step.** That step arrives with phase 4. The section has the guide's seven steps.
16. **Native execution.** The tasks share one shell script and its test harness in a straight line. One implementer, with a fresh review of the whole branch at the end, costs least.

## Questions only Alasdair can answer

1. **How does an admin set the runner's and proxy's `FOOTFALL_` settings on a server?** `footfall update` replaces `compose.yaml`, so a disk budget or run lifetime set there is lost at the next update. Meanwhile `docs/configuration.md` says those three keep their defaults on a server, and an issue proposes a way.
2. **Should the workflow accept `vX.Y.Z-rc.N` so that 0.3.0 can be rehearsed as a pre-release?** Meanwhile it accepts only `vX.Y.Z`. 0.3.0 is the first real run, and a run by hand with the tag recovers.
3. **When does the README stop saying "Nothing here is ready to deploy yet"?** It could change at 0.3.0 or after the two passes. Meanwhile this pull request keeps the line and the release pull request words its replacement.
4. **The text of the setup section in AGENTS.md.** Task 11 drafts it. AGENTS.md changes need his approval, so the pull request asks him to approve it in review.

## Review focus

1. **Release 0.3.10 after 0.3.9.** Versions compare as numbers, never as text. Task 4 pins it.
2. **A release published while its workflow is still attaching the files.** `footfall update` says to try again in a few minutes and changes nothing. Task 4 pins it.
3. **A power cut between two moves of the switch.** The next `update` or `setup` finishes the set before anything else. Task 5 pins it.
4. **A release candidate published as a full release, so that it becomes the latest.** The workflow refuses its tag, and so does `footfall update`. Tasks 3 and 4 pin it.
5. **Packages left private after the first release.** Droplets would be refused at the pull. The workflow's anonymous check fails before the upload. Task 3 pins its place.

---

### Task 1: Pinned images in the compose file

**Files:**
- Modify: `deploy/compose.yaml` (the four `image:` lines, the runner's three `FOOTFALL_*_IMAGE` values, the header comment)
- Modify: `.github/workflows/ci.yml` (the `images` job gains a step)
- Test: `tests/test_deploy_compose.py`, `tests/test_cli.py`, `tests/test_workflows.py`

**Interfaces:**
- Produces: the pin variables `FOOTFALL_IMAGE_PIN`, `FOOTFALL_BROWSERS_PIN`, `FOOTFALL_PYTHON_PIN`, `FOOTFALL_NODE_PIN`, each empty or `@sha256:<64 hex>`. The web process, the orchestrator, the runner, and the proxy use `image: ghcr.io/negroni-venture-studios/footfall:${FOOTFALL_VERSION:?}${FOOTFALL_IMAGE_PIN:-}`. The runner has `FOOTFALL_BROWSERS_IMAGE: ghcr.io/negroni-venture-studios/footfall-browsers:${FOOTFALL_VERSION:?}${FOOTFALL_BROWSERS_PIN:-}`, and likewise for Python and Node.

- [ ] **Step 1: Write the failing tests**
  - `test_every_image_is_a_release_or_pinned_by_digest`: the four services' line is the one above.
  - `test_the_runner_names_the_versioned_images`: each of the three values above, each with its own pin.
  - `test_each_image_has_its_own_pin`: `re.findall(r"\$\{(FOOTFALL_[A-Z]+_PIN):-\}", COMPOSE)` is `["FOOTFALL_IMAGE_PIN"] * 4 + ["FOOTFALL_BROWSERS_PIN", "FOOTFALL_PYTHON_PIN", "FOOTFALL_NODE_PIN"]` in that order, and each pin follows `${FOOTFALL_VERSION:?}` directly.
  - `tests/test_cli.py`: add `"ghcr.io/negroni-venture-studios/footfall-browsers:0.3.0@sha256:" + "b" * 64` to `test_a_docker_image_reference_is_accepted`. It passes already. It guards ruling 2.
  - `tests/test_workflows.py`: `test_ci_checks_the_compose_file_with_a_releases_pins`. The `images` job has a step that writes a `version.env` with `FOOTFALL_VERSION=0.3.0` and four distinct pins, runs `docker compose ... config`, and greps for `image: ghcr.io/negroni-venture-studios/footfall:0.3.0@sha256:` followed by the image pin and for `FOOTFALL_BROWSERS_IMAGE: ghcr.io/negroni-venture-studios/footfall-browsers:0.3.0@sha256:` followed by the browsers pin.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_deploy_compose.py tests/test_cli.py tests/test_workflows.py -q -k "image or pin"`
Expected: FAIL on the three compose tests and the workflow test. The reference test passes.

- [ ] **Step 3: Add the pins** to `deploy/compose.yaml` and the step to the `images` job, after "Check the production compose file". The header comment says that `version.env` pins a release's images by digest and that a build has no pins.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_deploy_compose.py tests/test_cli.py tests/test_workflows.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**: "Pin a release's images by digest in the compose file"

---

### Task 2: The release's files

**Files:**
- Create: `scripts/release_files.sh`
- Modify: `deploy/footfall` (a block of constants near the top)
- Modify: `.github/workflows/ci.yml` (the `lint` job's shellcheck step)
- Test: `tests/test_release_files.py`, `tests/test_workflows.py`

**Interfaces:**
- Produces, in `deploy/footfall`, each on one line that the script and the tests read with `sed`:
  - `RELEASES=https://github.com/Negroni-Venture-Studios/footfall/releases`
  - `RELEASE_FILES="compose.yaml Caddyfile footfall"`
  - `IMAGES="footfall footfall-browsers footfall-python3.13 footfall-node26"`
  - `RELEASE_PATTERN='v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})'`
- Produces: `sh scripts/release_files.sh <out> footfall=<digest> footfall-browsers=<digest> footfall-python3.13=<digest> footfall-node26=<digest>`. It runs from the repository root whatever the caller's folder. It writes the nine assets of ruling 4 into `<out>`, which must not exist or must be empty. It checks every argument before it writes anything. It exits 1 with a message naming the image for a digest that is not `sha256:` and 64 lower-case hex digits, an image missing, unknown, or named twice, or an `<out>` that holds files.

- [ ] **Step 1: Write the failing tests** in `tests/test_release_files.py`. Run the script under dash, as `tests/test_footfall_command.py` runs the command. `DIGESTS` gives each image a digest of its own: `a`, `b`, `c`, and `d` repeated 64 times.
  - `test_it_writes_the_files_their_checksums_and_each_digest`: the folder holds exactly the nine names. `deploy.sha256` is four lines `f"{hashlib.sha256(data).hexdigest()}  {name}"` for `compose.yaml`, `Caddyfile`, `footfall`, and `cloud-init.yaml`, in that order. Each `<image>.digest` is its digest and a newline. Each copied file is byte for byte the one in `deploy/`.
  - `test_the_lists_come_from_the_footfall_command`: each of the four constants appears exactly once in `deploy/footfall`, with the values above.
  - `test_a_digest_that_is_not_one_is_refused`, parametrized over `"sha256:" + "A" * 64`, `"sha256:" + "a" * 63`, `"a" * 64`, `"sha256:" + "a" * 64 + "\nsha256:" + "b" * 64`, `""`: exit 1, the message names `footfall-browsers`, and no file is written.
  - `test_each_image_must_be_named_exactly_once`: a missing `footfall-node26`, an unknown `footfall-ruby`, and `footfall` twice each exit 1 and write nothing.
  - `test_it_will_not_write_into_a_folder_that_holds_files`.
  - `test_the_script_has_no_dashes_for_prose`.
  - `tests/test_workflows.py`: `test_ci_shellchecks_both_shell_scripts`: the lint job runs `shellcheck --shell=sh deploy/footfall` and `shellcheck --shell=sh scripts/release_files.sh`.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_release_files.py tests/test_workflows.py -q`
Expected: FAIL, `scripts/release_files.sh` does not exist.

- [ ] **Step 3: Write the script** in POSIX sh with `set -eu`. Read the two lists from `deploy/footfall` with `sed -n 's/^RELEASE_FILES="\(.*\)"$/\1/p'` and the same for `IMAGES`, and stop when either is empty. Make `deploy.sha256` with `sha256sum` from inside the folder, so that each line holds the bare name. Add the constants block to `deploy/footfall` with a comment saying that the release workflow and `scripts/release_files.sh` read it. Add the second shellcheck line to CI.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_release_files.py tests/test_workflows.py tests/test_footfall_command.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**: "Write a release's files and their checksums with one script"

---

### Task 3: The release workflow

**Files:**
- Create: `.github/workflows/release.yml`
- Test: `tests/test_release_workflow.py`, `tests/test_workflows.py`

**Interfaces:**
- Consumes: `scripts/release_files.sh`, `RELEASE_PATTERN`, and `IMAGES` (Task 2).
- Produces: on each published release, the images `ghcr.io/negroni-venture-studios/<name>:<version>` and the nine assets.

The workflow, in order. Write no `version:` key anywhere: `test_ci_sets_up_the_uv_the_footfall_image_copies_in` forbids one.
- `on: release: types: [published]` and `workflow_dispatch` with a required input `tag`, "The release's tag, such as v0.3.0". Top-level `permissions: contents: read`. `concurrency: group: release-${{ github.event.release.tag_name || inputs.tag }}`, `cancel-in-progress: false`.
- One job, `publish`, named "publish the release", on `ubuntu-24.04`, `timeout-minutes: 60`, with `permissions: contents: write` (to attach the files) and `packages: write` (to push the images). `env: TAG: ${{ github.event.release.tag_name || inputs.tag }}`.
- "A release's tag": `printf '%s\n' "$TAG" | grep -Eqx '<RELEASE_PATTERN>'`, then `echo "VERSION=${TAG#v}" >> "$GITHUB_ENV"`.
- `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1` with `ref: refs/tags/${{ env.TAG }}` and `persist-credentials: false`.
- "The tag is the version Footfall says it is": `pyproject.toml`'s `version`, `footfall/__init__.py`'s `__version__`, and a changelog heading `## [$VERSION] - YYYY-MM-DD` all agree with `$VERSION`.
- `docker/setup-buildx-action@f87e5991a6d7451dcb8d9637bfbc97413f497069  # v4.4.1`; `docker/login-action@8aa5831fb8d48d8f76594c7ddde61ae58019f550  # v4.8.0` with `registry: ghcr.io`, `username: ${{ github.actor }}`, `password: ${{ secrets.GITHUB_TOKEN }}`.
- Four `docker/build-push-action@c3c9e263c25d99ce0380d002d59b67737d91b0dc  # v7.4.0` steps, ids `footfall`, `browsers`, `python`, `node`, each with `context: .`, `file: images/<folder>/Dockerfile`, `platforms: linux/amd64`, `push: true`, `tags: ghcr.io/negroni-venture-studios/<name>:${{ env.VERSION }}`, `labels: org.opencontainers.image.source=https://github.com/Negroni-Venture-Studios/footfall`, `provenance: true`, `sbom: true`. The folders are `footfall`, `browsers`, `python`, `node`.
- "The release's files": the four digests reach the shell through `env` (`FOOTFALL_DIGEST: ${{ steps.footfall.outputs.digest }}` and so on), and it runs `sh scripts/release_files.sh release "footfall=$FOOTFALL_DIGEST" ...` for all four.
- "Anyone can pull each image": `docker logout ghcr.io`. For each image `docker buildx imagetools inspect "ghcr.io/negroni-venture-studios/$name:$VERSION" --format '{{json .Manifest}}' | jq -r .digest` must equal `release/$name.digest`. A failure prints `::error::` naming the package and saying to make it public on GitHub and run this workflow again with the tag. The step fails after checking all four.
- "Attach them to the release": `GH_TOKEN: ${{ github.token }}` and `gh release upload "$TAG" --repo "$GITHUB_REPOSITORY" --clobber release/*`.

A comment at the top says what the release publishes, that `footfall update` checks it, and how to run it again by hand. Snug's `release-checksums.yml` is the model for that comment.

- [ ] **Step 1: Write the failing tests.** `tests/test_release_workflow.py` reads the file as text, as `tests/test_workflows.py` does.
  - `test_it_runs_when_a_release_is_published_and_by_hand_with_a_tag`.
  - `test_only_its_job_may_write_and_only_contents_and_packages`: the top-level block is `contents: read` alone. The job's block is exactly `contents: write` and `packages: write`. Neither `id-token` nor `pull_request` appears.
  - `test_the_tag_pattern_is_the_one_footfall_update_uses`: the workflow holds `RELEASE_PATTERN`'s value from `deploy/footfall` exactly once.
  - `test_the_tag_must_be_the_packages_version_and_have_its_changelog`: the check step names `pyproject.toml`, `footfall/__init__.py`, and `CHANGELOG.md`.
  - `test_it_builds_and_pushes_each_image_under_the_version`: exactly four build-push steps. For each name in `IMAGES` with its folder: the `file:`, the `tags:`, `platforms: linux/amd64`, and `push: true`. `latest` appears nowhere.
  - `test_it_writes_the_files_from_its_own_builds_digests`: each `steps.<id>.outputs.digest` reaches `release_files.sh` as `<name>=$...`, matched by name.
  - `test_anyone_can_pull_each_image_before_the_files_are_uploaded`: `docker logout ghcr.io` comes before `imagetools inspect`, and both before `gh release upload`.
  - `test_no_expression_reaches_a_shell`: no `run:` block holds `${{`.
  - `test_checkout_takes_the_tag_and_keeps_no_credentials`.
  - `test_the_upload_replaces_what_an_earlier_run_attached`: `--clobber release/*`.
  - `tests/test_workflows.py`: `test_every_action_is_pinned_to_a_commit_with_its_version`. Each `uses:` line in every workflow matches `uses: \S+@[0-9a-f]{40}  # v\d+\.\d+\.\d+$`. And `test_an_action_has_one_commit_in_every_workflow`. Both pass on today's workflows. They guard the new one.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_release_workflow.py tests/test_workflows.py -q`
Expected: FAIL at collection, `release.yml` does not exist. The two guards pass.

- [ ] **Step 3: Write the workflow** as above.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_release_workflow.py tests/test_workflows.py -q && uv run pre-commit run check-yaml --files .github/workflows/release.yml`
Expected: all pass.

- [ ] **Step 5: Commit**: "Publish each release's images and files from a workflow"

---

### Task 4: `footfall update` installs the latest release

**Files:**
- Modify: `deploy/footfall` (`usage`, `cmd_update`, new functions below)
- Test: `tests/test_footfall_command.py`

**Interfaces:**
- Consumes: the constants and `scripts/release_files.sh` (Task 2), the pin names (Task 1).
- Produces, in `deploy/footfall`:
  - `valid_release TAG` succeeds when `TAG` matches `RELEASE_PATTERN`.
  - `older A B` succeeds when version `A` is older than `B`, both `X.Y.Z` without the `v`, compared as numbers with `awk`, as Snug's `older` does. It fails when either is not `X.Y.Z`.
  - `pin_variable NAME` prints the pin's name for each name in `IMAGES`.
  - `image_folder NAME` prints `footfall`, `browsers`, `python`, or `node`. The build path uses it to loop over `IMAGES`.
  - `release_update` is the path without `--build`. It runs, in this order: the root check, the home folder, the lock, finding the latest release, refusing an older one, downloading into `$FOOTFALL_HOME/release.new` (mode 0700), checking the three files and the four digests, `docker pull --quiet <registry>/<name>:<version><pin>` for each image in `IMAGES` order, staging, switching, removing `release.new` and `src`, and starting the stack when `footfall.env` exists.
  - `version.env` for a release is exactly `FOOTFALL_VERSION=<version>` and the four pins in `IMAGES` order, each `NAME=@sha256:<hex>`.
  - The usage gains `  update                   Install the latest release from GitHub (root)` above the `update --build` line.
- The messages, after `footfall update: `:
  - `Could not find Footfall's latest release on GitHub. Nothing was changed.`
  - `GitHub's latest release is <tag>, which is not a version that update installs. Nothing was changed.` The tag is cut to 64 printable characters, as `setup` cuts a metadata answer.
  - `The latest release, <latest>, is older than the installed <installed>. Nothing was changed. To go back to it, build it: sudo env FOOTFALL_REF=v<latest> footfall update --build`
  - `Could not download <file> from release <tag>. Its files may still be on their way, so try again in a few minutes. Nothing was changed.`
  - `<file> does not match the checksum published with <tag>. Nothing was changed.`
  - `What <tag> publishes as the digest of <image> is not a digest. Nothing was changed.`
  - `Could not pull <image> for <tag>. Nothing was changed.`
  - With `FOOTFALL_REF` set and no `--build`, exit 2: `FOOTFALL_REF names a branch to build. Add --build, or unset FOOTFALL_REF to install the latest release.`
  - On success, standard output is `Footfall <version> is installed.`

- [ ] **Step 1: Extend the fakes.** Add the constants `VERSION = "0.3.0"`, `RELEASE = "v0.3.0"`, `LATEST = "https://github.com/Negroni-Venture-Studios/footfall/releases/tag/v0.3.0"`, and `DIGESTS` as in Task 2.
  - `curl`: find the `--output` argument. `*/releases/latest` prints `$FAKE_LATEST` and exits 0, or exits 6 when `FAKE_LATEST_FAILS` is set. `*/releases/download/<tag>/<name>` copies `$FAKE_RELEASES/<tag>/<name>` to the output, or prints a 404 error and exits 22 when it is absent. The metadata and `/health` cases stay.
  - `docker pull` logs and exits 1 when its reference holds `/$FAKE_FAILING_PULL:`.
  - `sha256sum` logs and then runs the real one, which `Host.run` finds with `shutil.which("sha256sum", path="/usr/bin:/bin:/usr/sbin:/sbin")` and passes as `REAL_SHA256SUM`. macOS keeps it in `/sbin`.
  - `Host.publish(tag=RELEASE, digests=DIGESTS) -> Path` runs `scripts/release_files.sh` into `tmp/releases/<tag>`.
  - `Host.install_previous` gains `release: str | None = None`. With it, `version.env` is that release's, with the four pins.
  - `Host.run` passes `FAKE_LATEST=LATEST` unless a test gives `latest=`.

- [ ] **Step 2: Write the failing tests**
  - `test_update_installs_the_latest_release`: after `publish()` and `install_previous()`, exit 0. Standard output is `"Footfall 0.3.0 is installed.\n"`. `version.env` is the five lines with `DIGESTS`' values as pins. `compose.yaml`, `Caddyfile`, and the installed command are byte for byte `deploy/`'s. The pulls are exactly four lines, `f"docker pull --quiet {REGISTRY}/{name}:0.3.0@{DIGESTS[name]}"`, in `IMAGES` order. The first curl line has `--head` and ends `/releases/latest`. Each of the eight assets is fetched from `.../releases/download/v0.3.0/<name>`. No `git` or `docker build` ran. `release.new`, `src`, and every `.new` are gone. `compose up` comes after the last pull.
  - `test_update_never_falls_back_to_main`, over the lookup failing and over `latest=` set to `.../footfall/releases`, `https://github.com/someone/footfall/releases/tag/v0.3.0`, and `.../releases/tag/v0.3.0/../v9.9.9`: exit 1 with the first message. The snapshot is unchanged. No `git`, `docker`, or download ran.
  - `test_update_refuses_a_tag_that_is_not_a_release`, over `v0.3.0-rc.1`, `0.3.0`, `v0.3`, `v0.3.0.1`, `v01.3.0`, and `v0.3.0;x`: exit 1 with the second message, and nothing changed.
  - `test_update_compares_versions_as_numbers`, over (installed, latest, installs): (`0.3.9`, `0.3.10`, yes), (`0.10.0`, `0.9.0`, no), (`1.0.0`, `0.99.99`, no), (`0.3.0`, `0.3.0`, yes), (a build, `0.3.0`, yes), (nothing installed, `0.3.0`, yes). A refusal exits 1 with the third message, downloads nothing, and leaves the snapshot unchanged.
  - `test_a_release_whose_files_are_not_there_yet_changes_nothing`, over each of the eight assets removed after `publish()`: exit 1 with the fourth message naming it. The snapshot is unchanged, nothing is pulled, and `release.new` is gone.
  - `test_a_file_that_does_not_match_its_checksum_changes_nothing`, over the three installed files with a byte appended after `publish()`, and `test_a_file_missing_from_the_checksums_changes_nothing` with `footfall`'s line removed: the fifth message, and the same three checks.
  - `test_a_published_digest_that_is_not_one_changes_nothing`, over Task 2's bad values written to `footfall-browsers.digest`: the sixth message, and the same three checks.
  - `test_a_failed_pull_changes_nothing` with `FAKE_FAILING_PULL=footfall-node26`: the seventh message, and the snapshot unchanged.
  - `test_the_first_update_installs_a_release_without_starting_the_stack`: no home folder before. After, it is 0755 and `version.env` is the release's. The four pulls ran. Nothing ran `compose`.
  - `test_a_release_replaces_a_builds_files_and_a_build_drops_the_pins`: a release over a build leaves no `FOOTFALL_REF` or `FOOTFALL_COMMIT`. `update --build` over that release writes the three build lines and no pin.
  - `test_update_without_build_exits_2` changes to the new message. `test_setup_and_update_refuse_to_run_without_root` and `test_setup_and_update_refuse_while_another_holds_the_lock` also cover a plain `update`.
  - `test_no_command_prints_the_usage` also checks the new `update` line.

- [ ] **Step 3: Run them and see them fail**

Run: `uv run pytest tests/test_footfall_command.py -q -k "release or main or older or numbers or checksum or digest or pull or usage or exits_2 or root or lock"`
Expected: FAIL. A plain `update` exits with 2.

- [ ] **Step 4: Write the release path** with the functions above. Download each asset with `curl --fail --silent --show-error --location --retry 3 --max-time 120 --output`. Find the latest with `curl --fail --silent --show-error --location --head --retry 3 --max-time 30 --output /dev/null --write-out '%{url_effective}'`. Find each file's expected sum with Snug's `awk -v f="$file" '$2 == f || $2 == "*" f { print $1; exit }'`. Check a digest with the shell alone, as Snug's workflow does: exactly `sha256:` and 64 lower-case hex digits, with no second line. Staging and the move reuse the build path's code for now. Task 5 replaces it with the marked switch. Progress lines go to standard error, and the tests do not pin them.

- [ ] **Step 5: Run the tests and see them pass**

Run: `uv run pytest tests/test_footfall_command.py tests/test_release_files.py -q`
Expected: all pass.

- [ ] **Step 6: Commit**: "Install the latest release, checked and pinned by digest"

---

### Task 5: Replacing the files as a set

**Files:**
- Modify: `deploy/footfall` (`cmd_setup`, both update paths)
- Test: `tests/test_footfall_command.py`

**Interfaces:**
- Produces:
  - `stage_files` writes `compose.yaml.new`, `Caddyfile.new`, and `version.env.new` in the home folder and `footfall.new` in `FOOTFALL_BIN`, with today's modes and owners, and records `.caddy-changed`. Then it writes the marker `$FOOTFALL_HOME/.switching`.
  - `switch_files` moves each `.new` that exists onto its name and then removes the marker.
  - `finish_switch` runs right after `take_lock` in `setup` and in both update paths. With the marker it prints `footfall <command>: Finishing the update that was interrupted.` on standard error and calls `switch_files`. Without it, it removes any of the four `.new` files and the folders `release.new` and `src.new`.

- [ ] **Step 1: Write the failing tests**
  - `test_an_interrupted_switch_is_finished_first`, parametrized over `update --build` with `clone_fails=True` and over `setup`. Start with `install_previous()`, then `compose.yaml.new` holding `new compose\n`, `footfall.new` in the bin folder, `version.env.new` holding a release's text, no `Caddyfile.new` (already moved), and `.switching`. After the run, `compose.yaml` is `new compose\n`, the command is the new one, `version.env` is the release's, and neither the marker nor a `.new` file is left. Standard error says the update is being finished.
  - `test_staged_files_without_the_marker_are_thrown_away`: the same `.new` files with no marker. After `update --build` with `clone_fails=True` the old files are unchanged and no `.new` is left.
  - `test_a_failure_while_staging_leaves_the_old_set`: a `chown` fake that fails for `footfall.new` when `FAKE_CHOWN_FAILS` is set. The update exits non-zero, the four files are the old ones, and there is no marker.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_footfall_command.py -q -k "switch or staged or staging"`
Expected: FAIL. The marker is not read.

- [ ] **Step 3: Write the three functions** and use them on both update paths. The comment above `switch_files` says why the marker comes after the last `.new` file.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_footfall_command.py -q`
Expected: all pass. The existing `chown` and leftover tests hold unchanged.

- [ ] **Step 5: Commit**: "Replace the files as a set and finish an interrupted switch"

---

### Task 6: Waiting for the web process (issue #96)

**Files:**
- Modify: `deploy/footfall` (`check_certificate`, both update paths)
- Test: `tests/test_footfall_command.py`

**Interfaces:**
- Produces:
  - `health DOMAIN SECONDS` prints what `curl --fail --silent --show-error --max-time SECONDS https://DOMAIN/health` printed, or the "no answer" text `check_certificate` uses today. `check_certificate` calls it with 10.
  - `wait_for_health DOMAIN` tries `health DOMAIN 5` up to `HEALTH_TRIES=60` times, with `sleep 2` between tries. It succeeds on `ok`.
  - Both update paths call it after `compose up` and any Caddy recreation, when `footfall.env` exists. The domain comes from `footfall.env`. On success they print `<what> is installed.`, where `<what>` is `Footfall 0.3.0` or `Footfall <ref> at <commit>`. Otherwise they print `footfall update: <what> is installed, but https://<domain>/health did not answer within 60 tries, 2 seconds apart. Run sudo footfall doctor to see why.` on standard error and exit with 1.

- [ ] **Step 1: Write the failing tests.** The `curl` fake's `/health` case fails with exit 7 for the first `FAKE_HEALTH_LATE` tries. It counts them in a file beside the log, as `setup-code` counts its tries.
  - `test_update_says_it_is_installed_only_once_the_health_page_answers`, parametrized over a release and a build. With `FAKE_HEALTH_LATE=3`: exit 0. Four health lines carry `--max-time 5`, with three `sleep 2` lines. The first health line comes after `compose up`, and after the Caddy recreation when there is one. Standard output is the installed line.
  - `test_update_gives_up_on_the_health_page_after_60_tries`, over both paths. With `FAKE_HEALTH_LATE=1000`: exit 1, standard output empty, the message above on standard error, 60 health lines and 59 sleeps, and the new `version.env` in place.
  - `test_the_first_update_waits_for_nothing`: no `footfall.env`, no health line, and no sleep.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_footfall_command.py -q -k "health"`
Expected: FAIL. The update never asks `/health`.

- [ ] **Step 3: Write `health` and `wait_for_health`** and call it from both paths.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_footfall_command.py -q`
Expected: all pass. The doctor's `--max-time 10` test holds.

- [ ] **Step 5: Commit**: "Wait for the web process before update says it is done"

---

### Task 7: `footfall version` for a release

**Files:**
- Modify: `deploy/footfall` (`cmd_version`)
- Test: `tests/test_footfall_command.py`

**Interfaces:**
- Produces: when `FOOTFALL_VERSION` in `version.env` is `X.Y.Z`, `footfall version` prints `Footfall <version>` and then a line `<name>  <digest>` for each image in `IMAGES`. The digest is its pin without the `@`. It prints `missing` in its place when `docker image inspect --format '{{.Id}}' <registry>/<name>:<version><pin>` fails. A build prints as it does today.

- [ ] **Step 1: Write the failing tests.** The `docker image inspect` fake fails for a reference holding `/$FAKE_MISSING_IMAGE:`.
  - `test_version_prints_the_release_and_each_pinned_digest`: after a release install, the lines are `"Footfall 0.3.0"` and then `f"{name}  {DIGESTS[name]}"`. The last inspect names `footfall-node26:0.3.0@` and its digest.
  - `test_version_says_missing_for_a_pinned_image_docker_lacks`: with `FAKE_MISSING_IMAGE=footfall-browsers`, that line is `footfall-browsers  missing`.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_footfall_command.py -q -k "version"`
Expected: FAIL. It prints `Footfall  at ` for a release.

- [ ] **Step 3: Branch `cmd_version`** on the version's form.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_footfall_command.py -q -k "version"`
Expected: all pass, the build's test included.

- [ ] **Step 5: Commit**: "Show a release's version and its pinned digests"

---

### Task 8: `cloud-init` installs the latest release

**Files:**
- Modify: `deploy/cloud-init.yaml` (one last `runcmd` step and the comment above `runcmd`)
- Test: `tests/test_cloud_init.py`

**Interfaces:**
- Consumes: `footfall update` without `--build` (Task 4).

- [ ] **Step 1: Write the failing tests**
  - `test_it_installs_the_command_and_the_latest_release_last`: the last `runcmd` step holds `set -e`, `bootstrap=$(mktemp)`, `curl -fsSL --retry 5 -o "$bootstrap" https://github.com/Negroni-Venture-Studios/footfall/releases/latest/download/footfall`, `sh "$bootstrap" update`, and `rm -f "$bootstrap"`. It comes after `systemctl restart docker`.
  - `test_it_never_installs_a_branch`: the file holds none of `--build`, `FOOTFALL_REF`, `raw.githubusercontent.com`, or `/main/`.
  - `test_the_firewall_and_disk_come_before_the_installs` gains `gvisor < footfall`, with `footfall` the index of `sh "$bootstrap" update`.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_cloud_init.py -q`
Expected: FAIL. The step is absent.

- [ ] **Step 3: Add the step.** A comment says that the latest release's own `footfall update` checks every file, pins each image, and installs the `footfall` command, and that the file still holds no secret.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_cloud_init.py -q`
Expected: all pass. CI's `cloud-init schema` step checks the shape.

- [ ] **Step 5: Commit**: "Install the latest release when a droplet is made"

---

### Task 9: `docs/configuration.md`

**Files:**
- Create: `docs/configuration.md`
- Test: `tests/test_configuration_doc.py`

**Interfaces:**
- Consumes: the docstring of `footfall/__main__.py`, `ENVIRONMENT` and `LABELS` from `footfall/orchestrator/instance_settings.py`, and the pins (Task 1).

The document, for admins, in sections:
- **Where the settings live.** `footfall.env`, which `footfall setup` writes and keeps: `FOOTFALL_DOMAIN`, `FOOTFALL_SERVER_ADDRESSES`, and `FOOTFALL_SECRET_KEY`, root's, mode 0600, never edited by hand. `version.env`, which `footfall update` writes: `FOOTFALL_VERSION` and the four pins for a release, or `FOOTFALL_VERSION`, `FOOTFALL_REF`, and `FOOTFALL_COMMIT` for a build. Settings, for everything an admin changes. The keys: the Anthropic key in Settings, and the App's three keys, which Footfall writes itself.
- **Settings**: a row for each `LABELS` value, with its default and its `FOOTFALL_` setting from `ENVIRONMENT` where it has one, and the person's daily ceiling of $25.
- **The services' `FOOTFALL_` settings**: one table whose first two columns are each docstring row's exactly, `| \`NAME\` | default |`, then which service reads it and what it does. Add `FOOTFALL_RUN_COST_CEILING_USD` with 12. Say that on a server `footfall update` replaces `compose.yaml`, so the runner's and the proxy's own settings keep their defaults there (question 1). Say that `FOOTFALL_RUNTIME=runc` is never for a server.
- **The `footfall` command's own settings**: `FOOTFALL_REF` with `--build`, and `FOOTFALL_HOME` and `FOOTFALL_BIN`, which the tests set and a server leaves unset.
- **What Footfall never logs**, linking `docs/security.md`. The seed step's variables are for app authors and link `docs/manifest.md`.

- [ ] **Step 1: Write the failing tests**
  - `test_every_setting_in_the_docstring_is_in_the_reference`: for each row `| \`NAME\` | default |` of the docstring's table, the document has a line starting with that row followed by ` `.
  - `test_every_value_in_settings_is_described`: each `LABELS` value and each `ENVIRONMENT` value appears.
  - `test_the_files_on_the_server_are_described`: each of `footfall.env`'s three, `FOOTFALL_VERSION`, `FOOTFALL_REF`, `FOOTFALL_COMMIT`, and each pin name found in `deploy/compose.yaml` appears.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_configuration_doc.py -q`
Expected: FAIL, the document does not exist.

- [ ] **Step 3: Write the document.** Run `voice_audit.py --register docs` on it.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_configuration_doc.py tests/test_doc_links.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**: "Describe every setting in one place"

---

### Task 10: `docs/deploy-digitalocean.md`

**Files:**
- Create: `docs/deploy-digitalocean.md`
- Test: `tests/test_deploy_guide.py`

**Interfaces:**
- Consumes: the first-run page's labels in `footfall/web/templates/footfall/`, the commands of Tasks 4 to 7, and `docs/manifest.md#an-example`.

The guide's sections, click by click. Each step gives the address or the button's text, what to type where, and what the person should see. Snug's guide is the model for DigitalOcean's labels and for the list of DNS mistakes:
- An introduction for an organisation or a personal account, and **Before you start**: a DigitalOcean account, a domain whose DNS you can change, an Anthropic API key, an SSH key added to DigitalOcean, and owner rights on the GitHub organisation or your own account.
- **1. Create the droplet**: Ubuntu 24.04 (LTS) x64, a plan with 4 vCPUs and 8 GB or more, with the memory chart from `docs/architecture.md` (the same `picture` and alt text) and one run of 12 personas per 4 vCPUs and 8 GB. The SSH key. **Public IPv6 address** ticked. **Startup scripts (Free)** ticked, with `https://raw.githubusercontent.com/Negroni-Venture-Studios/footfall/main/deploy/cloud-init.yaml` pasted in. The name `footfall`. Allow ports 80 and 443 in any DigitalOcean firewall the droplet already has.
- **2. Point a name at it**: the A and AAAA records, with Snug's list of common mistakes.
- **3. Set Footfall up on the droplet**: **Web Console**, `cloud-init status --wait` until `status: done`, then `sudo footfall setup`. Type the domain. It prints the setup code.
- **4. Create the GitHub App**: open `https://<your domain>/setup`, type the code, **Continue**. Then **Use this organisation** with its name, or **Use my own account**. **Create the App on GitHub**, where GitHub lets you change the App's name. Then **Install the App on GitHub**, and choose its repositories. Upload `docs/design/logo/footfall-icon-campari.png` on the App's page. The App's **Advanced** page lists each webhook delivery with Footfall's answer.
- **5. Add the Anthropic key**: **Sign in with GitHub**, Settings, **Anthropic key**, **New key**, **Add the key**. The page then shows the key's last four characters.
- **6. Check the server**: `sudo footfall doctor`, with every line `ok`.
- **7. Add Footfall to one of your repositories**: a `footfall.toml` and a brief from the example in `docs/manifest.md`, then Runs, a **Quick** run first, and **Start the run**.
- **Who can sign in**, **Keeping Footfall up to date** (`sudo footfall update`, what it prints, `sudo footfall version`, and going back to an earlier release by building it), **Changing the domain** (`sudo footfall setup` again lists the App's four addresses), and **If something goes wrong**: a table that covers `footfall: command not found`, `cloud-init status` saying `error` with `/var/log/cloud-init-output.log`, setup's DNS messages, `footfall update` asking you to try again, and `sudo footfall doctor` for anything else.

- [ ] **Step 1: Write the failing tests**
  - `test_the_guide_names_each_command_it_relies_on`: `cloud-init status --wait`, `sudo footfall setup`, `sudo footfall doctor`, `sudo footfall update`, and `sudo footfall version`.
  - `test_the_guide_pastes_the_cloud_init_file_from_github`: the raw address above.
  - `test_the_guide_opens_the_firewall_and_asks_for_both_records`: `80`, `443`, `AAAA`, and `IPv6`.
  - `test_every_footfall_label_the_guide_quotes_is_on_a_page`: for each of `Continue`, `Use this organisation`, `Use my own account`, `Create the App on GitHub`, `Install the App on GitHub`, `Sign in with GitHub`, `Add the key`, and `Start the run`, the guide holds `**<label>**` and some template holds the label.
  - `test_the_guide_takes_both_kinds_of_owner`: it names an organisation and your own account, and links `manifest.md#an-example`.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_deploy_guide.py -q`
Expected: FAIL, the guide does not exist.

- [ ] **Step 3: Write the guide** with the writing-voice skill, and run `voice_audit.py --register docs` on it.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_deploy_guide.py tests/test_doc_links.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**: "Write the guide to setting up Footfall on DigitalOcean"

---

### Task 11: The setup section of AGENTS.md (for Alasdair's approval)

AGENTS.md changes need Alasdair's approval. This task drafts the section. The pull request names it and asks him to approve its text in review. Nothing else in the branch depends on its wording.

**Files:**
- Modify: `AGENTS.md` (a new section, `## Setting Footfall up with someone`, after "Commands")
- Test: `tests/test_deploy_guide.py`

The section holds:
- Whom it is for: an agent helping a person through `docs/deploy-digitalocean.md`.
- The rule, in the design's words: never read, print, store, or ask for a credential. It names them: the setup code, the Anthropic key, `footfall.env`, the App's keys, and SSH keys. The person types each into the server or into GitHub. The agent never runs `footfall setup` or `footfall setup-code`, because both print the setup code. If a credential reaches the conversation, the agent says so and asks the person to replace it.
- The guide's seven steps. For each: what the person does, and what the agent may check. The DNS step: `dig +short A <name>` and `dig +short AAAA <name>` against the droplet's addresses. After setup: `curl -s https://<name>/health` answers `ok`. Step 6: the person runs `sudo footfall doctor` and may paste its output, which holds no secret. Step 7: the agent may write the manifest and brief in the person's repository with them.
- One line saying that connecting the agent over MCP arrives in phase 4.

- [ ] **Step 1: Write the failing test** `test_agents_md_has_a_setup_section_an_agent_can_follow`: the heading exists. The section links `docs/deploy-digitalocean.md`, holds `footfall setup-code`, and holds a numbered list with as many steps as the guide's numbered headings, 7.
- [ ] **Step 2: Run it and see it fail**

Run: `uv run pytest tests/test_deploy_guide.py -q -k agents`
Expected: FAIL, the section does not exist.

- [ ] **Step 3: Draft the section** with the writing-voice skill, and run `voice_audit.py --register docs` on it.
- [ ] **Step 4: Run the test and see it pass**

Run: `uv run pytest tests/test_deploy_guide.py tests/test_doc_links.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**: "Add a setup section an agent can follow"

---

### Task 12: The rest of the documents and the changelog

**Files:**
- Create: `docs/diagrams/release.svg`, built into `docs/images/diagrams/release-light.svg` and `release-dark.svg`
- Modify: `docs/architecture.md` ("The command on the host": a row for `footfall update`, the `--build` row, the `version` row, a paragraph on `version.env`'s pins and the runner's references, and the release diagram)
- Modify: `docs/security.md` (a short section on updates: what `footfall update` checks, that it never installs `main` or an older release unasked, and that the checks guard against a changed registry tag or a broken download, but not against someone who can publish a release on the repository)
- Modify: `images/README.md` (a release's workflow pushes each image under its version, and `footfall update` pulls each by its digest)
- Modify: `CONTRIBUTING.md` (a section "Cutting a release", and the rule about `cloud-init.yaml` from ruling 12)
- Modify: `README.md`, `AGENTS.md` (status line and layout), `CHANGELOG.md`

- [ ] **Step 1: Draw the release diagram.** It shows a release published on GitHub, the workflow pushing four images to the registry and attaching the files, and `footfall update` on the droplet reading the latest release, checking the files, pulling by digest, and starting the stack, with the runner's pinned images. Use the palette's classes, as `sign-in.svg` does. Build it with `python3 docs/diagrams/build.py`. The text around it says the same, so it needs no collapsed block.
- [ ] **Step 2: "Cutting a release" in CONTRIBUTING.md.** (1) On a branch `release-X.Y.Z`, set the version in `pyproject.toml`, `footfall/__init__.py`, and `tests/test_package.py`, run `uv lock`, and turn `[Unreleased]` into `## [X.Y.Z] - YYYY-MM-DD` under a new empty `[Unreleased]`. (2) Merge it once CI is green. (3) On GitHub, **Releases**, **Draft a new release**, tag `vX.Y.Z` on `main`, title `Footfall X.Y.Z`, the changelog's section as the notes, **Publish release**. (4) The Release workflow takes about 20 minutes. The first time, it stops at "Anyone can pull each image". Make each of the four packages public on the organisation's **Packages** page, under **Package settings**, then **Change visibility**, then run the workflow again from **Actions** with the tag. (5) The release then has nine files. On a server, `sudo footfall update`.
- [ ] **Step 3: The status lines.** README: replace "Release 0.3.0 completes phase 3." with "Footfall now publishes releases, and [docs/deploy-digitalocean.md](docs/deploy-digitalocean.md) sets up an instance from one. Release 0.3.0 completes phase 3." Keep "Nothing here is ready to deploy yet." (question 3). AGENTS.md: after "Authenticator codes are merged too. ...", add "The release workflow, `footfall update` for releases, and the deployment guide are merged too. Cutting release 0.3.0 completes phase 3." The layout's `scripts/` row becomes "CI and maintenance scripts (`check_licences.py`, and `release_files.sh`, which writes a release's files)". The `docs/` row names `deploy-digitalocean.md` and `configuration.md`. These are factual fixes. Task 11's section is the change he approves.
- [ ] **Step 4: The changelog**, under `[Unreleased]`. In Added:
  - "`footfall update` installs the latest release from GitHub. It checks every file against the release's `deploy.sha256`, pins each image by its published digest, and refuses a release older than the one installed."
  - "Publishing a release on GitHub builds Footfall's four images, pushes them to GitHub's container registry, and attaches the deployment files, their checksums, and each image's digest to the release."
  - "`deploy/cloud-init.yaml` installs the `footfall` command and the latest release."
  - "`footfall version` prints a release's version and each image's digest."
  - "`docs/deploy-digitalocean.md` sets up Footfall on a DigitalOcean droplet, for an organisation or your own account. `docs/configuration.md` describes every setting."
  - "AGENTS.md has a section that an agent can follow to set Footfall up with someone."
  In Changed:
  - "`footfall update` says the new version is installed only once Footfall answers at `/health`. It fails after 60 tries, 2 seconds apart."
  - "An update that stops partway is finished by the next `footfall update` or `footfall setup`."
  The existing line "The `footfall` command on the host runs `setup`, `update --build`, and `version`." becomes "`setup`, `update`, and `version`".
- [ ] **Step 5: Check them.** Run `voice_audit.py --register docs` on the changed lines, and `uv run pytest tests/test_doc_links.py tests/test_diagrams.py -q`.
Expected: all pass, the new diagram used and up to date.
- [ ] **Step 6: Commit**: "Say how Footfall is released and installed"

---

### Task 13: Handing over

This task bumps nothing. Cutting 0.3.0 is Alasdair's step after he merges: the version bump and the changelog section in their own pull request, the tag, and the release on GitHub, as Task 12's CONTRIBUTING section says (ruling 11).

- [ ] **Step 1: The quick pass**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy && SKIP=pytest uv run pre-commit run --all-files && uv run pytest tests/test_footfall_command.py tests/test_release_files.py tests/test_release_workflow.py tests/test_workflows.py tests/test_deploy_compose.py tests/test_cloud_init.py tests/test_configuration_doc.py tests/test_deploy_guide.py tests/test_doc_links.py tests/test_diagrams.py -q`
Expected: no lint, format, or type errors, and every test passes. `shellcheck --shell=sh deploy/footfall scripts/release_files.sh` passes too where shellcheck is installed. CI runs it either way.

- [ ] **Step 2: Draft the issues** for rulings 13 and 14 and question 1, each labelled enhancement, in Alasdair's voice.

- [ ] **Step 3: The pull request's description**, in Alasdair's voice. It says what the release path does. It says "Closes #96". It lists the rulings and the four questions, with Task 11's section marked as needing his approval. It says that this pull request bumps no version and where the bump goes. It gives these trial steps on the droplet's **Web Console** after the merge:
  1. `sudo env FOOTFALL_REF=main footfall update --build`. It ends `Footfall main at <commit> is installed.` only once `/health` answers.
  2. `sudo footfall doctor` straight after. Every line says `ok`, the certificate's included (issue #96).
  3. `sudo footfall update`. With no release yet it says `footfall update: Could not find Footfall's latest release on GitHub. Nothing was changed.` and exits with 1.

  And after 0.3.0 is cut:

  4. `sudo footfall update` prints `Footfall 0.3.0 is installed.`
  5. `sudo footfall version` prints `Footfall 0.3.0` and four `sha256:` lines that match the release's `.digest` files.
  6. `sudo footfall doctor` passes. A **Quick** run from **Runs** finishes, which shows the runner starting pinned images (ruling 2).

After the last task a fresh reviewer on the most capable model reads the whole branch with this plan's review focus.
