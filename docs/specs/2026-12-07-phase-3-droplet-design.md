# Footfall on a droplet: phase 3

Phase 3 lets an organisation or a person run Footfall on a DigitalOcean droplet of their own. This design revises phase 3 of [docs/design.md](../design.md). I decided the questions that change what gets built. The smaller calls made in this design are at the end.

## Summary

Someone creates a droplet from Footfall's `cloud-init` file, points a DNS name at it, and runs `sudo footfall setup`. They open the address and type the one-time code that setup printed. Then they create the instance's own GitHub App for an organisation or a personal account. People sign in with GitHub. Each can start runs of the repositories they can read and see a run's status and findings on its page.

Phase 3 brings Footfall's first release, 0.3.0. I then rebuild Footfall's own droplet twice from the guide. The first time it becomes a personal instance. The second time it becomes Negroni Venture Studios' instance at `footfall.negroniventurestudios.com` and stays that way.

## Why

Footfall is meant to run on each organisation's own server with its own GitHub App and its own Anthropic key. [Snug](https://github.com/Negroni-Venture-Studios/snug) is Negroni Venture Studios' self-hosted data room and already works that way. Its deployment guide is the model for Footfall's. So far Footfall runs only from a command line on a server set up by hand. A stranger can use the first release only if they can follow its guide. In phase 3 I prove the guide by following it twice on a fresh droplet.

## Goals

- Someone with a DigitalOcean account, a domain, and an Anthropic API key can set up Footfall for an organisation or a personal account by following `docs/deploy-digitalocean.md`.
- A signed-in person can start a run of a real repository from a page and read its findings there.
- Footfall asks GitHub who may sign in, who is an admin, and which repositories each person sees.
- Footfall installs published releases. It installs a branch only when the deployer names one.
- Footfall protects the server's own addresses, its sockets, and the host's disk and memory before anything listens on the internet.

## Non-goals

- The MCP endpoint, the OAuth server, and agent tokens. They are phase 4. Agent tokens move there from phase 3 because phase 4 builds the check on each token and the allowance it carries.
- The live device wall and the report. They are phase 5. Until then a run's page is plain.
- A run of Footfall's demo app as a setup step. The deployer follows the guide to write a manifest for one of their own repositories.
- A cheaper access check for an organisation with thousands of repositories.
- Guides for providers other than DigitalOcean.
- Backups. Version 1 has none.

## Anti-goals

- A person's GitHub token kept on the server. Footfall discards each one after a single call for the person's id and login.
- A web process that can start a container or read a key back.
- A way round an app's own sign-in added only for Footfall. Footfall types authenticator codes itself for that reason.
- An update that installs unreleased code or an older release without the deployer asking for it.
- A setup step that shows a credential to an agent helping someone through it.

## Constraints

I checked GitHub's documentation on 7 December 2026. I checked its pages on webhooks on 8 December.

- The [manifest flow](https://docs.github.com/en/apps/sharing-github-apps/registering-a-github-app-from-a-manifest) creates an organisation's App from a form posted to `https://github.com/organizations/<org>/settings/apps/new`. Only an owner of the organisation can complete it. A personal account's App comes from `https://github.com/settings/apps/new`. The form takes a `state` parameter. GitHub returns it.
- GitHub then sends the browser back with a temporary code. Footfall must exchange it within an hour with [`POST /app-manifests/{code}/conversions`](https://docs.github.com/en/rest/apps/apps#create-a-github-app-from-a-manifest). The answer holds the App's id, slug, owner, client id, client secret, webhook secret, and private key.
- A manifest's `hook_attributes` give the App's webhook its address. GitHub makes the webhook secret itself. `default_events` names the App's subscriptions. GitHub sends `installation`, `installation_repositories`, and `github_app_authorization` to every App without a subscription.
- GitHub waits 10 seconds for an answer to a delivery and does not try a failed one again by itself. A delivery that someone sends again by hand keeps its `X-GitHub-Delivery` id. The `X-Hub-Signature-256` header holds `sha256=` and the HMAC-SHA256 of the body, keyed with the webhook secret.
- An App [signs its own tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-json-web-token-jwt-for-a-github-app) with RS256. Each lasts at most 10 minutes. Its issue time should be 60 seconds in the past to allow for clock drift.
- An installation token lasts an hour. A user access token lasts 8 hours.
- GitHub's list of [the permission each endpoint needs](https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps) shows that all of these work with an installation token:
  - `GET /orgs/{org}/memberships/{username}` gives a person's role in an organisation. An owner's role is `admin`. It needs Members, read.
  - `GET /orgs/{org}/teams/{team_slug}/memberships/{username}` says whether a person is on a team. It needs Members, read.
  - `GET /repos/{owner}/{repo}/collaborators/{username}/permission` gives a person's highest permission on a repository. GitHub counts every source, including teams and the organisation's base permission. It needs Metadata, read.
  - `GET /installation/repositories` lists the repositories an installation can read, 100 to a page.
  - `GET /repos/{owner}/{repo}/commits/{ref}`, `GET /repos/{owner}/{repo}/contents/{path}`, and `GET /repos/{owner}/{repo}/tarball/{ref}` need Contents, read. The tarball arrives through a redirect to a short-lived address.

DigitalOcean:

- The metadata service gives a droplet's user data to anything on the droplet. The `cloud-init` file therefore holds no secrets.
- Rebuilding a droplet keeps its address and wipes its disk.

Footfall:

- AGENTS.md's security requirements hold. Phase 3 changes the third and the seventh. The new wording is under [Typing authenticator codes](#typing-authenticator-codes).
- Footfall has four runtime dependencies: `anthropic`, `playwright`, `django`, and `asgiref`. Phase 3 adds two more. They are under [Dependencies](#dependencies).
- A droplet with 4 vCPUs and 8 GB holds one run of 12 personas.

## Approaches considered

I considered three approaches. The first two split phase 3 into seven pull requests and start with the security work. They differ in when Footfall first runs on the droplet.

- **Droplet first (chosen).** A thin Footfall goes on the droplet in the second pull request. It serves only the first-run page. Each later pull request is tried on the droplet once it passes CI. Tests cannot reach the riskiest parts of phase 3: GitHub sending a browser back to a real address, the web server [Caddy](https://caddyserver.com/) getting a certificate, and `cloud-init` installing gVisor and the disk limit on a fresh droplet. This order meets them first. It costs an extra rebuild of the droplet and a restart of its stack for each pull request. For a few weeks a half-built Footfall faces the internet. Only the setup code protects it.
- **Deploy last.** The web process is built and tested locally. The tests stub GitHub. I try it by hand against a development App. The deployment comes together just before the release. The droplet stays untouched until the first pass. Every deployment surprise then turns up during the passes. By then the guide should be finished.
- **One pull request for the whole phase.** Phase 2 had one. Phase 3 covers security, deployment, and a web front end. That is too much for one review.

For the webhook I considered three ways for a delivery to change what Footfall knows.

- **Each delivery asks for the hourly check (chosen).** The check that already runs each hour runs again. That check is the only path. It has already run on the droplet. The check asks GitHub how things stand. A delivery that arrives late, out of order, twice, or never therefore changes nothing.
- **A check for each kind of event.** A change to the repositories checks everyone. Someone leaving the organisation or the team checks that one person. It makes fewer calls when one person leaves. It adds a second kind of check with its own handling of bursts.
- **Act on the delivery's own contents.** Footfall would remove a repository from each person's list without asking GitHub. GitHub does not deliver events in order. A delivery that adds a repository does not say who can read it. That case still needs calls.

## The design

### The services

The compose file runs five services. Caddy and the web process are new. The orchestrator gains the GitHub work and the keys. The egress proxy moves to a user of its own.

| Service | Runs as | Holds | Reaches |
|---|---|---|---|
| Caddy | Caddy's own user | The certificates | The internet on ports 80 and 443, and the web process |
| Web | 10002, a user of its own | Django's secret key | Its own database, and the orchestrator's socket, which also brings it the screenshots |
| Orchestrator | 10001 | The Anthropic key, and the App's private key and client secret | The run database, the results, the runner's socket, GitHub, and Anthropic's API |
| Runner | root, in group 10001 | Docker's socket | Docker and the egress proxy's control socket |
| Egress proxy | 10004, a user of its own | The allow lists | Public addresses on ports 80 and 443 |

Only the orchestrator runs as 10001. Only the orchestrator and the runner are in group 10001. Group 10003 owns the orchestrator's socket. The orchestrator and the web process are both in it. The web process does not mount the results. It asks the orchestrator for a screenshot. Only the orchestrator opens the run database. The web process keeps a database of its own and reaches the orchestrator's data only through the orchestrator's socket. The web process and the egress proxy face hostile input. Neither is in group 10001. Neither could open the runner's socket even with it mounted in their container.

The Anthropic key, the App's private key, and its client secret live on a volume that only the orchestrator mounts. `/opt/footfall/footfall.env` holds the domain, the server's public addresses, and Django's secret key. It belongs to root with mode 0600. Compose passes each service only what it needs from that file. The web process gets the domain and the secret key. The egress proxy gets the domain and the addresses. Caddy gets the domain.

### Setting up an instance

The guide in `docs/deploy-digitalocean.md` covers an organisation and a personal account in the same steps. The two differ only on the first-run page and in who can sign in.

1. **Create the droplet.** The deployer chooses Ubuntu 24.04, 4 vCPUs and 8 GB or more, an SSH key, and IPv6. They paste `deploy/cloud-init.yaml` from its address on GitHub into DigitalOcean's startup script box. The guide says to allow ports 80 and 443 in any DigitalOcean firewall the droplet already has.
2. **Point a DNS name at it.** The name needs an A record and an AAAA record.
3. **Run `sudo footfall setup` in DigitalOcean's console.** Setup asks for the domain and checks that the name points at this droplet. It writes `footfall.env`, starts the stack, and prints a one-time setup code.
4. **Open the address and type the code.** The first-run page creates the GitHub App and has the deployer install it on their repositories.
5. **Add the Anthropic key.** The deployer signs in and pastes the key into Settings.
6. **Add Footfall to one of your repositories.** The guide walks through a `footfall.toml` and a brief, with [Tiny Tasks' manifest](../manifest.md#an-example) as the example. It links to `docs/manifest.md` for the fields. The deployer pushes them and starts a run from the Runs page.

The `cloud-init` file does the rest. It:

- installs Docker from Docker's apt repository;
- installs gVisor from its own apt repository and registers it as the `runsc` runtime;
- allows only ports 22, 80, and 443 through the firewall;
- turns on unattended upgrades;
- adds 2 GiB of swap;
- allows SSH by key only;
- makes the hard disk limit for runs from [issue #4](https://github.com/Negroni-Venture-Studios/footfall/issues/4) (see [Before Footfall listens on the internet](#before-footfall-listens-on-the-internet));
- installs the `footfall` command;
- runs `footfall update` to install the latest release.

The setup code has 12 characters from an alphabet without look-alike characters. It works once within 24 hours and stops working after 10 wrong tries. Footfall keeps only its SHA-256 hash. `footfall setup` gets the code from `footfall setup-code` in the web container. The web process keeps the code's hash in its own database. `footfall setup` prints a new code whenever it runs before the App exists. Once the App exists, running it again changes the domain. The guide then says which of the App's addresses to change on GitHub.

### The footfall command

`/usr/local/bin/footfall` is a shell script. The `cloud-init` file installs it and each update replaces it. It has four commands of its own:

- `setup`, as above.
- `update` installs the latest release from GitHub's latest-release address and never falls back to `main`. It checks every file against the `deploy.sha256` published with the release and each image against its published digest. It refuses a release older than the one installed. It replaces the files as a set, pulls the images by digest, and restarts the stack. With `FOOTFALL_REF` set to a branch and `--build`, it fetches that branch's source and builds its images on the droplet. Pull requests 3 to 7 reach the droplet this way.
- `doctor` checks what the design lists, plus the disk limit and every service's memory limit. It asks the orchestrator to ask the runner for its test containers. They start with the settings in `runner/spec.py` like any other container.
- `version` prints the installed release or the branch and commit. It also prints each image's digest.

`setup-code` goes to the web process's container and runs as the web process's user because the web process keeps the code in its own database. Any other command goes to the orchestrator's container and runs as the orchestrator's user. So `sudo footfall runs` becomes `docker compose exec orchestrator footfall runs`. The documentation then uses one name for every command.

### The release path

A workflow runs when a release is published on GitHub. It builds the four images: `footfall`, `browsers`, `python3.13`, and `node26`. It pushes each to `ghcr.io/negroni-venture-studios/` under the release's version and records its digest. It attaches the deployment files to the release with `deploy.sha256` and a digest file for each image. Snug's image and release-checksums workflows and its update script are the model.

Each image appears in the compose file by its version. `footfall update` pins each one by digest. The runner gets the digests of the browsers and runtime images through its environment. Every container of a run therefore starts from a pinned image.

### The GitHub App

The first-run page creates the instance's GitHub App through the manifest flow. It asks for the setup code and then who will own the App. That is an organisation the deployer names or the deployer's own account. The page posts a manifest with these settings:

- `url`: the instance's address.
- `redirect_url`, `callback_urls`, and `setup_url`: pages on the instance.
- `public`: false.
- `default_permissions`: contents read and metadata read, plus members read for an organisation.
- `hook_attributes`: the instance's `/github/webhook`, active.
- `default_events`: `repository`, plus `organization`, `membership`, `member`, and `team` for an organisation. Those four need the members permission.

The App needs a name that is unique on GitHub. The page suggests one that the deployer can change on GitHub's page.

GitHub sends the browser back with a code. The web process passes the code to the orchestrator over its socket. The orchestrator exchanges it and keeps every credential. The private key, the client secret, and the webhook secret go to files of its own. The App's id, its client id, and its owner go in the run database. The web process then sends the deployer to install the App. GitHub returns the installation's id. The orchestrator checks that the installation is of this App and on its owner's account before it records it. From then on every setup address answers 404.

Each instance has one installation. GitHub tells Footfall when repositories are added to it or removed from it, as [Changes on GitHub](#changes-on-github) describes.

### Signing in and access

A person signs in through the App's user authorisation, with PKCE. The web process passes the code and the verifier to the orchestrator. The orchestrator exchanges them for a user token and calls `GET /user` once for the person's id and login. It then discards the token. No token reaches the web process. Footfall identifies a person by GitHub's numeric id because a login can change.

The orchestrator then checks the person. It makes every check with installation tokens:

- On an organisation's instance it reads the person's role. An owner is an admin. A member may sign in unless an admin has named a team in Settings. Then only the team's members and the organisation's owners may sign in.
- On a personal instance only the App's owner may sign in. That account is the admin.
- It lists the installation's repositories and asks for the person's permission on each. Read or higher means the person can see the repository and start runs of it.

The orchestrator keeps each result in the run database with the time of the check. The web process asks for them over the orchestrator's socket. The orchestrator checks again at each sign-in. It checks everyone with an open session every hour and after each change on GitHub. A check that GitHub does not answer keeps the last result. A person who fails a check loses every session at once. The runs list, a run's page, the screenshots, and the start form show only repositories the person can read. Settings and the audit log are for admins.

The hourly check costs one call for each person on each repository.

Django keeps the sessions in the web process's own database. Their cookie is `Secure`, `HttpOnly`, and `SameSite=Lax`.

### Changes on GitHub

The App's webhook tells Footfall about a change on GitHub within seconds. I added it after trying pull request 3 on the droplet. I cut the installation from 45 repositories to two. The home page listed all 45 until the hourly check ([issue #70](https://github.com/Negroni-Venture-Studios/footfall/issues/70)). The hourly check stays and catches any delivery that fails.

GitHub makes the webhook secret when it creates the App and returns it with the App's other credentials. The orchestrator writes it to a file of its own beside the private key and the client secret. An App made before the webhook has no secret. Footfall refuses every delivery to it. Its hourly check goes on as before.

Caddy passes a delivery to the web process like any other request. The web process holds no GitHub secret. It reads a body of at most 40 KiB and passes the orchestrator the body with three headers: `X-GitHub-Event`, `X-GitHub-Delivery`, and `X-Hub-Signature-256`. The socket takes 64 KiB at most in one request. A body of 40 KiB fits once it is encoded in base64. A larger body gets 413. The hourly check catches up with it.

The orchestrator checks the signature against the secret in constant time and refuses a delivery whose signature is wrong. It remembers the last 1,000 delivery ids and skips one it has seen. It answers at once and acts afterwards:

- `github_app_authorization` with `revoked` refuses the person who revoked it, as a check that refuses them does. Their sessions end and their list of repositories empties. The audit log records that they lost access. They can sign in again. A delivery about someone Footfall has never seen does nothing. When ending the person's access fails, the orchestrator forgets the delivery's id. Sending the same delivery again from the App's page then acts on it.
- `ping` does nothing.
- Every other event asks for a check of everyone with an open session.

One loop in the orchestrator runs every check, the hourly one included. A delivery raises a flag. The loop runs one check for the flag, however many deliveries raised it. It waits 10 seconds after a delivery because GitHub's API can lag behind its own events. A stream of deliveries waits at most 5 minutes for its check, counted from the first delivery still unanswered. It starts a check no sooner than 5 minutes after the last one began. The first change after a quiet spell therefore reaches Footfall in about 10 seconds. A stream of changes costs at most 12 checks an hour on top of the hourly one. A check that a delivery asked for first drops the kept installation token. Its new token then covers the repositories the installation has now. When that check fails, the loop tries it again 5 minutes after it began. A failed hourly check waits for the next hour.

A check asks GitHub how things stand when it runs. The order of the deliveries therefore does not matter. It costs what the hourly check costs: one call for each person on each repository.

The web process answers with one of six statuses:

- 202 once the orchestrator has taken the delivery.
- 400 for a delivery without the event and delivery headers, or one the orchestrator refuses.
- 401 when the signature is wrong.
- 405 for any method but POST.
- 413 when the body is too large.
- 503 when the orchestrator does not answer.

GitHub shows each delivery and its answer on the App's settings page. Footfall logs each delivery's event and id. It never logs the body or the signature. Someone who learned the secret could end a person's sessions or start checks. They could not give anyone access.

`footfall doctor` says whether the orchestrator has the webhook secret. The App's settings page on GitHub lists each delivery with Footfall's answer. The guide sends the deployer there to see the webhook work. When the domain changes, `footfall setup` names the webhook's address among the App's addresses to change on GitHub.

### Settings and the audit log

Settings is a page for admins. It holds:

- the Anthropic key;
- the default model;
- personas per run, personas running at once, and queued runs;
- a run's cost ceiling, the instance's daily ceiling, and each person's daily ceiling;
- the team that may sign in, on an organisation's instance;
- how many days runs are kept;
- the default personas and the ceiling on a persona's actions.

The page shows only the last four characters of the key. Each person's daily ceiling is $25 unless an admin sets another. The page also shows each person's spend for today and for this month.

The hourly sweep deletes a run's charges with the run. Footfall therefore keeps one total for each person and month ([issue #75](https://github.com/Negroni-Venture-Studios/footfall/issues/75)). The sweep adds a run's charges to the totals of the person who started it. Each charge goes into its own month's total. The sweep adds them and deletes the run in one transaction. A person's spend for this month is that month's total plus the charges on the runs still kept. A day's spend needs no total because the sweep keeps every run for at least a day after it ends.

The web process sends the key and each other value to the orchestrator over its socket. The orchestrator writes the key to its own volume with mode 0600. It checks each other value and keeps it in the run database. It reads them as each run starts. A value not set in Settings comes from its `FOOTFALL_` setting or else its default. The runner's run lifetime stays in the runner's own environment. The disk budget is in the runner's environment and the orchestrator's.

Whoever asks, the orchestrator refuses a full run when it has no key ([issue #40](https://github.com/Negroni-Venture-Studios/footfall/issues/40)). In the development stack it reads `ANTHROPIC_API_KEY` when Settings holds no key.

The audit log is a table in the run database that database triggers keep append-only. The web process sends its events to the orchestrator over the socket. It can add entries and never change them. The log records:

- each use of the setup code and each wrong try;
- the App's creation and its installation;
- each sign-in, each refusal, and each change of role that a check finds;
- each change in Settings, with only the last four characters of a key;
- each run started or stopped, and by whom.

Admins read it on a page of its own, newest first. Footfall keeps it for a year.

### Running a repository from GitHub

The Runs page lists the runs of the repositories the person can read and has a form to start one. The form asks for the repository, the ref, the mode, the brief's name, and an optional focus. The ref is a branch, a tag, or a commit. It is the repository's default branch unless the person changes it. The mode is full or quick. The model comes from Settings.

The web process sends the request and the person's id to the orchestrator. The orchestrator checks that the person can still read the repository. It resolves the ref to a commit through `GET /repos/{owner}/{repo}/commits/{ref}`. It reads `footfall.toml` and the brief at that commit through `GET /repos/{owner}/{repo}/contents/{path}` and checks them as it checks a local run's. The app's name and the personas come from the manifest. The orchestrator checks the limits, the day's spend, and the person's spend. It then queues the run and answers with its id. The web process opens the run's page. A run that fails any of these checks never reaches the queue. The form shows the reason.

GitHub serves a fork's commits through its parent repository's API. Footfall accepts a commit given by its SHA only when one of the repository's own branches or tags reaches it. It refuses `refs/pull/` refs outright. Code from a fork therefore cannot arrive through a pull request.

The run's clone step comes when the run leaves the queue. The orchestrator downloads the commit's tarball with an installation token and extracts it into the run's workspace. It stops and fails the run when either the download or the extracted files pass the run's disk budget. It extracts with the `data` filter of Python's `tarfile`. The filter refuses absolute paths, links that leave the folder, and device files. The tarball is the one GitHub builds for that commit. It has no history and no submodules. It leaves out paths that `.gitattributes` marks `export-ignore`. It includes Git LFS content only when the repository's archive settings ask for it. The manifest's documentation says so.

Each run gains its repository, its ref, its commit, and the person who started it. `Run.source` stays for runs started from the command line with a local folder.

### A run's page

The run's page shows its state when loaded and has no JavaScript. Phase 5 replaces it with the device wall and the report.

```
Negroni-Venture-Studios/snug at 3f2a9c1 (main)
Started by octocat at 15:02. Running, 7 of 12 testers done. $0.92 so far.

Testers
  Small phone, French, 200% text, dark     finished, 3 findings
  Laptop, Arabic, light                    step 14
  ...

Findings, most severe first
  Major   Pay button hidden under the keyboard   /checkout   3 testers   [] [] []
  Minor   ...

Hosts
  Host                      What the proxy did
  tile.openstreetmap.org    Reached
  metrics.example.net       Refused
  The code under test chose every name on this list. A refused name may be written to mislead.
```

- The top gives the repository, the commit, the ref, who started the run and when, its state, the testers finished, and the spend so far.
- Each tester has a line with its device, language, text size, theme, state, step, and number of findings.
- The findings are grouped as the merge grouped them, most severe first. Each shows its severity, title, page, the testers who saw it, and thumbnails that open the full screenshots. An HTML `details` element opens each one to every tester's steps and the expected and actual results. The page labels the findings as the testers' observations.
- The hosts come from the egress proxy's record of the hosts each container requested. When the run ends, the orchestrator asks the runner for it.
- The person who started the run, or an admin, can stop it.

### Typing authenticator codes

Some apps ask for a code from an authenticator app after the password. Footfall types the code itself. Each app's sign-in then stays as it is.

The manifest's `[login]` section gains two fields:

| Field | What it says | When left out |
|---|---|---|
| `login.code_label` | The label of the field for the code. Footfall expects a code after the password | No code |
| `login.code_submit` | The text of the button that sends the code | `login.submit` |

For such an app Footfall makes a throwaway authenticator secret for each run alongside the password. It is 20 random bytes in base32. The seed step gets it in its environment as `FOOTFALL_TOTP_SECRET` and sets up the account with it. The orchestrator works out each code by [RFC 6238](https://datatracker.ietf.org/doc/html/rfc6238) with Python's `hmac`: SHA-1, six digits, and 30 seconds. To sign in it fills the username and password and presses the button. It then waits for the code field and types the current code. With fewer than 5 seconds of a code's 30 left, it waits for the next. The browsers see only codes. As with the password, Footfall removes the secret from everything it keeps and prints.

An app may refuse a code it has already accepted. For an app with a code the scripted checks sign in once on their copy and give each device's browser context that session. A persona whose brief starts signed out cannot work out a code. Footfall refuses such a run before it is queued.

AGENTS.md's third and seventh rules become:

> 3. **No secret enters a container.** The one exception is the throwaway account for the app's sign-in: its password and its authenticator secret when the app asks for a code. They go only to the seed step's environment. No API key, GitHub token, or host path enters a container.

> 7. **Never log** API keys, tokens, the throwaway passwords, or authenticator secrets.

### Before Footfall listens on the internet

The first pull request and the second close five issues.

- **The server's own addresses ([#11](https://github.com/Negroni-Venture-Studios/footfall/issues/11)).** `footfall setup` reads the droplet's public addresses from DigitalOcean's metadata service and writes them to `footfall.env`. The egress proxy refuses those addresses and every address to which the domain resolves. It refuses private addresses the same way. A test shows that a manifest listing the instance's own domain is refused.
- **Who calls the orchestrator and the runner ([#10](https://github.com/Negroni-Venture-Studios/footfall/issues/10)).** The orchestrator reads each caller's user id from its socket with `SO_PEERCRED`. The proxy's control socket does the same. The command line runs as the orchestrator's own user. That user may use every operation. The web process's user may use only what the pages need. It cannot start a run from a local folder or read a key. The orchestrator refuses any other caller before it reads the request. The runner makes the same check and accepts only the orchestrator's user. The egress proxy moves to its own user and group. A test checks that the compose file never mounts the runner's socket in the web process or the egress proxy.
- **The key check ([#40](https://github.com/Negroni-Venture-Studios/footfall/issues/40)).** The orchestrator checks for a key in `_check`. `_no_key` leaves `footfall/commands.py`.
- **A hard disk limit ([#4](https://github.com/Negroni-Venture-Studios/footfall/issues/4)).** `cloud-init` makes a 32 GiB file, formats it as ext4, and mounts it at `/var/lib/footfall-runs` at every boot. A run that fills it fills only that filesystem. The runner's budget check stays as a second line. `footfall doctor` reports the limit and the space left.
- **Memory limits ([#13](https://github.com/Negroni-Venture-Studios/footfall/issues/13)).** Every service in the compose file gets one. They start at 1 GiB for the orchestrator, 512 MiB for the web process, and 256 MiB each for the runner, the proxy, and Caddy. Before 0.3.0 I check them with a full run on the droplet. Any limit below twice the service's peak in that run is raised to twice the peak. A test fails if a service has no limit.

### Dependencies

Phase 3 adds two runtime dependencies. I approved both on 7 December 2026. `scripts/check_licences.py` checks their licences when they are added.

- **An ASGI server for the web process.** Django's own server is for development only. Phase 5's server-sent events need an ASGI server. [Uvicorn](https://www.uvicorn.org/) (BSD-3-Clause) runs Django's ASGI application. Snug uses [Gunicorn](https://gunicorn.org/) (MIT). It serves WSGI only.
- **[`cryptography`](https://cryptography.io/)** (Apache-2.0 or BSD-3-Clause) signs the App's tokens with RS256. Python's standard library has no RSA signing. The orchestrator needs no JWT library because it writes the token's JSON itself.

The authenticator codes need only the standard library. AGENTS.md's ninth rule then counts six runtime dependencies.

### The pull requests

Phase 3 lands in thirteen pull requests. Each leaves the suite green, updates the documents it touches, and adds its lines to the changelog.

1. **Security.** Issues #11, #10, and #40, and the egress proxy's own user.
2. **On the droplet.** The production compose file with Caddy and the memory limits, `cloud-init` with the disk limit, and the `footfall` command's `setup`, `doctor`, `version`, and `update --build`. The web process serves a health check and the first-run page. That page accepts the setup code. The droplet is then rebuilt from this branch.
3. **The GitHub App and sign-in.** The manifest flow, the installation, sign-in, the hourly access checks, admins and the team, and the audit log.
4. **Webhooks.** The App's webhook, its secret, the delivery's path from Caddy to the orchestrator, and the checks that deliveries start.
5. **Settings.** The page, the key on the orchestrator's volume, each person's ceiling, and the audit log's page.
6. **Runs from GitHub,** in three pull requests. The first adds the run's new fields, resolving the ref, reading the manifest and brief before the queue, and the tarball. The second adds the start form, the runs list, and the run's page. The third adds the hosts each run reached.
7. **The UI pass,** in three pull requests. The first adds the logo and the mockups. The second adds the header, the footer, and the theme toggle. The third lays out each page.
8. **Authenticator codes.** The manifest fields, the seed step's secret, typing the code, the scripted checks' single sign-in, and the changes to AGENTS.md and `docs/security.md`.
9. **The release.** The release workflow, `footfall update` for releases, `docs/deploy-digitalocean.md`, `docs/configuration.md`, and the setup section of AGENTS.md that an agent can follow.

Pull requests 3 to 8 are each tried on the droplet with `footfall update --build` once they pass CI. The first two for runs from GitHub are tried together after the second. The last two for the UI pass are tried together after the third. After the last I cut 0.3.0.

### The two passes

The passes prove the guide on a fresh droplet. Each one rebuilds Footfall's own droplet from Ubuntu 24.04, which wipes its disk. The droplet keeps its address. `footfall.negroniventurestudios.com` points at it throughout.

1. **A personal instance.** I follow the personal account's path through `docs/deploy-digitalocean.md` exactly as written. The App belongs to my own account. Floodwatch is my flood monitoring dashboard for the River Taw. It gets a manifest and a brief in [its own repository](https://github.com/aallan/floodwatch). I install the App on it and start a run of it from the Runs page. I fix in a pull request every place where the guide is wrong, unclear, or needs knowledge it does not give. Fixes to the code go out as 0.3.1.
2. **Negroni Venture Studios' instance.** I rebuild again and follow the guide on the organisation's path. The App belongs to Negroni Venture Studios and is installed on Snug. Snug's seed step sets up its account with `FOOTFALL_TOTP_SECRET`. That is a change in Snug's repository. I start a run of Snug from the Runs page. The droplet stays as Negroni Venture Studios' instance. I then delete the personal App from my account on GitHub.

Phase 3 is done when I have followed the guide on both passes with nothing from outside it and each run has finished with its findings.

## Changes to docs/design.md

- **Build order:** phase 3 loses agent tokens. It gains the security issues, the plain run page, authenticator codes, the release of 0.3.0, and the two passes. Phase 4 gains agent tokens. The diagram's source in `docs/diagrams/` changes to match and is built again.
- **Accounts and access:** sign-in discards the person's GitHub token. The orchestrator checks access with installation tokens. An organisation's owners may sign in when Settings names a team.
- **The manifest:** the two code fields.
- **Settings:** each person's daily ceiling of $25 and the keys on the orchestrator's own volume.
- **Limits and spend:** each person's total for each month, kept by the sweep.
- **Data and retention:** the monthly totals outlast the runs.
- **Overview and Isolation and security:** the users and groups of the web process and the egress proxy, the orchestrator's checks with GitHub, and the authenticator secret in the seed step.
- **Deployment:** the host command, the release files, the disk limit, the memory limits, and a branch installed only on request.
- **Setup guided by an agent:** the last step becomes a manifest for one of the person's own repositories.
- **Left to the builder:** remove the question of how Footfall asks GitHub which repositories a person can read. This design answers it.
- **Calls made in this design:** the calls below.

## Left to the builder

- The web process's modules, its addresses, and its Django settings.
- Page styling within the branding in the design.
- How long a session lasts.
- The App's suggested name on the first-run page.
- The operations on the orchestrator's socket for the web process.
- How `doctor` asks the runner for its checks.
- How `footfall update --build` fetches a branch's source.
- How Footfall checks that a branch or tag reaches a commit.

## Calls made in this design

- The web process runs as its own user, 10002, with a database of its own. Group 10003 shares the orchestrator's socket. The web process gets the screenshots through it. Only the orchestrator opens the run database.
- The egress proxy runs as its own user, 10004, outside group 10001.
- The keys live on volumes that only their owner mounts.
- The setup code has 12 characters and works once within 24 hours, with 10 tries.
- The host command runs `setup-code` in the web process's container and passes any other command it does not know to the orchestrator's container.
- `footfall update --build` with `FOOTFALL_REF` puts a branch on the droplet while phase 3 is built.
- The App has a webhook. Each delivery asks for the hourly check. That check still runs each hour as well. Access is checked at sign-in too.
- An App made before the webhook is deleted and made again. Footfall has no command that adds a webhook to it.
- An organisation's owners may sign in when Settings names a team.
- Each person's daily ceiling is $25 unless set.
- Footfall keeps one spend total for each person and month. The sweep adds a run's charges to it as it deletes the run.
- Settings values override `FOOTFALL_` settings. The runner's own settings stay in its environment.
- The audit log has a page for admins.
- The orchestrator reads the manifest and the brief through GitHub's contents API before it queues a run.
- A commit given by its SHA is accepted only when a branch or tag of the repository reaches it.
- Footfall fetches a commit as a tarball and extracts it with `tarfile`'s `data` filter. The disk budget caps both the download and the extracted files.
- The run's page needs no JavaScript and shows the hosts the run reached and up to 32 host names the proxy refused it.
- The person who started a run, or an admin, can stop it.
- An app's code is RFC 6238 with SHA-1, six digits, and 30 seconds.
- The scripted checks sign in once when an app asks for a code.
- The disk limit is a 32 GiB ext4 file mounted at `/var/lib/footfall-runs`.
- The starting memory limits are 1 GiB for the orchestrator, 512 MiB for the web process, and 256 MiB each for the others.

I made these two calls on 7 December 2026:

- The orchestrator makes every call to GitHub. The web process asks it over its socket.
- A check that GitHub does not answer keeps the last result. A check that refuses someone ends their sessions at once.
