# Contributing to Footfall

Thank you for helping with Footfall. Footfall runs other people's code and lets a model drive a browser against it. Its sandbox comes before its features.

## Before you start

- Read [docs/design.md](docs/design.md) for what Footfall is and the decisions behind it. Planned work is in the [issues labelled enhancement](https://github.com/Negroni-Venture-Studios/footfall/issues?q=is%3Aissue+is%3Aopen+label%3Aenhancement).
- For anything larger than a small fix open an issue first so we can agree the approach.
- Report security problems privately and never in a public issue. [SECURITY.md](SECURITY.md) says how.

## Setting up

You need [uv](https://docs.astral.sh/uv/) and git. uv installs the right Python for you. The tests drive Chromium and WebKit through [Playwright](https://playwright.dev/), the browser automation library. Playwright installs its own builds of both.

```bash
git clone https://github.com/Negroni-Venture-Studios/footfall.git
cd footfall
uv sync
uv run playwright install chromium webkit
uv run pre-commit install
```

The default suite never reaches the internet. The tests that start containers need Docker with gVisor on Linux. They run only in the isolation workflow (`.github/workflows/isolation.yml`). Their containers reach `pypi.org` and `example.com` through the egress proxy.

## The development stack

The development stack in [deploy/dev/compose.yaml](deploy/dev/compose.yaml) runs the egress proxy, the runner, and the orchestrator on your own machine. It has no web pages. `footfall run` sends the testers at an app in a folder instead. You need Docker with gVisor on Linux. A full run also needs an Anthropic API key in `ANTHROPIC_API_KEY`.

Build the images as [images/README.md](images/README.md) describes. Then start the stack from `deploy/dev/` and test [Tiny Tasks](demo-app/README.md), the demo app:

```bash
sudo install -d -o 10001 -g 10001 -m 0750 /var/lib/footfall /var/lib/footfall/workspaces
sudo install -d -o root -g root -m 0700 /var/lib/footfall-runs
FOOTFALL_REPO=/path/to/a/repository docker compose up -d
docker compose exec orchestrator footfall run /repo/demo-app --wait
docker compose exec orchestrator footfall results <the run's id>
```

`FOOTFALL_REPO` defaults to this repository and its demo app. `footfall run` prints the run's id first. When the run ends it prints a table of the testers' results. `footfall results <the run's id> --json` gives their findings and the groups of findings that describe the same problem. `footfall run --quick` runs only the scripted checks and needs no API key.

Docker Desktop on a Mac has no gVisor. To develop on a Mac set `FOOTFALL_RUNTIME=runc` before `docker compose up`. The runner then starts the containers under test without gVisor. Footfall warns you with each command while it is set. The isolation tests refuse to run at all. Never set it on a server.

## Everyday commands

```bash
uv run pytest                      # tests
uv run pytest --cov                # tests with the coverage floor
uv run ruff check .                # lint, including security rules
uv run ruff format .               # format
uv run mypy                        # strict type checking
uv run python scripts/check_licences.py
uv run pre-commit run --all-files  # the fast checks; CI also runs coverage and the security scans
python3 docs/diagrams/build.py     # after changing a diagram in docs/diagrams/
```

### Changing the run database

The run database's tables come from the Django models in `footfall/runs/models.py`. Make a new migration whenever you change a model:

```bash
FOOTFALL_DATABASE=$(mktemp) uv run django-admin makemigrations runs --settings footfall.settings
```

Django opens the run database before it writes a migration. The default is the orchestrator's own database in `/var/lib/footfall`. The command points `FOOTFALL_DATABASE` at a temporary file instead. `tests/test_runs_models.py` fails while a model and its migrations differ.

The web process's own database has its tables in `footfall/web/models.py`. Its migrations are made the same way, with `web` in place of `runs`.

## How a change gets into `main`

`main` is protected:

- Every change arrives through a pull request. Nobody pushes to `main` directly and that includes me.
- These checks must pass on a branch that is up to date with `main`:
  - `lint`
  - `typecheck`
  - `test (3.12)` and `test (3.14)`
  - `security`
  - `dependency-audit`
  - `sbom`
  - `images`: a build of the four container images
  - CodeQL's `analyze (python)` and `analyze (actions)`
  - `isolation`: the sandbox's own tests under gVisor. A pull request that changes only `docs/`, the Markdown files at the top of the repository, or `footfall/web/static/` skips them, and GitHub counts the check as passed.
- Every conversation on the pull request must be resolved.
- Force pushes and deletion of `main` are blocked.
- CI is the gate. No approving review count is required. Stale reviews are dismissed when new commits arrive.

Merge with a squash or a merge commit. Branches are deleted after merging.

## Cutting a release

A release is a tag of the form `vX.Y.Z` on `main`. Publishing it on GitHub builds the images and attaches the files a server installs.

1. Make a branch named `release-X.Y.Z`. Set the version in `pyproject.toml`, `footfall/__init__.py`, and `tests/test_package.py`, and run `uv lock`. In CHANGELOG.md turn `[Unreleased]` into `## [X.Y.Z] - YYYY-MM-DD`, with a new empty `[Unreleased]` above it.
2. Open a pull request and merge it once CI is green.
3. Open **Releases** on GitHub and click **Draft a new release**.
4. Create the tag `vX.Y.Z` on `main`. Title the release `Footfall X.Y.Z`. Write notes that summarise the release and link the changelog.
5. Tick **Set as a pre-release** and click **Publish release**. The Release workflow starts and takes about 3 minutes. Its last step makes the release the latest, once its files are attached.
6. The release then has nine files and is the latest. Run `sudo footfall update` on a server to install it.

While the release is a pre-release, new droplets and `sudo footfall update` install the release before it. If the workflow fails, the release stays a pre-release. Fix the cause and run the workflow again from **Actions** with the tag.

The workflow refuses a tag that is not of the form `vX.Y.Z` or does not match the version in those files and the changelog.

`deploy/cloud-init.yaml` installs the latest release on a new droplet. A change to it must work with the latest release because the guide links the copy on `main`.

## Standards

- **Test first.** Write the test that proves your change, watch it fail for the reason you expect, then make it pass. A test that passes both before and after a change proves nothing about it.
- **Keep to the security requirements.** [AGENTS.md](AGENTS.md) lists them: only the runner talks to Docker, container settings come from one file, no secrets in containers, tools that take paths and never URLs, an append-only conversation, tester text labelled as observations, no secrets in logs, and no test on the internet. Every requirement gets tests as it is built. Keep them passing and extend them.
- **Type hints throughout.** mypy checks them in strict mode.
- **British English** in documentation and interface text. Write it in sentence case with no em or en dashes.
- **Other projects.** Link another project and say what it is where you first name it in a document.
- **Commit messages** are in the imperative mood. Write "Add the egress proxy", not "Added the egress proxy". Keep the first line under 72 characters.
- **Changelog.** Add a line under `[Unreleased]` in CHANGELOG.md for anything a user or operator would notice.
- **Commands and settings.** The docstring of `footfall/__main__.py` has every command and every `FOOTFALL_` setting with its default. [docs/architecture.md](docs/architecture.md) has the same settings and the commands people run. Add a new command or setting to both.

## Dependencies

Footfall keeps its dependencies few and well maintained.

- **Ask before adding one.** Open an issue or say so in the pull request. Give the reason and the dependency's licence.
- Every direct or transitive dependency must have a licence compatible with distributing Footfall as MIT. `scripts/check_licences.py` enforces this in CI. GPL and AGPL are ruled out.
- Every direct or transitive package Footfall installs to run has its own row in [THIRD_PARTY_LICENCES.md](THIRD_PARTY_LICENCES.md). A test fails until a new one is added there.
- Pin new tools and actions to released versions. Pin actions by commit SHA. I review and merge Dependabot's pull requests as they arrive once CI is green.

### Updating Playwright

The browser image runs Playwright's server. The `playwright` package that `uv.lock` pins drives it through the Playwright driver it bundles. The server refuses a client of another minor release, and the image's npm package must match its browsers. So the image runs the driver's own release. playwright-python numbers its releases apart from Playwright's. Its 1.65.3 bundles Playwright 1.65.2. `tests/test_images.py` fails while the image and the driver differ.

Dependabot opens a separate pull request for each release of the `playwright` package. It does not group them with the weekly updates and never moves the browser image itself. When the bundled driver changes, that pull request fails the image test until someone updates the browser image in it:

1. On Dependabot's branch run `uv run pytest tests/test_images.py`. The failure names the Playwright release the image needs. `uv run playwright --version` prints the package's own number, not the driver's.
2. Wait until Microsoft has published the image for that release, `mcr.microsoft.com/playwright:v<release>-noble`. It can appear a day or two after Playwright's release on npm.
3. Change the base image in `images/browsers/Dockerfile` to that tag with the digest that `docker buildx imagetools inspect mcr.microsoft.com/playwright:v<release>-noble` prints. Change `npm install --global playwright@<release>` to match.
4. Push to the same branch. Dependabot stops rebasing a pull request once someone else has pushed to it. Bring the branch up to date with `main` by hand if it falls behind.

If the image already runs the driver's release, the image test passes and the Dockerfile stays as it is. The pull request is merged once every check is green.

## Code of conduct

Everyone taking part is expected to follow the [code of conduct](CODE_OF_CONDUCT.md).

## Licence

By contributing you agree that your contributions are licensed under the [MIT licence](LICENSE).
