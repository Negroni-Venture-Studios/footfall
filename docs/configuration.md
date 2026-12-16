# Configuring Footfall

An admin sets Footfall's model, its limits, its spending ceilings, and who may sign in on its Settings page. The `footfall` command writes the rest of a server's configuration into two files for you. Footfall's own defaults cover everything else.

## Where the settings live

On a server everything is in `/opt/footfall`.

- **`footfall.env`** holds `FOOTFALL_DOMAIN`, `FOOTFALL_SERVER_ADDRESSES`, and `FOOTFALL_SECRET_KEY`. `sudo footfall setup` writes it. Setup asks for the domain and reads the droplet's addresses from DigitalOcean. It makes the secret key the first time and keeps it after that. The file belongs to root and has mode 0600. Leave it alone and run `sudo footfall setup` again to change the domain.
- **`version.env`** says what is installed. `sudo footfall update` writes it. For a release it holds `FOOTFALL_VERSION` and four pins: `FOOTFALL_IMAGE_PIN`, `FOOTFALL_BROWSERS_PIN`, `FOOTFALL_PYTHON_PIN`, and `FOOTFALL_NODE_PIN`. Each pin is `@sha256:` and the digest of an image the release published. A build holds `FOOTFALL_VERSION`, `FOOTFALL_REF`, and `FOOTFALL_COMMIT` instead, with no pins. `sudo footfall version` shows what it says.
- **Settings**, at `/settings`, holds everything an admin changes once Footfall is running. Footfall keeps it in the run database. The audit log records each change.
- **The keys** are files in the folder that `FOOTFALL_KEYS` names. An admin pastes the Anthropic key into Settings. The orchestrator writes it to `anthropic-key`. Footfall writes the GitHub App's private key, client secret, and webhook secret itself when setup creates the App.

`compose.yaml` names each service's settings. A line you add to `footfall.env` reaches no service. Each `footfall update` replaces `compose.yaml` with the one it installs.

## Settings

A value set in Settings comes first. Where Settings has none, the orchestrator uses its `FOOTFALL_` setting if its environment has one, and the default otherwise. On a server the orchestrator's environment has none of these. Settings is where you change them.

| Setting | Default | `FOOTFALL_` setting |
|---|---|---|
| Default model | `claude-sonnet-5-5` | |
| Personas in a run | 12, at most 32 | `FOOTFALL_MAX_PERSONAS_PER_RUN` |
| Personas running at once | 12 | `FOOTFALL_MAX_PERSONAS_AT_ONCE` |
| Runs waiting in the queue | 20 | `FOOTFALL_MAX_QUEUED_RUNS` |
| Actions for each persona | 30, at most 200 | |
| Default personas | Every persona | |
| Cost ceiling for a run | $12, from $0.01 to $1,000 | `FOOTFALL_RUN_COST_CEILING_USD` |
| Daily ceiling for this instance | $50 | `FOOTFALL_DAILY_SPEND_USD` |
| Default allowance | $5, from $0 to $1,000 | |
| Highest allowance | The cost ceiling for a run, from $0 to $1,000 | |
| Allowed clients | Any client | |
| Team that may sign in | The whole organisation | |
| Days runs are kept | 14 | `FOOTFALL_RETENTION_DAYS` |

Each person also has a daily ceiling of $25. An admin can give anyone another under People in Settings. [What Footfall protects against](security.md#your-api-key-and-your-spend) says how the three ceilings work together.

## The services' settings

Each of Footfall's services reads its settings from its environment when it starts. It refuses to start on a value it cannot use and names the setting. The first two columns are the defaults Footfall has when a setting is unset.

On a server `compose.yaml` sets the services' settings. Because `footfall update` replaces that file, the runner's and the proxy's own settings keep their defaults there. Those are `FOOTFALL_DISK_BUDGET_MIB`, `FOOTFALL_RUN_LIFETIME_MINUTES`, and `FOOTFALL_PROXY_CONNECTIONS_PER_RUN`.

| Variable | Default | Read by | What it does |
|---|---|---|---|
| `FOOTFALL_ORCHESTRATOR_SOCKET` | `/run/footfall-orchestrator/orchestrator.sock` | orchestrator, web, commands | The Unix socket where the orchestrator answers. Only the orchestrator's user and the web process can use it. |
| `FOOTFALL_RUNNER_SOCKET` | `/run/footfall/runner.sock` | runner, orchestrator | The Unix socket where the runner answers. Only the orchestrator can use it. |
| `FOOTFALL_PROXY_CONTROL` | `/run/footfall-proxy/proxy.sock` | proxy, runner | The Unix socket where the egress proxy takes each run's allowed hosts. |
| `FOOTFALL_WORKSPACES` | `/var/lib/footfall/workspaces` | orchestrator, runner | Where the orchestrator puts each run's copy of the tested folder. |
| `FOOTFALL_RUNS` | `/var/lib/footfall-runs` | runner | Where the runner keeps each run's files. It and every folder above it must be root's and writable by root alone. On a server it is the 32 GiB disk that cloud-init makes. |
| `FOOTFALL_RUNTIME` | `runsc` | runner | `runsc` runs every container under gVisor. `FOOTFALL_RUNTIME=runc` runs them without it, for development on a machine that lacks gVisor, and is never for a server. Footfall warns you while it is set. |
| `FOOTFALL_PROXY_CONTAINER` | `footfall-proxy` | runner, orchestrator | The egress proxy's container, which the runner joins to each run's network. |
| `FOOTFALL_ORCHESTRATOR_CONTAINER` | `footfall-orchestrator` | runner | The orchestrator's container, which the runner joins to each run's network so that it can drive the browsers. |
| `FOOTFALL_DISK_BUDGET_MIB` | `8192` | runner, orchestrator | The most disk one run may use, in MiB, counting every copy of its app. It is also the most a run of a repository on GitHub may download and unpack. |
| `FOOTFALL_RUN_LIFETIME_MINUTES` | `90` | runner | The longest a run may last before the runner stops it. |
| `FOOTFALL_KEYS` | `/var/lib/footfall/data/keys` | orchestrator | The folder that holds the GitHub App's three keys and the Anthropic key. Only the orchestrator reads it. |
| `FOOTFALL_DATABASE` | `/var/lib/footfall/footfall.sqlite3` | orchestrator | The run database, which only the orchestrator opens. On a server it is `/var/lib/footfall/data/footfall.sqlite3`. |
| `FOOTFALL_RESULTS` | `/var/lib/footfall/results` | orchestrator | Where each run's screenshots, reports, and traces go. |
| `FOOTFALL_WEB_DATABASE` | `/var/lib/footfall/web/footfall-web.sqlite3` | web | The web process's own database. `footfall setup-code` writes a code's hash there. |
| `FOOTFALL_PROXY_CONNECTIONS_PER_RUN` | `256` | proxy | The most connections one run may hold open through the egress proxy. The proxy answers the next with a 503. |
| `FOOTFALL_MAX_PERSONAS_PER_RUN` | `12` | orchestrator | Personas in a run, until Settings sets it. |
| `FOOTFALL_MAX_PERSONAS_AT_ONCE` | `12` | orchestrator | Personas running at once across every run, until Settings sets it. A full run takes one for each persona and a quick run takes one. |
| `FOOTFALL_MAX_QUEUED_RUNS` | `20` | orchestrator | Runs waiting in the queue, until Settings sets it. |
| `FOOTFALL_DAILY_SPEND_USD` | `50` | orchestrator | The daily ceiling for the instance in dollars, until Settings sets it. The day starts at midnight UTC. |
| `FOOTFALL_RETENTION_DAYS` | `14` | orchestrator | Days runs are kept after they end, until Settings sets it. |
| `FOOTFALL_RUN_COST_CEILING_USD` | `12` | orchestrator | The cost ceiling for a run in dollars, until Settings sets it. `footfall run --cost-ceiling` sets it for one run. |
| `FOOTFALL_BROWSERS_IMAGE` | `footfall-browsers:dev` | runner | The image for a run's browsers. On a server it is the release's image, pinned by its digest. |
| `FOOTFALL_PYTHON_IMAGE` | `footfall-python3.13:dev` | runner | The image for an app on Python. On a server it is the release's image, pinned by its digest. |
| `FOOTFALL_NODE_IMAGE` | `footfall-node26:dev` | runner | The image for an app on Node. On a server it is the release's image, pinned by its digest. |
| `FOOTFALL_DOMAIN` | none | web, proxy, Caddy | The domain your server answers on. Caddy serves Footfall at it and gets its certificate. The web process will not start without it. The proxy refuses any host that resolves to an address the domain had when the proxy started. |
| `FOOTFALL_SERVER_ADDRESSES` | none | proxy | Your server's own IP addresses, separated by commas. The proxy refuses any host that resolves to one of them. |
| `FOOTFALL_SECRET_KEY` | none | web | Signs the web process's sessions. It needs at least 50 characters with at least five different ones. The web process will not start without it. |

The image settings each take a Docker image reference with an optional `:tag` and an optional `@sha256:` digest. The runner will not start on anything else.

## The footfall command's settings

The `footfall` command on the server reads three settings of its own.

- **`FOOTFALL_REF`** names a branch or tag for `footfall update --build` to build from GitHub. `sudo env FOOTFALL_REF=main footfall update --build` builds `main`. `footfall update` alone installs the latest release and refuses to run while `FOOTFALL_REF` is set.
- **`FOOTFALL_HOME`** is the folder that holds Footfall's files, `/opt/footfall` by default.
- **`FOOTFALL_BIN`** is the folder `footfall update` installs the command into, `/usr/local/bin` by default.

Footfall's tests set `FOOTFALL_HOME` and `FOOTFALL_BIN`. A server leaves them unset.

## What Footfall never logs

Footfall never logs the Anthropic key, the App's keys, the secret key, a GitHub token, or the throwaway password and authenticator secret for an app's sign-in. It never logs a client's metadata document or registration, or an OAuth token, code, or verifier. [What Footfall protects against](security.md) says where each is kept and who can read it.

[Writing a manifest and briefs](manifest.md#signing-in) describes the settings an app's seed step receives.
