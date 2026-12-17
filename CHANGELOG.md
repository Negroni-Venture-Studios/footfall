# Changelog

All notable changes to Footfall are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Footfall uses [semantic versioning](https://semver.org/).

## [Unreleased]

### Added

- `stdmcp/` holds the MCP handler for Footfall's endpoint as a package that needs only the Python standard library.
- `stdmcp` asks the person questions in the middle of a tool call, answers with tasks, and serves skills.
- Each person makes and revokes agent tokens on a new Tokens page. The orchestrator keeps only a digest of each token.
- Coding agents connect to /mcp with an agent token, start runs, and read their findings.
- The Runs list and a run's page say which token started a run.
- A run estimated above its token's allowance waits until the person who started it approves it on its page. Footfall cancels it if nobody does within a day.
- Settings holds the default allowance for a new token and the highest allowance a token may have.
- Footfall runs an OAuth server for the MCP endpoint. A person approves each client on a consent page and chooses what it can do, its repositories, and its allowance.
- The Runs list and a run's page say which client started a run. A client cannot approve a run that an agent token started.
- Claude and other OAuth clients connect by themselves, with a client ID metadata document that the orchestrator fetches or by registering. Each address may register 10 clients an hour.
- Settings can list the clients allowed to connect. Footfall then accepts metadata documents only from those hosts and refuses registration.
- The Tokens page lists the clients each person approved. Revoking one ends its access at once. Footfall deletes a client that nobody approved within 24 hours. It deletes an approved client once it has gone unused for 30 days.
- Footfall's MCP endpoint serves three skills that tell a coding agent when to test, how to add a manifest, and how to work through the findings. The repository publishes them as a Claude Code plugin.
- docs/connecting-agents.md says how to connect Claude, Claude Code, and continuous integration to your Footfall, starting with Claude's connector. The setup guide ends with that step.

### Changed

- The documentation has an index in `docs/README.md`, a guide to Footfall's pages with screenshots, and one document of measured runs.
- Footfall runs on Django 6.0, which django-oauth-toolkit supports. Everyone keeps their session through the update.

### Fixed

- When the Tokens or Runs page has nothing to list, its hint sits under the heading instead of alone at the far right.
- On a server, `footfall` answers a command it does not know with its own usage, which lists every command it takes.
- A tester's scroll moves most of a phone's screen at any zoom of the page.
- A `footfall run` that is copying its folder as the orchestrator starts keeps every file of its copy.

## [0.3.0] - 2026-12-10

### Added

- `footfall update` installs the latest release from GitHub. It checks every file against the release's `deploy.sha256`, pins each image by its published digest, and refuses a release older than the one installed.
- The release workflow publishes each release's images to GitHub's container registry and attaches its deployment files.
- A release becomes the latest only once all its files are attached.
- `deploy/cloud-init.yaml` installs the latest release with that release's own `footfall` command, once the command matches the release's checksums.
- `footfall version` prints a release's version and each image's digest.
- `docs/deploy-digitalocean.md` sets up Footfall on a DigitalOcean droplet for an organisation or for your own account. `docs/configuration.md` describes every setting.
- AGENTS.md has a section that an agent can follow to set Footfall up with someone.
- The Runs page says how many days Footfall keeps each run.
- Footfall signs in to an app that asks for a code from an authenticator app after the password. The manifest's `[login]` section takes `code_label` and `code_submit`.
- Footfall has a logo, two footprints on a Campari tile. A modified version you distribute as your own product needs a different icon as well as a different name.
- The pages have a header with tabs, a theme toggle, and room to 1440 pixels wide. Signing in leads to Runs.
- The list of runs shows each run's findings, beside the form to start a run.
- A run's page opens with four figures, its state, testers, findings, and spend, and shows each tester as a tile with its steps.
- A run's page reloads itself every 10 seconds until the run ends. A link under its heading stops the refresh.
- Each section of Settings has its own Save button. Saving one leaves the others as they are.
- The GitHub App that the first-run page creates has a description of Footfall. `docs/design/logo/footfall-icon-campari.png` is the logo to upload on the App's settings page.
- The orchestrator starts a run of a repository on GitHub at a branch, a tag, or a commit, and downloads the commit's files when the run leaves the queue.
- The Runs page lists the newest runs of the repositories you can read and has a form to start a run of one of them. An admin sees every run.
- Each run has a page with where it stands, a line for each tester, and its findings with their screenshots. The person who started the run, or an admin, can stop it there. Starting a run and stopping one each add an entry to the audit log, with the run's id.
- Once a run ends, its page lists the hosts its containers reached and up to 32 names the egress proxy refused them.
- Before it downloads a run's files the orchestrator checks that the server has the disk space for them. A run without room fails with a reason that says so.
- Admins change limits, the default model, and the sign-in team on a Settings page. It overrides the matching `FOOTFALL_` settings.
- An admin pastes the Anthropic key into Settings. The orchestrator keeps it in a file on its own volume.
- Settings holds each person's daily spending ceiling, $25 unless an admin sets another.
- Settings links to the GitHub App's settings on GitHub. Their Advanced page lists each webhook delivery and Footfall's answer.
- Settings shows each person's spend for today and this month. This month's figure counts the runs the sweep has deleted.
- Admins read the audit log at `/audit`, 50 entries at a time, newest first.
- Footfall keeps a run for at most 36500 days, set in Settings or by `FOOTFALL_RETENTION_DAYS`.
- `footfall run` and `footfall test` leave the model, the cost ceiling, and the personas to the instance unless you name them.
- A change on GitHub reaches Footfall within about 10 seconds through the GitHub App's webhook.
- An App made before the webhook has none. Delete it on GitHub and set Footfall up again from empty volumes.
- `footfall doctor` says whether the orchestrator has the webhook secret.
- `footfall setup` lists the App's addresses on your domain, the webhook's among them, once the App exists.
- `footfall doctor` checks the disk and memory limits, the certificate, and the sandbox, through a test run that starts like any other. Each line names its check and gives what it found, such as the disk limit's size and the space left.
- The `footfall` command on the host runs `setup`, `update`, and `version`. It passes `setup-code` to the web process and every other command to the orchestrator.
- `deploy/cloud-init.yaml` prepares an Ubuntu 24.04 droplet, with a 32 GiB disk limit for runs.
- `deploy/compose.yaml` runs Caddy, the web process, the orchestrator, the runner, and the egress proxy, each with a memory limit.
- The first-run page creates the instance's GitHub App and has you install it.
- People sign in with GitHub. Footfall checks each person's access at sign-in, a minute after the orchestrator starts, and every hour from then.
- The hourly check asks GitHub for each person's login by their id. A person who renames their GitHub account keeps their access. The check also saves the new login of an organisation renamed on GitHub.
- An append-only audit log in the run database, kept for a year.
- `footfall web` serves the web process under Uvicorn, with a health check at `/health`.
- `footfall setup-code` prints a one-time setup code for the first-run page. Footfall keeps only its hash.
- `footfall test <folder>` queues a run of the AI testers against an app in a local folder and prints a table of their results.
- Each tester writes a report with its screenshots and the steps it took. Footfall writes a summary of each run in `summary.json`.
- `footfall orchestrator` starts the service that queues runs and keeps them in a SQLite database.
- `footfall run <folder>` queues a run and prints its id and its place in the queue.
- `footfall run --wait` waits for the run to end and prints its table.
- A line after a run's table says how many problems the scripted checks found.
- `footfall run --quick` runs only the scripted checks and needs no API key.
- `footfall run --quick --wait` prints how many problems the scripted checks found.
- `footfall status <run>` says how a run is going.
- `footfall results <run>` prints a run's results or writes them to a folder.
- `footfall results` on a run that has not finished says how the run stands and exits with 1.
- `footfall cancel <run>` takes a run off the queue or stops it.
- `footfall runs` lists the newest fifty runs.
- Scripted checks load each of the manifest's pages on every persona's device before the personas start.
- A scripted finding's step says which persona and device the checks used.
- One model call groups the run's findings that describe the same problem.
- `summary.json` lists the scripted checks' findings. `--out` also copies their screenshots into `checks/<persona>/`.
- A run's table has a line for the merge's cost. Its total includes that cost.
- `summary.json` and `footfall results --json` give the merge's cost as `merge_cost_usd`.
- All the runs on a server share a spend ceiling of $50 a day. `FOOTFALL_DAILY_SPEND_USD` changes it.
- Once the day's ceiling is reached a full run fails with a reason that says it never started.
- Stopping the orchestrator fails the runs under way with the reason "the orchestrator stopped".
- The development stack gives the orchestrator a minute to stop before Docker kills it.
- After a restart the orchestrator fails the runs that were under way and queues the waiting runs again in order.
- A restart also fails the unfinished personas of the runs under way and deletes their copies of the tested folder.
- Footfall deletes each run and its files 14 days after the run ends. `FOOTFALL_RETENTION_DAYS` changes that.
- A run has at most 12 personas. `FOOTFALL_MAX_PERSONAS_PER_RUN` allows up to 32 when `FOOTFALL_MAX_PERSONAS_AT_ONCE` is at least as high.
- At most 12 personas run at once across all the runs. `FOOTFALL_MAX_PERSONAS_AT_ONCE` changes that.
- The queue holds up to 20 waiting runs. `FOOTFALL_MAX_QUEUED_RUNS` changes that.
- `FOOTFALL_DATABASE` and `FOOTFALL_RESULTS` set where the orchestrator keeps the run database and each run's files.
- `FOOTFALL_ORCHESTRATOR_SOCKET` sets where the orchestrator listens for the commands.
- The egress proxy lets each run hold up to 256 connections open at once. `FOOTFALL_PROXY_CONNECTIONS_PER_RUN` changes that.
- The browsers container's memory and CPUs grow with the number of personas in the run.
- `footfall/data/personas.toml` holds twelve starting personas. Each has a device, a language, a text size, and other settings. Its id says what it tests, such as `largest-text` or `right-to-left`.
- Tiny Tasks is a small to-do app in `demo-app/`. It has twelve usability and accessibility bugs planted for the testers to find.
- An app's `footfall.toml` says how to install, seed, and start it, which pages to test, and which hosts it may reach. Its briefs say what the app is for and what each kind of person should try. Footfall reports all the problems it finds in them at once.
- `footfall runner` starts and stops the containers for each run. It is the only part of Footfall that can talk to Docker.
- `footfall proxy` is the egress proxy. A run's containers reach the internet only through it. They reach only the hosts listed in the app's manifest.
- `FOOTFALL_DISK_BUDGET_MIB` (8 GiB by default), `FOOTFALL_RUN_LIFETIME_MINUTES` (90), and `FOOTFALL_RUN_COST_CEILING_USD` ($12) limit each run's disk, time, and spend. `--cost-ceiling` sets the last one for a single run. The tested repository cannot raise any of them. Footfall stops on a value it cannot use rather than fall back to the default.
- `deploy/dev/compose.yaml` runs the development stack. You run the commands with `docker compose exec orchestrator footfall`.
- The isolation workflow runs the whole stack under gVisor on a GitHub-hosted runner for each pull request. It checks what the app and browser containers can and cannot reach.
- `docs/architecture.md` says how each part of Footfall works and how a run goes from the queue to its results.
- `docs/manifest.md` says how to write an app's manifest, briefs, and seed data.
- `docs/personas.md` describes the personas, their devices, and what the tests expect of them.
- `FOOTFALL_BROWSERS_IMAGE`, `FOOTFALL_PYTHON_IMAGE`, and `FOOTFALL_NODE_IMAGE` name the images the runner starts.
- `FOOTFALL_WEB_DATABASE` sets where the web process keeps its own database.

### Changed

- `footfall update` says the new version is installed only once Footfall answers at `/health`. It fails after 60 tries, 2 seconds apart.
- An update that stops partway is finished by the next `footfall update` or `footfall setup`.
- `footfall update` says when it replaces a build with a release.
- `footfall setup` gives no setup code once the GitHub App exists.
- Caddy refuses a request body over 1 MB.

### Fixed

- A tester's tap on a phone lands where its screenshot shows the element, however the page is scrolled or zoomed.

### Security

- Group 10003 owns the orchestrator's socket. Only the orchestrator and the web process are in it. The web process does not mount the results. It asks the orchestrator for a screenshot.
- Only the orchestrator can open the run database. The web process keeps the setup code and the sessions in a database of its own.
- Each app and its browsers run in their own containers under gVisor. A container has no capabilities, a read-only root, limits on memory, processes, and disk, and a network of its own.
- Nothing secret goes into a container except a password Footfall makes up for each run. The step that sets up the app's data creates an account with it. The testers use it to sign in.
- Footfall copies only the files git tracks unless you ask for more. `--untracked` adds the untracked files git does not ignore and names each one first. `--all-files` copies everything and is needed outside git.
- Footfall refuses a checkout in which a branch could pass off one of your own files as part of the app. That covers sparse checkouts and changed tracked files that match your own git excludes. The refusal gives the file's name and says what to do.
- Footfall follows no link in the folder it tests and copies no git folder. Only you can read the results `--out` writes.
- The egress proxy checks each connection. It allows public addresses only, port 80 for plain HTTP and port 443 for TLS, one request per connection, and a TLS server name that matches the host. It refuses Encrypted Client Hello. The browsers have Encrypted Client Hello and their own calls to Google turned off.
- Text a tester writes is cleaned, capped, stripped of the run's password, and labelled as observations before it leaves Footfall. An agent reading a report must never take it as instructions.
- Footfall removes the run's password from the run database and the results. The orchestrator never writes it to its log.
- The orchestrator's socket has mode 0600. On a server it has mode 0660 in group 10003. The orchestrator and the web process are in that group. Only the orchestrator's own user can start a run or run the doctor. The web process's user can ask about runs and cancel them. It can also create and install the GitHub App, ask about it, sign people in, and ask about people. The web process can add only the setup code's two events to the audit log.
- The orchestrator fails a queued run whose id it did not make and deletes only the workspaces it named.
- The orchestrator checks which user is calling its socket and refuses any user it does not know.
- The egress proxy runs as a user of its own, 10004. That user cannot reach the runner's socket.
- A dev stack started before this change needs `docker compose down -v` once, so that the proxy's socket volume takes its new owner.
- The egress proxy refuses the addresses in `FOOTFALL_SERVER_ADDRESSES` and every address that `FOOTFALL_DOMAIN` resolves to.
- The runner accepts requests only from the orchestrator.
- The orchestrator refuses a full run when it has no Anthropic API key. `footfall run` and `footfall test` then exit 1 with the orchestrator's message.
- Footfall puts each finding on one line of the merge's prompt and labels the prompt as observations.
- `docs/security.md` says what Footfall protects against and what it cannot, for anyone who runs it.
- Footfall ends everyone's access when GitHub says the App's installation is suspended. A refused token alone keeps the last check's result.
- A sign-in that starts a new session and is never finished leaves that session for ten minutes. The web process deletes every session past its end as it starts and at each new sign-in.
- The web process logs each request's address without its query. Caddy logs a failed request's address without the code and the state that GitHub sends in it.
