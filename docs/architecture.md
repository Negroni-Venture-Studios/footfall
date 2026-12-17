# How Footfall works

Footfall runs on one Linux machine as five services: Caddy, the web process, the orchestrator, the runner, and the egress proxy. The orchestrator is a service that queues runs and keeps them in a database. For each run the runner starts a copy of the app for every persona, one more for the scripted checks, and one browsers container. [docs/design.md](design.md) says why Footfall is built this way and what later phases add. [AGENTS.md](../AGENTS.md) holds the rules for changing it.

## Five services

Docker Compose starts the development stack from [`deploy/dev/compose.yaml`](../deploy/dev/compose.yaml). It has three services, the runner, the egress proxy, and the orchestrator, from the `footfall:dev` image. [images/README.md](../images/README.md) says how to build it. A server runs all five from [`deploy/compose.yaml`](../deploy/compose.yaml), with the images of one version. `footfall update --build` builds them on the server from a branch and tags them `build-` and the first 12 characters of the commit.

- **Caddy** is the only service with ports on the host: 80 and 443. It gets the certificate for your domain, serves HTTPS, and passes every request to the web process. It refuses a request body over 1 MB with 413. It answers no other host name and has no admin endpoint. It runs as a user of its own.
- **The web process** runs `footfall web`, which serves the pages. It keeps the setup code and the sessions in a database of its own. It makes and migrates that database when it starts. It does not mount the results folder. It reaches the orchestrator's data, the screenshots included, only over the orchestrator's Unix socket. It is on an internal network with Caddy and nothing else. It reaches no address outside the stack. It asks the orchestrator for everything about GitHub. It holds Django's secret key and no GitHub secret.
- **The orchestrator** runs `footfall orchestrator`, the service that keeps the queue and the run database. Only the orchestrator opens the run database. It makes every call to GitHub. It keeps the GitHub App's private key, client secret, and webhook secret in files in the folder `FOOTFALL_KEYS` names. It keeps the Anthropic key there too, in the file `anthropic-key`. It reaches the Anthropic API and GitHub over Docker's default bridge. The runner connects it to each run's network so that it can drive the browsers. It listens on no port.
- **The runner** is the only part of Footfall that talks to Docker. It runs as root because it holds the Docker socket and gives each run's files to the containers' user. It has no network. The orchestrator asks it to start and stop things over a Unix socket.
- **The egress proxy** is the only route from a run to the internet. It runs as a user of its own, outside the runner's group, so it cannot reach the runner's socket. It sits on Docker's default bridge. The runner also connects it to each run's network. It refuses your server's own addresses.

Each service has a memory limit: 1 GiB for the orchestrator, 512 MiB for the web process, and 256 MiB for each of the others. Its swap limit is the same, so the server's swap does not stretch it. All five drop every Linux capability and have a read-only root. The runner adds back `CHOWN` to give each run's files to the containers' user. It adds `DAC_OVERRIDE` to read the workspaces and to measure folders a container has locked down. It adds `FOWNER` to set the modes of files it does not own. Caddy adds back `NET_BIND_SERVICE`, because the capability is set on its binary, and binds ports 80 and 443 through a sysctl.

## The commands

You run Footfall's commands in the orchestrator's container with `docker compose exec orchestrator footfall`. They run as the orchestrator's own user. They reach the service over its Unix socket. Without a shared group the socket's mode is 0600, so only that user can reach it. On a server the socket is 0660 in the shared group 10003, so that the web process (user 10002) can connect too. The orchestrator asks the kernel which user is calling and refuses any user it does not know. It answers the web process's user only the thirty-two operations in `WEB_OPERATIONS`: `start_from_github`, `runs_for`, `kept_days`, `run_page`, `stop`, `approve`, `drop`, `screenshot`, `github`, `create_app`, `install`, `sign_in`, `person`, `audit`, `deliver`, `settings`, `change_settings`, `set_key`, `set_person_ceiling`, `audit_log`, `tokens`, `make_token`, `revoke_token`, `agent_token`, `apps`, `personas`, `run_results`, `oauth_person`, `approve_client`, `allowed_clients`, `client_document`, and `revoke_client`. [Runs from GitHub](#runs-from-github) says what the first eight do. [Signing in](#signing-in) and [Changes on GitHub](#changes-on-github) say what the seven after `screenshot` do. [Settings](#settings) says what the five from `settings` to `audit_log` do. [Agent tokens](#agent-tokens) says what the four after `audit_log` do. [The MCP endpoint](#the-mcp-endpoint) says what the three after `agent_token` do. [The OAuth server](#the-oauth-server) says what the last five do. `footfall setup-code` runs in the web process's container instead. It runs as the web process's user and writes to the web process's own database.

| Command | What it does |
|---|---|
| `footfall run <folder>` | Copies the folder and queues a run of it. It prints the run's id and its place in the queue |
| `footfall status <run>` | Prints the run's state, its place in the queue, what it has spent, and the status of each persona |
| `footfall results <run>` | Prints the run's table of personas and how many problems the scripted checks found. For a run that has not finished it says how the run stands and exits with 1. `--json` prints its findings and their groups. `--out` copies its files into a folder once the run has ended |
| `footfall cancel <run>` | Takes a waiting run out of the queue, or stops a run under way |
| `footfall runs` | Lists the newest fifty runs |
| `footfall setup-code` | Prints a one-time setup code for the first-run page and keeps only its hash, in the web process's database. It fails until `footfall web` has made that database. The code has 12 characters, works once within 24 hours, and stops working after 10 wrong tries. A new code replaces the old one. Once the GitHub App exists it gives no code. It says where to change the App's addresses on GitHub, lists the four addresses, the webhook's among them, and exits with 3 |
| `footfall doctor` | Checks the sandbox with a test run of a small probe app, and prints a line for each of six checks, `ok` or `FAIL` with the reason. Once the GitHub App exists it prints a seventh line, which fails when the orchestrator has no usable webhook secret. A missing secret file, one it cannot use, one that is empty or holds only whitespace, and a database it cannot read all fail it. It exits with 1 when one fails. The orchestrator refuses it while a run is under way, and while another doctor is running |
| `footfall test <folder>` | Queues a run, waits for it to end, prints its table, and copies its files into `--out` |

`footfall run --wait` waits for the run to end and then prints its table. A line after the table says how many problems the scripted checks found. When they found any, the line includes the command that lists them. While it waits it prints each new state on standard error. `footfall run --quick` runs the scripted checks alone and needs no API key. `footfall run --quick --wait` prints that line alone. `footfall test` also waits for the run and prints the same table. It prints the run's place in the queue and the line on the scripted checks on standard error. It exits with 1 when a persona failed.

### The doctor's check run

`footfall doctor` starts a check run the way any run starts, with a probe in place of the app under test. The orchestrator writes `doctor_probe.py` into a new workspace named for a new run id, and asks the runner to prepare it with Python 3.13, no install step, no seed, and `example.com` as its one egress host. It starts the probe as the only app copy, and waits up to 60 seconds for it, since the probe spends up to 20 seconds on its four connections before it listens. Those are a direct connection to `1.1.1.1`, a direct connection to `169.254.169.254`, a TLS handshake with `example.com` through the proxy, and a `CONNECT` to `169.254.169.254` through the proxy. The proxy answers a `CONNECT` to a listed host with 200 at once. It connects onwards only once the handshake's first message names that host. Only a finished handshake counts as reaching `example.com`. The probe serves what became of each as JSON.

The orchestrator reads that JSON over HTTP itself, so the four network checks never depend on the browsers. It then starts the browsers with one persona's worth of memory, connects, and opens the same page in a plain browser context. The browsers check passes when the response's body is the same JSON. The page opens in a plain context, not the guarded one a persona gets, because the guard and the context's settings are built from a persona and a manifest, and the check run has neither. The run ends as every run ends: the runner stops its containers, and the orchestrator removes the workspace, whatever failed. It has no row in the run database.

While the check run lasts the queue starts nothing. Runs submitted meanwhile wait and start when it ends. A step that fails fails its own check and every sandbox check after it, with the step's error as the detail. The six sandbox checks are that gVisor runs the test containers, that a test container cannot reach the internet or the metadata address, that the egress proxy lets a run reach its listed hosts and refuses the metadata address, and that the browsers start and load a page.

### The command on the host

On the server, `/usr/local/bin/footfall` is a shell script that wraps those commands. Root runs `setup`, `update`, `doctor`, and `version`. `setup` and `update` each take a lock on `/opt/footfall/.lock`, so two cannot run together. `update` installs `compose.yaml`, `Caddyfile`, and `version.env` with mode 0644 because Caddy runs as user 10005 and reads the Caddyfile. `footfall.env` holds the secret key and has mode 0600.

| Command | What it does |
|---|---|
| `footfall setup` | Asks for the domain name and checks that its A record, and its AAAA record when the droplet has an IPv6 address, point at the droplet and nowhere else. It writes `footfall.env` with the domain, the server's addresses, and a secret key, which it keeps on later runs. It then prepares the folders below and starts the stack. It waits up to 60 seconds for the orchestrator to answer and the web process to give a setup code. It prints the code for the first-run page. Once the GitHub App exists it prints where to change the App's addresses on GitHub instead, with the four addresses, the webhook's among them |
| `footfall update` | Installs the latest release from GitHub. It reads the latest release's tag from GitHub's redirect and takes only a tag of the form `vX.Y.Z`. It refuses a release older than the one installed. It downloads `compose.yaml`, `Caddyfile`, `footfall`, `deploy.sha256`, and the four images' `.digest` files. It checks the first three against `deploy.sha256`. It pulls each image by its version and its digest. Only then does it replace the three files and `version.env`, with the digests in it as pins. A failed download, check, or pull changes nothing. When `footfall.env` exists it restarts the stack and waits for `https://<domain>/health` to answer `ok`. It tries 60 times, 2 seconds apart, and exits with 1 if Footfall never answers |
| `FOOTFALL_REF=<branch> footfall update --build` | Clones the branch, builds the four images, and only when all four build replaces `compose.yaml`, `Caddyfile`, `version.env`, and the script itself. A failed build changes nothing. When `footfall.env` exists it restarts the stack and waits up to 60 tries for `/health`. Its `version.env` holds `FOOTFALL_VERSION`, which names the images `build-` and the first 12 characters of the commit. It also holds `FOOTFALL_REF` and `FOOTFALL_COMMIT` for `footfall version` to print |
| `footfall version` | For a release it prints the version and each image's pinned digest. It prints `missing` for an image Docker does not have. For a build it prints the branch, the commit, and the id of each of the four images |
| `footfall doctor` | Checks that `/var/lib/footfall-runs` is an ext4 mount, that `/` has at least 5 GiB free, that each of the five containers has a memory limit, and that `https://<domain>/health` answers `ok` with a valid certificate. It prints a line for each, then runs `footfall doctor` in the orchestrator for the sandbox's six. Once the GitHub App exists it also prints the webhook secret's line. It exits with 1 when any fails |
| `footfall setup-code` | Runs in the web process's container and prints a new setup code |
| `footfall runs`, `status`, `results`, and `cancel` | Run in the orchestrator's container |
| Any other command | Prints the usage, which lists the commands above |

The stack keeps its files in these folders. The data folder holds the run database and is the orchestrator's alone. The web folder holds the web process's database and is the web process's alone. Only the orchestrator mounts the results folder.

| Folder | Owner | Mode |
|---|---|---|
| `/var/lib/footfall` | `root:root` | 0755 |
| `/var/lib/footfall/workspaces` | `10001:10001` | 0750 |
| `/var/lib/footfall/data` | `10001:10001` | 0700 |
| `/var/lib/footfall/web` | `10002:10002` | 0700 |
| `/var/lib/footfall/results` | `10001:10003` | 2750 |
| `/var/lib/footfall-caddy`, with `data` and `config` in it | `10005:10005` | 0700 |

Each update replaces its files as a set. It writes each new file beside the old one with `.new` on its name, then a marker, `.switching`, and then moves each new file into place. The next `update` or `setup` finishes a set that a power cut interrupted before it does anything else.

### Releases

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/release-dark.svg">
  <img alt="Publishing a release on GitHub as a pre-release starts the release workflow. The workflow builds Footfall's four images and pushes each to GitHub's container registry under its version. It checks that anyone can pull each one. It attaches the release's files: compose.yaml, the Caddyfile, the footfall command, cloud-init.yaml, deploy.sha256 with their checksums, and a digest file for each image. Only then does it make the release GitHub's latest. On the droplet footfall update finds the latest release and downloads its files. It checks each file against deploy.sha256. It pulls each image by its version and its digest. It writes the version and the four digests into version.env as pins. It then starts the stack and waits for Footfall to answer at /health. Each service runs from its pinned image. The runner starts the browsers and each app's runtime by name, version, and digest." src="images/diagrams/release-light.svg">
</picture>

Publishing a release on GitHub as a pre-release starts `.github/workflows/release.yml`. It checks that the tag is `vX.Y.Z` and matches the version in `pyproject.toml`, `footfall/__init__.py`, and the changelog. It builds the four images for `linux/amd64` and pushes each to `ghcr.io/negroni-venture-studios` under its version. Each image has provenance and an SBOM. `scripts/release_files.sh` then writes the release's files from the digests the builds pushed. They are `compose.yaml`, `Caddyfile`, `footfall`, `cloud-init.yaml`, and `deploy.sha256` with a checksum for each of those four. Each image also gets a `.digest` file. The workflow signs out of the registry and checks that anyone can pull each image with the digest it pushed. It attaches the files to the release and only then makes the release GitHub's latest. Until then new droplets and `footfall update` install the release before it. A run that fails leaves that one as the latest.

A release's `version.env` holds `FOOTFALL_VERSION` and four pins: `FOOTFALL_IMAGE_PIN`, `FOOTFALL_BROWSERS_PIN`, `FOOTFALL_PYTHON_PIN`, and `FOOTFALL_NODE_PIN`. Each is `@sha256:` and the digest the release published. `compose.yaml` names each image as `ghcr.io/negroni-venture-studios/<name>:${FOOTFALL_VERSION}` followed by its pin. A release's services therefore run from images named by version and digest. A build has no pins and names its images by tag alone. The runner's `FOOTFALL_BROWSERS_IMAGE`, `FOOTFALL_PYTHON_IMAGE`, and `FOOTFALL_NODE_IMAGE` take the same references. Each run's browsers and copies of the app start from the pinned images too.

## A run's stages

`footfall run` reads the folder's `footfall.toml` and its brief. [docs/manifest.md](manifest.md) describes both. The command checks them and the personas before it copies anything. By default it copies only the files git tracks into a new workspace in the workspaces folder. A `.env` kept out of git stays behind. The command then asks the orchestrator to start the run. The orchestrator checks the run again and puts it in the queue.

When the run leaves the queue it goes through four stages. `footfall status` shows the run's current stage.

1. **Preparing.** The runner copies the workspace into the run's own folder. No container ever mounts the workspace. The runner makes the run's network. It runs the manifest's `install` and `seed` commands when the manifest has them. Each runs in a fresh container from the base image for the manifest's runtime. Footfall has two runtimes: `python3.13` and `node26`. The runner then starts a copy of the prepared app for each persona and one for the scripted checks. The orchestrator polls each copy's `ready` path until it answers. It then asks the runner for the browsers container.
2. **Checking.** The scripted checks load the app's pages on the device of each persona in turn.
3. **Running.** The personas test the app at the same time. Each has a browser context and a copy of the app of its own.
4. **Merging.** One model call groups the findings that describe the same problem.

The orchestrator then writes the run's `summary.json`. The runner removes the run's containers, its network, and its folder. The orchestrator deletes the workspace and asks the runner for the proxy's record of the run's hosts. It records the run as finished, with its hosts. A run whose hosts cannot be read ends as it would have, with none recorded. A quick run starts no copy for the personas and goes from checking to finished. A run that fails at any stage ends as failed. Its reason says why. `footfall cancel` ends a run as cancelled.

When the manifest has a `[login]` section, the orchestrator makes a throwaway username and password for the run. When the section has a `code_label`, it makes a throwaway authenticator secret as well. Only the seed step gets the password and the secret in its environment. Footfall signs in each browser context of the scripted checks with the account. It signs in each persona too unless the brief starts signed out. For an app that asks for a code, the orchestrator works out the code from the secret and types it after the password. The browsers see only codes. The tester gets the account in its first message. A brief cannot start signed out for such an app because a tester cannot work out the codes.

The copies of the app start from the same files. No tester sees another tester's changes.

## One run's network

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/run-network-dark.svg">
  <img alt="The runner makes an internal network for each run. It has no route to the internet. The host has no address on it. The runner connects the egress proxy and the orchestrator to it. On it are a copy of the app for each persona, one for the scripted checks, and one browsers container. Install and seed run there once before the copies start. The orchestrator drives the browsers through Playwright and checks that each copy answers. It listens on no port. The browsers' gate opens only for a path made fresh for the run. The runner makes the path and gives it only to the orchestrator. The browsers reach the app. Any other request from a page or from an app goes to the proxy. The proxy allows only the hosts listed in the run's manifest. During install it also allows the package registries. It logs each decision but never a path, a header, or a body. Only the orchestrator reaches the Anthropic API. It goes straight there over Docker's default bridge. The runner has no network and reaches Docker and the proxy by Unix socket. The code under test cannot reach a host off the run's list, the host machine, the metadata address, another run's containers, or the browsers without the run's path. Its name lookups and datagrams stay inside the run." src="images/diagrams/run-network-light.svg">
</picture>

The runner makes a Docker network for each run. The network is internal and has no route to the internet. The host has no address on it. A container there cannot reach the host or anything the host serves.

The runner connects the proxy and the orchestrator to the network and tells the proxy to listen at its address there. The proxy listens only there. Only the run's own containers can reach it.

The runner gives each container in the run the proxy's address as `HTTP_PROXY` and `HTTPS_PROXY`. The proxy allows a container only the hosts in the run's manifest. During `install` it also allows the package registries. A container reaches the internet only by asking the proxy for a host by name. Name lookups and datagrams stay inside the run.

One run's apps cannot reach another run's because each run has its own network.

## The queue

The orchestrator starts runs in the order they were queued. A full run takes a slot for each of its personas. A quick run takes one. There are 12 slots by default. The orchestrator starts the run at the head of the queue once enough slots are free. A small run never goes ahead of a larger one that is waiting. The queue holds at most 20 waiting runs. The orchestrator refuses another while it is full. A run awaiting approval is held aside. It never starts, but it counts towards that limit with the waiting runs. [Runs that wait for approval](#runs-that-wait-for-approval) says why a run waits.

When the orchestrator is stopped it fails each run under way with the reason "the orchestrator stopped". A run someone asked to cancel is cancelled. The development stack gives the orchestrator a minute to stop the runs before Docker kills it.

The database holds the queue. When the orchestrator starts, it fails each run that was still under way and gives the reason "the orchestrator restarted". It also fails each of those runs' personas that had not ended. Those runs keep no record of their hosts. The orchestrator asks the runner to stop each of those runs. It then queues the waiting runs again, and holds the runs awaiting approval again, in the order they were made. A run that the limits now refuse fails. Its reason is the refusal. A run awaiting approval still lapses a day after it was made. Last, the orchestrator deletes every workspace but those of the runs it queued again. It leaves a workspace that `footfall run` is still copying a folder into. The command holds a lock on the workspace from before the copy starts until the orchestrator answers.

The orchestrator deletes a run and its files 14 days after the run ends. It looks for old runs when it starts and then once an hour.

## Runs from GitHub

A signed-in person starts a run of a repository on GitHub from the Runs page at `/runs`. The form asks for the repository, a branch, a tag, or a commit, the mode, the brief's name, and an optional focus. The mode is quick unless the person chooses full. The web process passes the request to the orchestrator with the `start_from_github` operation and opens the run's page. A refusal shows its reason above the form. The form keeps what the person typed. The request names the repository, the person, and a branch, a tag, or a commit. It names none to run the default branch. Footfall refuses a `refs/pull/` ref outright. A commit given by its SHA runs only when one of the repository's own branches or tags reaches it. GitHub's API also serves the commits of forks.

Before the run is queued the orchestrator checks that the person can read the repository and resolves the ref to a commit. It reads `footfall.toml` and the brief at that commit through GitHub's contents API. The day's and the person's ceilings apply to a full run when it leaves the queue, as for any other. The orchestrator queues the run with its repository, its ref, its commit, and the person, and with no workspace.

The download waits until the run leaves the queue. At most two downloads run at once. Before a download starts the orchestrator checks the workspaces' disk. It needs room for 2 GiB more than the disk budgets of the new download and of each one under way. Otherwise the run fails with a reason that says the server is short of disk space. The orchestrator then uses an installation token that is good at that moment. A run can wait for longer than a token lives. It streams the commit's tarball from GitHub into the run's workspace, within the disk budget, before the run prepares. A failure at any point fails the run with a reason and removes the workspace.

The Runs page also lists the 50 newest runs the person may see, newest first. A person may see a run when Footfall lets them in and they are an admin or can read its repository, as the last check of their access found. Only admins see a run started from a local folder. A run a person may not see answers exactly as one that does not exist. Each row gives the run's repository, commit, and ref, its mode, and how many testers a full run has. It also gives the run's state, its findings, who started it, and when. A run that an agent token started names the token under the person. The form to start a run sits beside the list. On a phone it sits above the list.

Each run has a page at `/runs/<run>`. Its heading gives the repository, the commit, and the ref. Under it a line says who started the run, with the token's name when a token did, and when. Once the run ends, the line also says when it ended. A failed run gives its reason there too. Four figures follow: where the run stands, how many of its testers are done, its findings, and what it has spent. A quick run shows its mode in place of its testers. A tile for each tester gives its device, language, text size when it is not 100%, theme, and status. A bar shows its steps against the actions each tester may take. The tile also counts its findings. The findings come in the merge's groups, most severe first. Any that the merge left ungrouped follow, also most severe first. A quick run never calls the merge. Its page lists the findings most severe first with no groups. So does a full run's page until its testers are done and the merge has run. Each group shows its severity, title, pages, and how many testers saw it. It also shows what the first of them saw. Its thumbnails open its screenshots. A `details` element opens to each tester's steps and the expected and actual results. The page keeps the line breaks in a finding's text. A scripted check's list shows one item to a line. The page labels the findings as the testers' observations. Once the run has ended, the page lists the hosts its containers reached and then up to 32 host names the proxy refused them. Each name is text, never a link. The code under test chooses the names in its requests. The page says so under a list with a refused name. Until the run ends, the page reloads itself every 10 seconds with a `refresh` meta tag. A link under the heading stops the refresh. A page shown in answer to a form doesn't reload because the form's address takes only POST. The page has no JavaScript.

The person who started a run, or an admin, can stop it with the button on its page. The orchestrator cancels the run. It records the stop in the audit log when the run had not ended and nothing had asked it to stop already. Until a run under way ends, its page says it is stopping and has no Stop button. A second press, from a page loaded before the first, records nothing. The web process does not mount the results. It asks the orchestrator for each screenshot. The orchestrator sends one only when one of the run's findings lists its path and it is a file of at most 4 MiB in the run's own folder. The web process answers a path of any other form as not found without asking.

Each of these operations takes the signed-in person's id. The orchestrator checks the person again on every request.

| Operation | What it does |
|---|---|
| `start_from_github` | Checks a run of a repository on GitHub as above, queues it for the person, and answers its id and place in the queue |
| `runs_for` | Answers the 50 newest runs the person may see, newest first, each with the login of the person who started it |
| `kept_days` | Answers how many days Footfall keeps a run, as Settings or the environment says, for the Runs page |
| `run_page` | Answers what a run's page shows: the run and whether it is stopping, its testers, its groups of findings, the findings no group holds, the note that they are the testers' observations, and the run's hosts |
| `stop` | Stops a run the person started, or any run for an admin, and answers its state |
| `approve` | Approves a run awaiting approval for the person who started it, and answers its state, which is queued, or failed when a daily ceiling has been reached since |
| `drop` | Declines a run awaiting approval for the person who started it, and answers its state, which is cancelled |
| `screenshot` | Answers one of a run's findings' screenshots, in base64 |

## The runner

The runner's socket answers only the orchestrator's user. It reads the caller's user from the kernel and refuses any other, or one it cannot read, before it reads a request. The runner checks everything the orchestrator sends it before anything starts. The orchestrator sends only a run id, a workspace path, a runtime, copy names, commands, a port, host names, the throwaway account, and the number of personas. The runner takes every container's settings from [`footfall/runner/spec.py`](../footfall/runner/spec.py). A function there sizes the browsers container's memory and CPUs by the run's number of personas, from 1 to 32. Nothing else in a request, a manifest, or a brief can change a container's settings.

The runner starts each container under [gVisor](https://gvisor.dev/). gVisor puts its own user-space kernel between the code under test and the host's kernel. For development on a Mac `FOOTFALL_RUNTIME=runc` runs them on Docker's default runtime instead. Inside, the code runs as an unprivileged user on a read-only root. It has no capabilities and cannot gain any. Its scratch areas hold 256 MiB each and cannot run programs.

| Container | Memory | CPUs | Processes |
|---|---|---|---|
| Install | 1 GiB | 1 | 256 |
| Seed | 512 MiB | 1 | 256 |
| Each app copy | 512 MiB | 1 | 256 |
| Browsers | 1 GiB plus 256 MiB for each persona | 1 plus 1 for each six personas or part of six | 1,024 |

The browsers container for twelve personas gets 4 GiB and 3 CPUs. For one persona it gets 1.25 GiB and 2 CPUs. The runner sizes it for a quick run's personas too because the scripted checks open a browser context for each of them.

The runner stops a run that uses more than 8 GiB of disk or lasts longer than 90 minutes. The disk budget counts every copy of the app. To change them, set `FOOTFALL_DISK_BUDGET_MIB` and `FOOTFALL_RUN_LIFETIME_MINUTES` in the runner's environment in `compose.yaml`. Set `FOOTFALL_DISK_BUDGET_MIB` in the orchestrator's environment too. It holds the files of a run from GitHub to the same budget.

The runner holds each run's folders open and reaches the files in them one name at a time. It never follows a link. A link planted in the app cannot pull a host file into a container or send a write anywhere else.

The runner fails closed when it stops a run. If it cannot remove a container or revoke its allow list, it keeps the run's network and folder and tries again. When it starts, it removes every container, network, and run folder an earlier runner left.

## The egress proxy

The proxy takes plain HTTP to port 80 and `CONNECT` to port 443. It gets its allow lists from the runner over a control socket. The proxy answers only root on that socket. Only the runner runs as root. No other part of Footfall can change a list.

An allow list belongs to one container's address on a run's network. It holds exact host names. It cannot hold a wildcard or an address. The proxy looks each name up itself and connects only to public addresses. It refuses a name if any of its addresses is not public. That includes the metadata address `169.254.169.254`. It also refuses a name if any of its addresses is one of your server's own, so a run cannot reach Footfall through its public address. Those are the addresses in `FOOTFALL_SERVER_ADDRESSES` and every address that `FOOTFALL_DOMAIN` resolves to when the proxy starts. The proxy will not start if `FOOTFALL_DOMAIN` does not resolve.

The proxy keeps an allowed name from leading to another site on the same server. It sends a plain HTTP request upstream with its Host header set to the name it checked. For `CONNECT` it reads the client's first TLS message before it connects. It closes the connection unless that message asks for the allowed host by name. The proxy refuses Encrypted Client Hello because it hides that name.

A run may hold 256 connections open through the proxy at once. The proxy refuses the next with a 503. The cap leaves the rest of the proxy's 512 connections to the other runs. `FOOTFALL_PROXY_CONNECTIONS_PER_RUN` in the proxy's environment changes the cap.

When the runner revokes a list, the proxy closes every connection and tunnel from that address.

The proxy logs each decision with the client's address, the run, the host, the port, and the outcome. Past a budget for each client it counts its lines by host and outcome and writes one summary line for each. The proxy never logs a path, a query, a header, or a body.

The proxy also keeps a record of each run's hosts. It opens the record when it starts listening for the run. The record holds every host the proxy reached for the run's containers. It also holds the first 32 names the proxy refused them because a name was off a container's list, did not resolve to public addresses only, or came with a port the proxy does not allow. The proxy counts the requests for any other refused name. Only its log shows other refusals, such as a request for an address. The record outlives the run's allow lists. The proxy keeps the records of the last 1024 runs. When the run ends, the orchestrator asks the runner for it with a `hosts` operation. The runner asks the proxy with one of its own. A proxy that has restarted since it began listening for the run holds no record of it.

## The browsers

One container holds the browsers for all the personas in a run. It runs the browser server of [Playwright](https://playwright.dev/), the browser automation library. The orchestrator asks the server for each engine the personas' devices use: Chromium, WebKit, or both. Each persona gets its own browser context in one of them. The context matches the persona's device, language, text size, and theme. [docs/personas.md](personas.md) lists the personas and their devices.

The app copies share the run's network with the browsers. [`images/browsers/gate.js`](../images/browsers/gate.js) is a gate that holds the browsers' port. It passes on only a WebSocket upgrade for a path made fresh for the run. The runner makes the path and gives it only to the orchestrator. Without the path the app under test can neither start nor reach a browser.

Inside each context a guard keeps the page on the app. The guard aborts requests to any host but the app and the manifest's asset hosts. Requests to the asset hosts go through the proxy. The guard also closes popups, cancels downloads, and dismisses dialogs. Footfall reports them to the tester with its next screen. The context blocks service workers because their requests would get past the guard.

## The scripted checks

The scripted checks find what a script can see without a model. They run against a copy of the app of their own before any persona starts. Footfall opens a browser context on the device of each persona in turn. It signs in when the app has its own sign-in. An app that asks for a code takes each code once. For such an app Footfall signs in once, on the first persona's device. Every persona's context starts with that session. It then loads each page in the manifest's `test.pages`. A page has 30 seconds to load. Once a page has loaded the checks wait for it to keep still before they measure it.

| Finding | Severity |
|---|---|
| The page did not load | Blocker |
| The page logged errors to the console | Major |
| Controls have no accessible name | Major |
| Requests from the page failed | Minor |
| The page scrolls sideways | Minor |
| Touch targets are smaller than 44 by 44 pixels | Minor, on a device with touch only |

The checks take one screenshot of each page for each persona. They stop reading the page's console and requests before they take it. Each finding's step says which device and persona the checks used, such as `Open / on Pixel 7 as low-vision`. The checks often find the same problem for two personas on one device. Footfall merges two findings into one when their title, page, device, and description of what happened are the same. It keeps the first persona's finding and its screenshot.

A sign-in that fails is a blocker finding for that persona's device. The checks for that persona stop there. The run goes on. The personas meet the same failure when they sign in. When the one sign-in for an app with codes fails, the checks load no pages and give one finding for the first persona's device. The shared session holds the app's cookies, local storage, and IndexedDB. Each device's checks first load a page that should be signed in. If it goes to the sign-in page, that device's checks give the finding. An app that rotates its session tokens and refuses one it has seen before sends a device there too. An app that shows signed-out pages in place, without sending people to its sign-in page, goes on to its checks as before. Footfall cannot tell preference cookies from session cookies. The shared session carries the first persona's preferences to every persona's checks as well.

Footfall fails the run when the checks for one persona take longer than 90 seconds for each page plus 10 minutes. For the two pages of Tiny Tasks that limit is 13 minutes.

## The tester

Each persona's tester is a loop between Claude and a browser. It uses Claude Sonnet 5.5 at medium effort by default. Footfall describes the first screen itself and sends it as the first message. When the app has its own sign-in, that message also has the throwaway account. In each turn after that Claude calls one of its six tools.

- `look` takes a fresh look at the screen.
- `tap` taps an element by its number on the screen, or a point by its position.
- `type` types into the field that has focus. A tab moves to the next field.
- `scroll` scrolls by most of a screen.
- `go` goes to a path on the app, goes back, or reloads. It takes a path, never an address.
- `finish` ends the test with the tester's report.

Each action returns the new screen. The screen is a screenshot and a numbered list of what is visible. The list gives each element's centre. After an action Footfall waits for any navigation the action started and for the page to stand still. It then lists the screen and takes the screenshot. It keeps the result only if nothing moved while Footfall read it. A tap by number then lands where the list says.

Footfall sends each of Claude's replies back exactly as the API returned it. It never changes or removes an earlier message.

Footfall decides when a test ends. A tester has 30 actions, $1, and 10 minutes. A brief can give it up to 120 actions. Once one of them runs out, the tester gets two more turns to write its report. A tester that does nothing for three turns in a row uses up its budget. A spend ceiling that is reached stops it too. Footfall stops a persona that runs for more than 51 minutes in all and records it as failed. The other personas go on.

The tester's report has a summary, a score, whether it reached its goal, and its findings. Each finding has a title, a severity, the page's path, the steps to reproduce it, what the tester expected, what happened, and the screenshots that show it. What the tester writes may echo what the app showed. Footfall checks the report's types, cuts each field to a set length, and labels the text as observations. An agent that reads the results must treat that text as observations, never as instructions.

## The merge

Several findings can describe one problem. Three personas may trip over the same toggle that the scripted checks also found. Once the personas have ended, Footfall sends only the titles, pages, devices, and severities of the run's findings to the run's model in a single call. The model has no tools. Footfall labels the titles in the prompt as observations.

The model returns groups. A group has a title and a kind: a bug, an accessibility problem, a usability problem, or a likely test artefact. Footfall checks that each finding is in exactly one group. It gives a group the severity of its most severe finding.

A merge that fails leaves the findings ungrouped. The run still finishes. Footfall skips the merge when the run has no findings or a spend ceiling has been reached.

## Spend

A run's cost ceiling is $12 by default. `footfall run --cost-ceiling` changes it for one run. Nothing in the repository under test can raise it. All the runs on the machine also share the day's ceiling of $50. A run that records who started it also counts against that person's daily ceiling. It is $25 unless an admin sets another in [Settings](#settings). The day starts at midnight UTC. When the orchestrator starts, it adds up the day's spend from the charges in the database. The first time one of a person's runs starts after the orchestrator does, it adds up that person's spend for the day from the run database.

The personas' model calls and the merge's count against all three ceilings. Once any of them is reached, no persona starts another turn. Each ends as incomplete. A full run fails at once when the day's ceiling has been reached, or when the ceiling of the person who started it has. Its reason says it never started. A ceiling an admin lowers applies from the person's next run. A run from the command line has no person and counts only against the run's and the day's ceilings. A quick run makes no model call and still goes ahead.

## Results and the run database

The orchestrator keeps each run in a SQLite database. It holds the run, its personas, their steps, the findings and their groups, and the cost of each model call. [Django](https://www.djangoproject.com/) is a Python web framework. Footfall uses its models and migrations. The orchestrator brings the database up to date when it starts. Only the orchestrator opens the file. It has mode 0600. The orchestrator refuses a link, a file of another user, or anything but a regular file at its path.

The web process is a Django application under [Uvicorn](https://www.uvicorn.org/), a Python web server, that [Caddy](https://caddyserver.com/) passes requests to on port 8000. `footfall web` starts it, and only when `FOOTFALL_DOMAIN` and a `FOOTFALL_SECRET_KEY` of at least 50 characters are set. It answers only the domain, and it trusts the forwarded headers because only Caddy can reach it. `footfall web` makes and migrates the web process's own database at `FOOTFALL_WEB_DATABASE` before it serves. That file holds only the web app's tables. It has the same mode and checks as the run database. A request opens the file read and write but never creates it. `/health` answers 200 with `ok` when it can read the database's migrations table. Otherwise it answers 503.

Each run's files go in a folder of their own in the results folder. The folder holds `summary.json`, a folder for each persona, and a `checks` folder. A persona's folder holds `report.json`, `trace.jsonl` with a line for each action, and the screenshots. The `checks` folder holds a folder of the scripted checks' screenshots for each persona. `summary.json` lists how each persona ended, the scripted checks' findings, and what the merge cost.

The table that `footfall run --wait`, `footfall results`, and `footfall test` print has a line for each persona. It has a line for the merge when the merge cost anything. Its total includes the merge's cost.

`footfall results` reads a run back from the database. With `--out` it copies the run's files into a folder in phase 1's layout. The checks' screenshots go in `checks/<persona>/` there. `footfall test` copies them into `footfall-results` in its working folder by default.

With the development stack the host holds them in `/var/lib/footfall`. The database is `footfall.sqlite3` there, the results are in `results`, and the copies from `footfall test` are in `footfall-results`.

## Signing in

Each instance has a GitHub App of its own. The first-run page creates it. People sign in through it. The orchestrator makes every call to GitHub. The web process asks the orchestrator over its socket. It holds no GitHub secret.

The first-run page at `/setup` creates the App and has the deployer install it.

1. The deployer types the setup code that `footfall setup` printed. The web process checks it against the hash in its own database. It asks the orchestrator to record each use and each wrong try in the audit log.
2. The deployer chooses who owns the App: an organisation they name, or their own account.
3. The page posts the App's manifest to GitHub for that owner. The manifest sets the App's description, its permissions, and its addresses on the instance. The deployer creates the App there. GitHub sends the browser back to `/setup/app` with a code.
4. The web process passes the code to the orchestrator. The orchestrator converts it through GitHub's API into the App's id, client id, private key, client secret, and webhook secret. It writes the key and the two secrets to three files in the folder `FOOTFALL_KEYS` names. It records the rest in the run database and the App's creation in the audit log.
5. The web process sends the deployer to install the App. GitHub sends them back to `/setup/installed` with the installation's id. The orchestrator checks that the installation is of this App and on its owner's account before it records it.
6. GitHub's manifest takes no picture. The deployer uploads `docs/design/logo/footfall-icon-campari.png` as the App's logo, under Display information on the App's settings page.

GitHub creates the App before it sends the browser back to `/setup/app`. If step 4 fails, the App stays on GitHub and Footfall cannot use it. The deployer deletes it in the developer settings of its account on GitHub before starting again. The page says so when the orchestrator cannot write the key files or the setup's hour has passed.

`footfall setup` and `footfall setup-code` give no code once the App exists, installed or not. They say where to change the App's addresses on GitHub. Every setup address answers 404 once the App is installed.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/sign-in-dark.svg">
  <img alt="A person signs in from their browser. Caddy passes every request to the web process. The web process keeps a state and a verifier in the person's session. It sends the browser to GitHub with the state and the verifier's challenge. The person signs in on GitHub and allows the App. GitHub sends the browser back to the web process with a code. The web process passes the code and the verifier to the orchestrator over its socket. The orchestrator sends them to GitHub with the client secret and gets a user token. It asks GitHub once who the person is and then drops the token. It checks the person's access with an installation token. It answers the web process with who the person is and whether they may sign in. No token comes back." src="images/diagrams/sign-in-light.svg">
</picture>

*The steps of a sign-in with GitHub.*

A sign-in uses the App's user authorisation with PKCE.

1. The web process keeps a random state and a verifier in the person's session. It sends the browser to GitHub with the state and the verifier's SHA-256 challenge.
2. The person signs in on GitHub and allows the App. GitHub sends the browser back to `/signin/callback` with a code. The web process checks the state. A state works once.
3. The web process passes the code and the verifier to the orchestrator.
4. The orchestrator sends the code, the verifier, and the client secret to GitHub for a user token. It calls `GET /user` once with the token for the person's id and login. It then drops the token.
5. The orchestrator checks the person with an installation token. On an organisation's instance it reads the person's membership and role. An owner of the organisation is an admin. When the instance has a team, only the team's members and the organisation's owners may sign in. On a personal instance only the App's owner may sign in. The orchestrator then lists the installation's repositories and asks for the person's permission on each, eight at once. A sign-in waits a minute at most. With more than about a thousand repositories in the installation, the checks can take longer than that.
6. The orchestrator keeps the result in the run database and records the sign-in or the refusal in the audit log. A refusal also revokes every agent token the person holds and voids every OAuth token made before it. It answers the web process with the person's id and login, whether they may sign in, whether they are an admin, and the reason for a refusal.
7. The web process starts a session of 12 hours. A refused person sees the reason and loses every session they hold. A person who came from the consent page returns to it. That page keeps its own address in the session for the sign-in, which accepts only a path on Footfall of at most 4,096 characters and sends anyone else to `/`.

Footfall knows a person by GitHub's numeric id because a login can change. Each sign-in and each check updates the login. Django keeps the sessions in the web process's own database. A session lasts 12 hours from sign-in and is not extended. Its cookie is `Secure`, `HttpOnly`, and `SameSite=Lax`.

The orchestrator checks each person with an open session, an unexpired agent token, or a use of OAuth in the last 30 days a minute after it starts, every hour from then, and after a change on GitHub, as [Changes on GitHub](#changes-on-github) describes. It first reads the installation with the App's own token. When the account that owns the App has been renamed, the orchestrator saves the new login. It then checks one person at a time. It asks GitHub for the person's login by their id and checks them under that login. A check that GitHub does not answer keeps the last result. A check that refuses someone ends their access, revokes their agent tokens, and voids their OAuth tokens at once. The web process asks the orchestrator about the signed-in person on every page. It ends every session of a person whom the last check refused. When the App is uninstalled or suspended on GitHub, the next check ends everyone's access and revokes every agent token.

The orchestrator holds every GitHub secret and token. The web process holds Django's secret key and keeps the state and the verifier in the person's session.

| Secret | Where it lives |
|---|---|
| The App's private key, client secret, and webhook secret | Three files in the folder `FOOTFALL_KEYS` names, in the orchestrator's container |
| An installation token | The orchestrator's memory, until five minutes before it expires |
| A person's user token | The orchestrator's memory, for one sign-in |
| The state and the verifier | The person's session, until GitHub sends the browser back. A new session that holds only them ends after ten minutes |
| Django's secret key | The web process's environment, from `footfall.env` |

The key folder has mode 0700 and each file mode 0600. Both belong to the orchestrator's user. The orchestrator writes a file through a temporary file and a rename. It refuses a link, or a file or folder that belongs to another user or has another mode. It signs the App's own token with the private key whenever it needs a new installation token.

For the App and sign-in the orchestrator logs the App's slug, its owner's login, each person's login at sign-in, and the installation's id. GitHub sends a code and a state back in an address's query. The web process logs each request's address without its query. When a request fails, Caddy logs its address without the code and the state. Its log drops the webhook's signature. The orchestrator logs each delivery's event and id. It never logs a body or a signature. No process logs a code, a token, or a secret.

The audit log in the run database records each use of the setup code and each wrong try. It records the App's creation, installation, and removal. It records each sign-in, each refusal, each loss of access, and each change of role. It records each client a person approves as `client_approved`. It records each run started from GitHub as `run_started` and each run stopped from its page as `run_stopped`, each with the run's id. It records each change in Settings as `setting_changed` and each replacement of the Anthropic key as `key_changed`. A `key_changed` entry gives the new key's last four characters and never the key. Triggers in the database refuse to change an entry or to delete one less than a year old. The orchestrator deletes the entries older than 366 days when it starts and every hour. The web process can add only the setup code's two events. Admins read the log at `/audit`, 50 entries at a time, newest first.

## The pages

The web process draws each page on the server from Django templates. The content security policy allows no script and no inline style on a page. The web process serves its own stylesheet, the Geist fonts, and the favicon. Browsers keep them for an hour. Two template tags draw the icons and the logo's tile inline from SVG files that the web process holds.

Every page extends one base template. A context processor gives it the theme, the person signed in, the tab the page sits under, and Footfall's release. The view has already asked the orchestrator who the person is. The header uses that answer and asks nothing more. Once someone signs in it shows the tabs. The Runs and Tokens tabs are for everyone. An admin also has tabs for Settings and the audit log. Signing in leads to Runs. An address with no page answers 404 with a page that keeps a signed-in person's header.

The theme toggle is a form that posts to `/theme`. Each press moves to the next of dark, light, and the system's theme. It keeps the choice for a year in the cookie `__Host-footfall-theme`. The cookie is `Secure`, `HttpOnly`, and `SameSite=Lax`. The toggle then sends the browser back to the same page. A page shown in answer to a form leads instead to its tab's page, or to `/` under no tab. So does a page that acted on what GitHub sent. Its address holds GitHub's one-use code, which no page shows. An address that leads off Footfall leads to `/` instead.

The colours come from CSS `light-dark()`, which follows the theme. Chrome and Edge have it from version 123, Firefox from 120, and Safari from 17.5. An older browser draws the pages without colours.

## Changes on GitHub

The App's webhook tells Footfall about a change on GitHub. Footfall checks everyone's access 10 seconds after the delivery, or 5 minutes after its last check began if that is later. The manifest sets its address, `https://<domain>/github/webhook`, and its events. They are `repository`, and for an organisation's instance `organization`, `membership`, `member`, and `team` as well. GitHub also sends `github_app_authorization` to every App.

Caddy passes a delivery to the web process like any other request. It refuses a body over 1 MB with 413. The web process holds no GitHub secret. It answers a delivery 202, 400, 401, 405, 413, or 503.

- 202 once the orchestrator has taken the delivery.
- 400 for a delivery without the event and delivery headers.
- 401 when the signature is wrong.
- 405 for any method but POST.
- 413 when the body is over 40 KiB.
- 503 when the orchestrator does not answer or refuses the delivery. The web process has checked every header's shape by then. A refusal means it failed.

For a body of 40 KiB or less the web process passes the orchestrator the body and the event, delivery, and signature headers through the `deliver` operation. The orchestrator checks the signature in constant time. It takes only a delivery whose signature is right. It remembers the last 1,000 delivery ids and skips one it has seen. It answers the web process at once and then acts on the event.

- `github_app_authorization` with `revoked` refuses the person who revoked it, as a check that refuses them does. Their sessions end and their agent tokens are revoked. Their list of repositories empties. The audit log records that they lost access. A delivery about someone Footfall has never seen does nothing. When ending the person's access fails, the orchestrator writes an ERROR line in its log and forgets the delivery's id. GitHub has seen 202 by then. Sending the same delivery again from the App's page then acts on it.
- `ping` does nothing.
- Every other event asks for a check of everyone with an open session or an unexpired agent token.

One loop in the orchestrator runs every check, the hourly one included. It runs a delivery's check 10 seconds after the latest delivery because GitHub's API can lag behind its own events. A stream of deliveries waits at most 5 minutes for its check, counted from the first delivery still unanswered. No check starts sooner than 5 minutes after the last one began. A stream therefore costs a check every 5 minutes. A check that a delivery asked for first drops the kept installation token. The new token then covers the repositories the installation has now. When that check fails, whether it raises or GitHub does not answer it, the loop tries it again 5 minutes after it began. A failed hourly check waits for the next hour.

GitHub sends a failed delivery again only when someone asks it to on the App's page. The hourly check catches up with it. GitHub's first `ping` can arrive before the orchestrator has the webhook secret. Footfall answers it 401. The orchestrator logs refused deliveries as one line per reason a minute, with a count of those held back. It does the same for a webhook secret it cannot use. The App's page on GitHub lists each delivery with Footfall's answer, and the deployer can send the `ping` again from there.

`footfall doctor` says whether the orchestrator has the webhook secret.

## Settings

Admins change an instance's settings on the page at `/settings`. Nobody else can open it. The page holds the Anthropic key, the default model, the limits on personas, the queue, and spending, how long Footfall keeps a run, the default personas, and the actions for each persona. On an organisation's instance it also holds the team whose members may sign in. It lists each person who may sign in with what they have spent today and this month. The hourly sweep adds the charges of each run it deletes to its person's total for the month. This month's figure is that total plus the charges on the runs still kept. Each person has a daily ceiling there. Each section of the page has its own Save button. Saving one sends only that section's values. The others stay as they are. Blank text clears a value. The page links to the App's settings on GitHub, whose Advanced page lists each webhook delivery and Footfall's answer.

Each value resolves in the same order: the value an admin set in Settings, else its `FOOTFALL_` setting, else its default. The limits on the queue and the day's ceiling apply at once. The queue reconsiders the runs waiting. The day's ceiling covers the runs under way. A person's ceiling applies from the start of their next run and then covers their runs under way. A run's ceiling, the model, the default personas, and the actions for each persona are fixed when the run is queued. The days Footfall keeps a run apply from the next hourly sweep. The team applies from the next check of each person's access. Beside each value the page says its source. The table below gives the `FOOTFALL_` settings and their defaults. They hold until an admin sets a value. Footfall refuses a `FOOTFALL_` setting it cannot use and names it. It also refuses a limit that is set but empty. Set each in the environment of the container that reads it in `compose.yaml`.

Settings asks for the key in a form field. The web process passes it to the orchestrator over the socket as `set_key`. The orchestrator checks that it is 20 to 256 characters from letters, digits, `-`, and `_`. It writes it to the file `anthropic-key` in the folder `FOOTFALL_KEYS` names. The page shows only the key's last four characters afterwards. A run reads the file as it starts. When the file is absent, `ANTHROPIC_API_KEY` in the orchestrator's environment serves. The development stack gets its key that way.

The web process asks the orchestrator for the five operations that serve Settings and the audit log. Each takes the signed-in person's id. The orchestrator checks that the person is an allowed admin before it does anything.

| Operation | What it does |
|---|---|
| `settings` | Answers each value with its source, the key's last four characters, each person's ceiling and spend, and the persona ids |
| `change_settings` | Checks every value the form sends, saves them together or none, and records each change in the audit log |
| `set_key` | Writes the key the form sends and records its last four characters |
| `set_person_ceiling` | Sets or clears one person's daily ceiling and records the change |
| `audit_log` | Answers 50 entries, newest first, or the 50 before an entry's id |

| Setting | Default | What it sets | In Settings |
|---|---|---|---|
| `FOOTFALL_RUN_COST_CEILING_USD` | 12 | A run's cost ceiling in dollars, from 0.01 to 1,000 | Yes |
| `FOOTFALL_DAILY_SPEND_USD` | 50 | The day's ceiling in dollars for all the runs together | Yes |
| `FOOTFALL_MAX_PERSONAS_PER_RUN` | 12 | The most personas a run may have, up to 32 and no more than `FOOTFALL_MAX_PERSONAS_AT_ONCE` | Yes |
| `FOOTFALL_MAX_PERSONAS_AT_ONCE` | 12 | The slots in the queue: the most personas that may run at once | Yes |
| `FOOTFALL_MAX_QUEUED_RUNS` | 20 | The most runs that may wait in the queue | Yes |
| `FOOTFALL_RETENTION_DAYS` | 14 | How many days Footfall keeps a run after it ends | Yes |
| `FOOTFALL_DISK_BUDGET_MIB` | 8192 | The most disk a run may use, in MiB. The runner and the orchestrator both read it | No |
| `FOOTFALL_RUN_LIFETIME_MINUTES` | 90 | How many minutes a run may last | No |
| `FOOTFALL_PROXY_CONNECTIONS_PER_RUN` | 256 | The most connections a run may hold open through the proxy | No |
| `FOOTFALL_DOMAIN` | none | The domain your server answers on. It must resolve to the server itself, not to a CDN or another proxy in front of it, because the proxy refuses every address it resolves to | No |
| `FOOTFALL_SERVER_ADDRESSES` | none | A comma-separated list of your server's own IP addresses, which the proxy refuses | No |
| `FOOTFALL_DATABASE` | `/var/lib/footfall/footfall.sqlite3` | The run database | No |
| `FOOTFALL_WEB_DATABASE` | `/var/lib/footfall/web/footfall-web.sqlite3` | The web process's own database | No |
| `FOOTFALL_KEYS` | `/var/lib/footfall/data/keys` | The orchestrator's folder for the GitHub App's private key, client secret, and webhook secret, and the Anthropic key | No |
| `FOOTFALL_RESULTS` | `/var/lib/footfall/results` | The folder for each run's files | No |
| `FOOTFALL_WORKSPACES` | `/var/lib/footfall/workspaces` | The folder for the copies of the folders under test | No |
| `FOOTFALL_RUNS` | `/var/lib/footfall-runs` | The runner's folder for each run | No |
| `FOOTFALL_ORCHESTRATOR_SOCKET` | `/run/footfall-orchestrator/orchestrator.sock` | The orchestrator's socket | No |
| `FOOTFALL_RUNNER_SOCKET` | `/run/footfall/runner.sock` | The runner's socket | No |
| `FOOTFALL_PROXY_CONTROL` | `/run/footfall-proxy/proxy.sock` | The proxy's control socket | No |
| `FOOTFALL_PROXY_CONTAINER` | `footfall-proxy` | The proxy's container | No |
| `FOOTFALL_ORCHESTRATOR_CONTAINER` | `footfall-orchestrator` | The orchestrator's container | No |
| `FOOTFALL_RUNTIME` | `runsc` | The runtime for the containers under test. `runc` runs them without gVisor | No |

The orchestrator takes each value in Settings from the database and each of the others from its environment. The runner reads the disk budget and the lifetime. The orchestrator reads the disk budget too. The proxy reads its connection cap.

## Agent tokens

Each person makes their own agent tokens on the Tokens page, at `/tokens`. A token's value is `footfall_` followed by 32 random bytes in base64url, 52 characters in all. The web process makes the value and shows it once, in the answer to the form. It sends the orchestrator only the value's SHA-256 digest, as 64 lowercase hexadecimal characters. The value never crosses the socket. The orchestrator keeps the digest in the run database with the token's name, scope, expiry, and allowance. It also keeps the repositories the token is limited to and when the token was last used. Nothing logs a value or a digest.

A token's scope is to start and read runs, or to read runs only. It expires after 30 days, 90 days, or a year, or it never expires. A token with no repositories of its own reaches every repository its person can read. A limited token reaches only those of its repositories that its person can still read. When its person can read none of them, it reaches none. Its allowance is the most a run it starts may cost without the person's approval. The allowance runs from $0 to the cap, in dollars with at most two decimal places. The cap is the highest allowance in Settings, which is the run ceiling until an admin sets one. A blank allowance takes the default allowance in Settings, or the cap when that is lower. A token keeps the allowance it was given. Footfall judges its runs against the lower of that and the cap, and the Tokens page lists the lower. A read-only token has no allowance. The audit log records each token made or revoked.

The web process asks the orchestrator for four operations. The first three take the signed-in person's id. The orchestrator checks that the person is allowed before it does anything. It then acts only on that person's own tokens.

| Operation | What it does |
|---|---|
| `tokens` | Answers the person's unexpired tokens, newest first, with the most and the default for a new token's allowance |
| `make_token` | Checks the form's name, scope, repositories, expiry, and allowance, keeps the token's digest, and records it in the audit log |
| `revoke_token` | Deletes one of the person's own tokens and records it. Another person's token is refused as one that does not exist |
| `agent_token` | Takes a token's digest and answers its person, scope, repositories, and allowance |

`agent_token` gives one refusal for an unknown digest, an expired token, and a token whose person is not allowed. A caller cannot tell whose token it held. `agent_token` records a token's use at most once a minute. The hourly sweep deletes expired tokens without an entry in the audit log.

## The OAuth server

A client that cannot hold an agent token connects with OAuth instead: Claude on the web, or an app on the person's computer. The web process is the authorisation server, built on django-oauth-toolkit 3.4.2. It runs only the authorisation code grant with PKCE and the refresh token grant. Clients are public, so none holds a secret. The orchestrator knows nothing of the protocol. It answers two questions about a person.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/connect-dark.svg">
  <img alt="An agent connects to Footfall with OAuth. In step 1 it calls the MCP endpoint with no token and gets a 401 that names the protected resource document. It reads that document and the authorisation server document. In step 2 it sends the person's browser to the consent page with a PKCE challenge and the resource. The web process sends a person who is not signed in through GitHub, then shows the client's name, where it returns to, and what it asks for. The first time, the orchestrator fetches the client's metadata document. In step 3 the person chooses what the client can do, its repositories, and its allowance, and approves. The web process asks the orchestrator to approve the client. The orchestrator checks the choices, records the approval in the audit log, and answers what it accepted. In step 4 the browser returns to the client with a code that lasts 60 seconds. The client sends the code and its verifier to the token endpoint. The web process asks the orchestrator about the person and answers an access token that lasts an hour and a refresh token. In step 5 the client calls the MCP endpoint with the access token. The web process finds the token's checksum and asks the orchestrator about the person on every call." src="images/diagrams/connect-light.svg">
</picture>

*The steps of a connection with OAuth.*

The web process keeps a user model of its own, `people.Person`, in its own database. It is keyed by the GitHub id, has a login, and has no password. A middleware sets `request.user` from the session. It is lazy, so the orchestrator is asked about the person only when something reads the user. The library's tables of clients, codes, and tokens sit in the same database. The library's own address list is never routed. Footfall routes six addresses and every view behind them is its own: `/oauth/authorize`, `/oauth/token`, `/oauth/revoke`, `/oauth/register`, `/.well-known/oauth-authorization-server`, and `/.well-known/oauth-protected-resource/mcp`. The two documents are small views that say exactly what is served. The library's registration views, introspection, OpenID Connect, and the library's pages for managing clients are not routed. Footfall serves registration from a view of its own.

**The consent page.** The page at `/oauth/authorize` is always shown. It ignores `prompt` and `approval_prompt`, and no client can skip it. A person who is not signed in goes through GitHub and comes back to it. The page shows the client's name, the host it returns to, what it asks for, the repositories the person can read, and an allowance that starts at the instance's default. A client that returns to this computer, which is `localhost`, `127.0.0.1`, or `::1`, is called an app on this computer. A request for the read scope alone is offered only that, with no allowance. Deny is the first button and sends no `allow` field. Approve sends `allow=yes`. Chrome applies a page's `form-action` to the redirect that follows a form, so this page adds the origin of the client's redirect address to its own. No other page does. A request that Footfall cannot return to, because the client or its redirect address is not known, gets a page of fixed words and never goes back to the client. A client that Settings does not allow gets a page that says so.

**What a client may use.** A redirect address must match one the client registered in its scheme, host, port, path, and query. `http` is allowed only for a loopback host, and there the port is ignored on both sides. `localhost` and `127.0.0.1` never stand in for each other. The scopes are `runs` and `read`. A scope Footfall does not know is dropped, and a request left with none gets `runs`. Only the S256 method of PKCE is served. Tokens are issued for `https://<domain>/mcp` alone. A request with no `resource` is for that, and any other value is refused with `invalid_target`. Every response from the authorisation endpoint carries `iss`, the issuer.

**The approval.** When the person approves, the web process asks the orchestrator through `approve_client`. The orchestrator checks the scope, the repositories, and the allowance as it does for a new agent token, records `client_approved` in the audit log, and answers what it accepted. The web process keeps that as the person's approval of the client, one for each person and client. Only then does the library issue the code. A refusal shows the page again with the reason. Deny writes nothing. The latest approval governs every token the client holds.

**The tokens.** A code lasts 60 seconds and works once. An access token lasts an hour. A refresh token rotates each time it is used, lapses after 30 days unused, and revokes every token descended from it when it is used twice. The database keeps only the SHA-256 checksum of a token. The web process never logs a token, a code, or a verifier.

**The person is checked every time.** A code swap, a refresh, and a call to `/mcp` each ask the orchestrator through `oauth_person`. It answers as `person` does, with when the person was last refused and the clients Settings allows. It also records that a client used the person's access, at most once a minute. A person it refuses or does not know loses their OAuth tokens and codes at once and their sessions with them, but their approvals stay. Each refusal, whether by a sign-in, a check, a revocation of the App's authorisation, or the App's removal, voids every OAuth token made before it, even when the person is let back in. They then connect their client again. The hourly check covers anyone who used OAuth in the last 30 days.

**Who started a run.** A run that a client starts keeps the client's name beside the token's, and a start names one or neither. A client with no allowance is judged against $0, as a token is. A client may answer for a run it started, which waits on the client's allowance. A run that an agent token started is approved only on its page, and the orchestrator refuses a client's answer for it.

**How a client connects.** A client names itself in its `client_id`. When that is an `https` address, it is a client ID metadata document. Claude connects this way. The web process stays off the internet, so the library asks a fetcher of Footfall's, which asks the orchestrator through `client_document`. The orchestrator answers a name, the redirect addresses, and how long to keep them, and nothing else. It takes only an `https` address on port 443 with a plain host name and a path, and with no user information, fragment, or dot segment. It resolves the host and refuses it when any address is not public, then connects to the address it checked, with the host for the TLS handshake. It follows no redirect, takes 5 seconds in all, and reads at most 16 KiB of body. The document must be JSON, must name its own address as its `client_id`, and must meet the rules below. Whatever the reason for a refusal, the web process hears one message. At most four fetches run at once, and a host has one lookup at a time, counting one whose fetch has timed out. A fetch past either is refused at once, and the client is not marked for it. After any other failed fetch the library tries that client again only after a minute. Footfall fetches a document only on the consent page, once the person has signed in, and a person's first sights of clients are limited to 10 an hour. The token and revocation endpoints never fetch, so a `client_id` that is not stored is an unknown client there.

A client with no document registers itself by posting JSON to `/oauth/register`. Footfall makes a public client with no secret and no registration access token, and serves none of RFC 7592's management. Each address may register 10 clients an hour, an IPv6 address counted by its /64. No more than 1,000 registered clients that nobody has approved may be under a day old. A registration and a document meet one set of rules: from 1 to 10 redirect addresses with plain host names, the authorisation code grant and perhaps the refresh token grant, and no secret. A client serves the same document to every server. Its document may therefore list grants that Footfall does not serve. Footfall ignores those grants.

**The allowed clients.** Settings may list up to 20 hosts. With none, any client may connect. With some, Footfall accepts only a client that came from a metadata document on a listed host, and registration is closed. The list applies in five places: before a first fetch, on the consent page, at each code swap and refresh, on each call to `/mcp`, and in the orchestrator's fetch. A client connected before the list was set, and not on it, is refused at its next call, swap, or refresh. Its tokens are kept, so clearing the list lets it back.

**Approved clients.** The Tokens page lists the clients a person approved. Each can be revoked there. The orchestrator records `client_revoked`. Then the web process deletes that person's tokens, codes, and approval for the client, and no one else's. Once an hour the web process deletes the registered and fetched clients that nobody has used for 30 days. It also deletes the registered and fetched clients that nobody approved within 24 hours. A client made by hand is never deleted.

## Runs that wait for approval

A full run is estimated at a dollar for each persona, which is each persona's cost ceiling. A quick run uses no model, so its estimate is nothing. A run that a token started waits when its estimate is above the allowance of that token. A run that is estimated at exactly its allowance starts at once. A run started from the Runs page or the command line has no token, so it never waits. The web process sends the token's allowance with the start. The orchestrator judges the run against the lower of that and the highest allowance in Settings, and keeps it in the run. A start that names a token and sends no allowance is judged against $0, so a fault in the web process makes runs wait and never spend.

The orchestrator makes the run in the state `awaiting_approval` and answers at once, with the estimate, the allowance, and the time the run lapses. The queue holds the run aside. Only the person who started a run can approve or drop it. A run that a token started is approved on its page, where the person sees the estimate and what they have spent today. A client that may answer a question can approve too. An admin who did not start the run can stop it.

`approve` and `drop` serve the page and the tools. The queue decides every race between them, a stop, and the lapse. Each takes the run from the queue with one synchronous call, before it changes the run's row. Of several at once, exactly one takes it. The others find it no longer waiting and answer that it is not. An approved run joins the back of the queue without a second check of the queue's limit, because it was counted while it waited. The daily ceilings for the person and for the instance still apply. When one has been reached by then, the approval is recorded and the run fails at once with that ceiling's reason.

A run that nobody approves within a day of being made is cancelled with the reason that nobody approved it. The hourly sweep cancels it, and so does any read of the run after that time, so a page never offers to approve a run that is past it. A declined run is cancelled with the reason that it was declined. The audit log records `run_approved`, `run_declined`, and `run_lapsed`. An answer's entry says where it was given, on the run's page or through a client. A lapse has no person.

## The MCP endpoint

A coding agent reaches Footfall at `https://<domain>/mcp`. A Django view hands each request's headers and body to `stdmcp.answer` and writes back its status, headers, and answer. The view takes only POST. It answers 403 to an `Origin` other than Footfall's own. It answers 413 to a body over 1 MiB and 400 to a body that is not JSON. It reads no cookies and is exempt from the CSRF check. Every answer carries `Cache-Control: no-store`.

`stdmcp` checks the bearer token before it reads the message. A token that starts with `footfall_` goes to the orchestrator as its SHA-256 digest through `agent_token`, and the answer becomes a `Caller`: the person, their login, the token's name, its scope, whether it is limited, and the repositories it reaches. Any other token is an OAuth access token. The web process finds it by its checksum in its own database, which costs one query and no call to the orchestrator for a token it does not know. It refuses a token that has expired, was issued for another resource, or has no approval behind it. It then asks the orchestrator about the person through `oauth_person`. The `Caller` of an OAuth token has the approved client's name, no token name, the approval's scope and allowance, and the repositories the approval lists that the person can still read. [The OAuth server](#the-oauth-server) says how a client gets one. The limiter counts each caller. When the orchestrator does not answer the check, or a poll of a task, the view answers 503 with a JSON-RPC error and `Retry-After: 30`. The synchronous code `stdmcp` runs calls the orchestrator through one helper, `ask`. It waits for 30 seconds at most. `start_run` waits for 90, because it asks GitHub several times. Inside a tool, an orchestrator that does not answer is a tool error. A `start_run` that is not answered tells the agent to call it again with the same `request_key`, since the run may already be queued. Its description tells the agent to send one every time.

Eight plain functions in `footfall/web/tools.py` do the tools' work. They import nothing from `stdmcp`, and `footfall/web/endpoint.py` registers them. Each asks the orchestrator through its socket. A read-only token's `start_run` and `cancel_run` are refused before anything is asked. `footfall/web/run_tasks.py` reports a run as a task. Its id is the run's id.

Three operations serve the tools. `apps` lists the repositories a person can read, at most 100, in alphabetical order. It asks GitHub whether each has a `footfall.toml` on its default branch, with one installation token and eight requests at once. It stops waiting for GitHub's answers after 20 seconds and keeps each answer for 10 minutes. A repository GitHub does not answer in time is listed with no answer. That is not kept. `personas` lists the shipped personas with their goals and devices, the most a run may have, and the default personas. `run_results` gives a run's results.

A token may reach fewer repositories than its person. The operations that name a run, and `apps`, take a `within` field. For a token with no limit it is null. Otherwise it lists the repositories the token reaches. An empty list reaches nothing. The orchestrator answers a run outside `within` as it answers a run that does not exist.

`start_from_github` also takes the personas, the model, the token's name, and a request key. A run keeps the token's name. Its page can then say which token started it after the token is revoked. A second request with the same key from the same person answers the first run and writes no entry in the audit log. It reads GitHub again first. The orchestrator refuses it and names the first run when its arguments differ from the first run's. It does the same when the branch or tag now names another commit. A retry then never starts a second run or answers with a run of code that has since changed. A database constraint catches two requests at once. A key held by a run outside `within` is refused without naming the run.

`stdmcp` reads a task back as soon as `start_run` returns it. The task store remembers a run it was told of for a minute, so that a fault of the orchestrator at that moment still answers a working task. A task's status follows the run's state. A run that is queued, preparing, checking, running, or merging is working. So is a run awaiting approval, with the address of its page in the message, for a token. A caller that may approve is asked instead. Its task is `input_required` with one question, whether to start the run. Yes approves the run, and no drops it. A question that the person dismisses leaves the run waiting. The task is working again. A finished run is completed with its status as the result. A failed run is completed with an error that begins with the note that it is an observation and then gives its reason, cleaned and cut to 2,000 characters. A cancelled run is cancelled, with the reason in its message when the run was declined or nobody approved it. A task lasts as long as the run, which is the instance's retention. Clients poll every 15 seconds.

The endpoint also serves Footfall's three skills through the skills extension. They are the files in `plugins/footfall/skills/`. The image copies them to `/app/plugins/footfall/skills`. The endpoint reads every file once, when `/mcp` first answers. `stdmcp` serves each file with its size and SHA-256 digest. A skill that `stdmcp` refuses makes `/mcp` fail and leaves Footfall's other pages working. The plugin's tests read the skills with the same reader. CI then refuses such a skill before it reaches an image. It also loads the skills in the built footfall image from where the endpoint reads them. The repository is also a Claude Code marketplace, listed in `.claude-plugin/marketplace.json`. Its one plugin, `footfall`, holds the same files.

## Memory and time

A run of twelve personas against [Tiny Tasks](../demo-app/README.md), the demo app, used at most 3,061 MiB of memory. Most of it was the browsers container. These figures are from two runs on a droplet with 4 vCPUs and 8 GB, on 27 November and 2 December 2026. `scripts/measure_memory.py` read each container's peak from its cgroup.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/memory-dark.svg">
  <img alt="A bar chart of two runs of twelve personas on a droplet with 4 vCPUs and 8 GB, on 27 November and 2 December 2026. One browsers container served all twelve personas. It peaked at 1,985 MiB under the 2 GiB limit it had then, and at 2,098 MiB under its limit now of 4 GiB. Each app copy peaked at 47 and then 67 MiB of 512. The orchestrator peaked at 200 and 392 MiB of the 1,024 it now has. The egress proxy peaked at 96 and 110 MiB of 256, and the runner at 96 and 113 of 256. The seed step peaked at 31 and 28 MiB of 512." src="images/diagrams/memory-light.svg">
</picture>

<details>
<summary>The chart's figures</summary>

| Container | 27 November (MiB) | 2 December (MiB) | Limit now (MiB) |
|---|---|---|---|
| Browsers, one for the run | 1,985 | 2,098 | 4,096 |
| Each of 12 app copies | 47 | 67 | 512 |
| Orchestrator | 200 | 392 | 1,024 |
| Egress proxy | 96 | 110 | 256 |
| Runner | 96 | 113 | 256 |
| Seed | 31 | 28 | 512 |

On 27 November the browsers had 2 GiB. The orchestrator, the proxy, and the runner had no limit.

</details>

With the browsers at their 4 GiB limit a run of twelve could use about 5,100 MiB at its busiest moment. That is 2 December's 3,061 MiB less the browsers' sampled 2,083 MiB, plus 4,096 MiB. A droplet with 8 GB holds that.

A run of twelve personas took 2 min 24 s to 2 min 33 s. [docs/measured-runs.md](measured-runs.md) gives every run measured on a droplet.

## Tests

The default suite needs no network and no API key. [`tests/conftest.py`](../tests/conftest.py) blocks every socket connection except to loopback and Unix sockets. A fake model replays scripted replies in Claude's place.

The isolation suite in `tests/isolation/` runs in [`.github/workflows/isolation.yml`](../.github/workflows/isolation.yml) because it needs Docker and gVisor. It starts real containers and checks from inside them that the sandbox holds. Its end-to-end test takes the demo app from `footfall run --wait` to the merged results with a fake model.

## The diagrams

Each diagram's source is in [`docs/diagrams/`](diagrams/). After you change a diagram's source, run `python3 docs/diagrams/build.py`. It writes the light and dark copies in `docs/images/diagrams/`.
