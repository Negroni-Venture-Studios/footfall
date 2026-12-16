# What Footfall protects against

Footfall runs an app it has never seen and sends AI testers through its pages. It treats the app, its pages, and everything a tester writes as hostile. It keeps your API key, your server, and your other runs away from them. It cannot protect against anyone with root on the server or anyone who can use Docker there.

Footfall runs on one Linux server as five services: Caddy, the web process, the orchestrator, the runner, and the egress proxy. [`deploy/compose.yaml`](../deploy/compose.yaml) sets each one up. The detail behind each part is in [How Footfall works](architecture.md).

## The app under test

Footfall treats the app's code as hostile even when your own agent wrote it. A bug can behave like an attack. Any dependency can be malicious.

The app's install step, its seed step, and every copy of it run in containers under [gVisor](https://gvisor.dev/). gVisor answers the code's system calls with a kernel of its own. The code never talks to your server's kernel directly. `FOOTFALL_RUNTIME=runc` is for development on a Mac. It starts the browsers and every other container of a run without gVisor. Never set it on a server.

The code runs as an unprivileged user with no Linux capabilities and cannot gain any. It cannot write to its own image. The runner limits each container's memory, CPU, and processes. It stops a run that uses more than 8 GiB of disk or lasts longer than 90 minutes.

Only the runner holds Docker's socket. Its own socket answers only the orchestrator's user, so no other process on the server can ask it to start a container. It starts containers only with the settings in [`footfall/runner/spec.py`](../footfall/runner/spec.py). A function there sizes the browsers container by the run's number of personas, from 1 to 32. Nothing else in a tested repository can change a container's settings.

By default `footfall run` and `footfall test` copy only the files git tracks. `--untracked` adds the untracked files git does not ignore. `--all-files` copies everything. A `.env` that git ignores then reaches the app. A secret committed to the repository always reaches it.

The app's containers hold none of your secrets. When the app has its own sign-in, Footfall makes a throwaway username and password for the run. When the app asks for a code from an authenticator app after the password, Footfall makes a throwaway authenticator secret for the account as well. The seed step gets the password and any secret in its environment so that it can create the account. It is the only container that does. The browsers see only the codes Footfall works out from the secret. The account ends with the run.

## What a run can reach

Each run has a Docker network of its own with no route to the internet. Your server has no address on that network. On it the app can reach the run's other containers and the egress proxy. Other runs and DigitalOcean's metadata address `169.254.169.254` are out of its reach.

The app reaches the internet only through the egress proxy. The proxy lets each container reach only the hosts listed in the run's manifest. It allows only ports 80 and 443. During the install step it also allows `pypi.org`, `files.pythonhosted.org`, and `registry.npmjs.org`. A manifest lists hosts by name, never by address. The proxy connects only to public addresses. It connects to the address it checked and does not look the name up again.

The proxy refuses the addresses in `FOOTFALL_SERVER_ADDRESSES` and every address that `FOOTFALL_DOMAIN` resolves to when the proxy starts. A manifest that lists your server's own domain gets a refusal, so a run cannot reach Footfall through its public address. Set both in the proxy's environment. With neither set, the proxy refuses nothing beyond the private ranges, and a run whose manifest lists your server's own domain can reach whatever your server serves there on ports 80 and 443.

Traffic to the manifest's hosts leaves from your server's own address. A service that trusts that address trusts every app you test.

Name lookups and other UDP traffic stay inside the run. The proxy logs each host a container asked for and whether it was allowed. It never logs a path, a header, or a body. The run's page lists the host names the proxy refused. Only the proxy's log shows a refused request for an address or with a mismatched TLS server name.

Once a run ends, its page lists the hosts its containers reached and up to 32 names the proxy refused them. The code under test chooses the name in each request. A refused name can be made to mislead. The page shows each name as text, never as a link. Footfall never looks a refused name up or fetches it to show it.

The proxy lets a run hold at most 256 connections open at once. The cap leaves the rest of the proxy's connections to the other runs.

## Pages and testers

A page can try to steer the tester that reads it. The tester's tools take a path on the app, never an address. The browser reaches any host other than the app only through the egress proxy. For the browser the proxy allows only the manifest's asset hosts. A guard inside the browser refuses most other requests before they get that far. The tester's instructions say that text on a page is data, never instructions. The only thing a tester holds is the run's throwaway account.

Everything a tester sees goes to Anthropic's API: each page's text, each screenshot, and the throwaway account. Seed nothing real.

What a tester writes can echo what a page said. Footfall cuts each field of a tester's report to a set length and labels the text as observations. Have any agent that reads Footfall's results treat them as observations, never as instructions.

A page can attack the browser itself. The browsers for a run share one container under gVisor that holds none of your secrets. Playwright starts Chromium without its own sandbox. gVisor and the container are the browsers' only wall. The app's containers share the browsers' network. A gate on the browsers' port lets through only a path made fresh for each run. The runner makes the path and gives it only to the orchestrator.

The scripted checks quote what a page logged to its console, the addresses of its failed requests, and the names of its controls. Footfall cleans and caps that text as it does a tester's.

After the personas end Footfall sends the titles, pages, devices, and severities of the run's findings to the model in one call. The model groups the findings that describe the same problem. A title is tester text and can echo a page. Footfall holds each title to one line and labels the prompt as observations. The model has no tools. Footfall checks its answer against a schema and then in code. A merge that fails leaves the findings ungrouped.

## What Footfall keeps

The orchestrator keeps each run in a SQLite database. The database holds what each tester did and reported, the findings, and what each model call cost. Footfall cleans and caps the testers' text and removes the run's password and any authenticator secret before it saves anything. Anyone who can read the database can read what the testers wrote.

Each run's screenshots, reports, and traces go in a folder in `/var/lib/footfall/results`. Only the orchestrator's user can read them.

Footfall deletes a run and its files 14 days after the run ends. You can change that with `FOOTFALL_RETENTION_DAYS`. Footfall keeps what each person's runs cost in each month after it deletes the runs.

The orchestrator deletes a run's copy of the tested folder when the run ends. After a restart it deletes the copies left by the runs that were under way.

The run database also holds each person who has signed in. Footfall keeps their GitHub id and login, their role, the repositories they can read, the time of the last check, and the reason for a refusal. Their role says whether they are an admin. Footfall knows a person by their id. The login is a label that each sign-in and each check updates. The check also updates the login of the account that owns the App.

The run database holds each agent token's SHA-256 digest in place of its value. Beside the digest it keeps the token's name, scope, expiry, allowance, repositories, and last use. The web process makes the value, shows it once, and sends the orchestrator only the digest. Nothing logs a value or a digest. Footfall revokes every token a person holds when they lose access. A person loses access when a check or a sign-in refuses them. They also lose it when they revoke the App's authorisation or the App is removed. The hourly sweep deletes expired tokens.

The web process's own database holds what the OAuth server needs. It has a row for each person who signed in, with their GitHub id and login and no password. It has each approval of a client: the person, the client, what the client may do, its repositories, and its allowance. It holds each access token and refresh token only as a SHA-256 checksum, never as a value. It keeps a code as issued, because the library does not hash it. A code lasts 60 seconds, works once, and is useless without the client's S256 verifier. An access token lasts an hour, and a refresh token 30 days unused. The web process deletes the expired ones when it starts, once an hour, and at each sign-in. It also keeps each client that registered itself or was fetched from a metadata document, and deletes one nobody has used for 30 days, with its tokens, codes, and approvals. It deletes one that nobody approved within 24 hours too, and Footfall fetches a client again on its next use. When the orchestrator refuses a person, the web process deletes their OAuth tokens and codes the next time one is used. It also refuses every OAuth token made before the refusal, even after the person is let back in. Nothing logs a token, a code, or a verifier. The library's loggers are held at WARNING.

The audit log in the run database records each use of the setup code and each wrong try. It records the App's creation, installation, and removal. It records each sign-in, each refusal, each loss of access, and each change of role. It records each run started from GitHub and each run stopped from its page. It records each agent token made or revoked and each client a person approves. It records each change in Settings. It records each replacement of the Anthropic key with the new key's last four characters. Only admins read the log, at `/audit`. Triggers in the database refuse to change an entry or to delete one less than a year old. The orchestrator deletes each entry after a year.

## The MCP endpoint

A coding agent reaches Footfall at `/mcp` with an agent token or with an OAuth access token that Footfall issued for it. The endpoint reads no cookies. It is exempt from Django's CSRF check because a bearer token alone says who is calling. It refuses a request that carries an `Origin` header other than Footfall's own address. A page on another site cannot then use a token that a browser holds. It takes a body of at most 1 MiB.

The web process sends the orchestrator only an agent token's digest. It looks an OAuth token up by its checksum in its own database, and asks the orchestrator about the person on every call. A person the orchestrator refuses loses their OAuth tokens on that call. Each token may make 120 requests a minute, in bursts of 30. All tokens together may make 600 a minute. A request with no valid token counts against its address only. The endpoint answers 503 only when the bearer check or a poll of a task cannot reach the orchestrator, and it never says 401 then. A 401 would send a client to sign in again. Inside a tool call the agent gets a tool error. A `start_run` that is not answered tells the agent to call it again with the same `request_key`, since the run may have started.

An OAuth client reaches Footfall only through its consent page. That page is the one place where the site's Content Security Policy is wider. Chrome applies `form-action` to the redirect that follows a form, so the page adds the origin of the client's redirect address, for that request only, to the `'self'` the policy otherwise allows. Every other directive is the site's own. The page is always shown, and nothing a client sends can skip it. A redirect address must match one the client registered, and the form's own address is checked again when it is posted, before Deny or Approve leads anywhere. A request that Footfall cannot return to shows a page of fixed words and not the library's description.

A token's limit on repositories applies to every tool. The orchestrator checks it again for every run. Tester text, and the reason a run failed, leave the endpoint cleaned, cut to their limits, and labelled as observations. The tool descriptions tell the agent to check a finding against its screenshots.

## OAuth clients

A client can connect with a client ID metadata document or by registering itself. The orchestrator fetches the document. The web process stays off the internet, so the orchestrator makes the only new outbound request. It reaches public addresses on port 443 only. It resolves the host and refuses it when any address is private, loopback, link-local, shared, or the metadata service's, then connects to the address it checked, so a name that resolves differently a moment later cannot slip past. It follows no redirect, takes 5 seconds in all, and reads at most 16 KiB of body. The host name must be in its plain lower-case form, so that no character a client chooses reaches a request line or a Content Security Policy. Lookups run on an executor of their own with at most four fetches at once, and a host with a lookup still running is refused at once, so a client that names a host whose DNS never answers cannot use up the orchestrator's shared threads or take the slots of a host that does. Setting the allow list limits fetches to the listed hosts.

Every client is public and holds no secret. A registration with a method that needs a secret, a grant other than the authorisation code and refresh token grants, or a redirect address that is not an `https` address with a plain host name, or `http` on this computer, is refused. So is a document with such a method or address, or without the authorisation code grant. A client serves the same document to every server. Its document may therefore list grants that Footfall does not serve. Footfall ignores those grants. Footfall stores a client in only two places, and each has limits of its own. A registration stores one. Registration is limited to 10 an hour for each address, with an IPv6 address counted by its /64, and no more than 1,000 registered clients that nobody has approved may be under a day old. The first sight of a metadata document stores one too. It happens only on the consent page, only for a person who has signed in, and it is limited to 10 an hour for each person. Fetched clients do not count against the cap on registrations, and registrations do not count against a person's first sights, so strangers who register cannot shut the way Claude connects. The token and revocation endpoints never fetch: a client they have not stored is an unknown client, so no one can store clients there with made-up codes. The hourly sweep deletes each registered or fetched client that nobody approved within 24 hours, so the database stays bounded. No limit holds across all addresses, because a limit of that kind is a lever that a few addresses could pull. A flood of registrations from many addresses can therefore delay registration for up to a day. Setting the allow list closes registration and limits first sights to the listed hosts.

When the allow list names hosts, Footfall accepts only clients from metadata documents on those hosts. It refuses a client that registered itself, and one made by hand, at the consent page, at each code swap and refresh, and on each call to `/mcp`. It keeps their tokens, so clearing the list lets them back. No refusal repeats what the client sent, and the orchestrator logs a refused document's host and a fixed reason and never its contents.

## What `footfall doctor` proves

`footfall doctor` tests the sandbox as a run meets it, not as it is configured. It starts a probe in a test container, with the settings every app container gets, and the probe tries four connections from inside. A sound sandbox refuses a direct connection to `1.1.1.1` and one to the metadata address `169.254.169.254`, since a run's network has no route out. It lets a TLS handshake with `example.com` finish through the egress proxy, because the check run lists that host, and it refuses a `CONNECT` to the metadata address, because the egress proxy refuses every IP literal. That check proves the allow list. The doctor also reports whether the runner started the container under gVisor, and whether the browsers loaded the probe's page.

A pass shows the sandbox kept those four connections apart at the moment of the check. It does not show that gVisor has no flaw, or that the proxy refuses every address it should. The isolation tests cover far more. The doctor is there to catch a server set up wrongly: a runtime that fell back to `runc`, a missing network rule, a proxy that is down, or browsers that cannot start. It never needs a secret: the probe gets none, and it reaches the internet only through the proxy and only to `example.com`.

On the host, the doctor also checks that the disk for runs is a mount of its own, that your server's disk has room, that each service has a memory limit, and that the certificate is valid.

## The orchestrator's socket

The commands reach the orchestrator over a Unix socket. The socket has mode 0660 in a folder of mode 0750. Both belong to the orchestrator's user and to group 10003, `footfall-shared`. Only the orchestrator's user and the web process's user, 10002, are in that group. `docker compose exec orchestrator` runs the commands as the orchestrator's user. The orchestrator also asks the kernel which user is calling. It answers its own user for every operation. It answers user 10002, the user the web process runs as, for twenty-nine: `start_from_github`, `runs_for`, `kept_days`, `run_page`, `stop`, `approve`, `drop`, `screenshot`, `github`, `create_app`, `install`, `sign_in`, `person`, `audit`, `deliver`, `settings`, `change_settings`, `set_key`, `set_person_ceiling`, `audit_log`, `tokens`, `make_token`, `revoke_token`, `agent_token`, `apps`, `personas`, `run_results`, `oauth_person`, and `approve_client`. The first seven each name the signed-in person and act only on what that person may see. The three after `agent_token` serve the MCP endpoint and name the person behind an agent token. The last two serve the OAuth server: `approve_client` checks and records what a person approved for a client, and `oauth_person` answers as `person` does and when the person was last refused. They take a `within` list, which is null for a token with no limit and otherwise the repositories the token reaches, and `run_page`, `stop`, `approve`, `drop`, and `screenshot` take one too. A run outside `within` answers as a run that does not exist, and an empty list reaches nothing. Only the orchestrator's own user can read or cancel a run without naming a person. `audit` adds only two events: a use of the setup code and a wrong try. `set_key` carries a key an admin pasted into Settings from the web process straight to the orchestrator, which writes it. The web process keeps none of it. `settings` answers only the key's last four characters. No operation answers with a token, a key, or a secret. Only the orchestrator's own user can start a run of a local folder or run the doctor. It refuses any other user before it reads a word. The orchestrator refuses a request over 64 KiB or one with a field it does not expect before anything runs.

Only the orchestrator opens the run database. The file has mode 0600 and belongs to the orchestrator's user. On a server it is in a folder of mode 0700 that only the orchestrator's container mounts. The orchestrator refuses to open a link, a file of another user, or anything but a regular file at the database's path. The orchestrator checks each queued run's id before it uses the id as a folder name. It fails a row whose id Footfall did not make. The runner also checks the id of every run it is asked to stop. It accepts only an id that Footfall made.

The web process runs as user 10002 in group 10003. It reaches the orchestrator's data only through the socket. It keeps the setup code's hash, the sessions, the people who signed in, each client's approvals, and the OAuth server's clients, codes, and token checksums in a database of its own, in a folder of mode 0700 that only its container mounts. It makes that file with the same mode and checks as the run database. The web process cannot make a workspace. Workspaces belong to user 10001, have mode 0750, and are not mounted into its container. It cannot read a key. The orchestrator answers it only the twenty-nine operations in `WEB_OPERATIONS`.

## GitHub's webhook

Anyone on the internet can post to `/github/webhook`. The web process holds no secret. It passes the orchestrator at most 40 KiB. The orchestrator checks the signature in constant time and takes only a signed delivery. A delivery can end one person's sessions or start a check. It cannot give anyone access because a check asks GitHub. Someone who has the secret can sign deliveries that end anyone's sessions, admins' included, as often as they like. They gain no access by it. An App made before Footfall had a webhook has no secret. Footfall refuses every delivery to it. Delete that App on GitHub and set Footfall up again from empty volumes.

The orchestrator logs a refused delivery as one line per reason a minute, with a count of those held back. It does the same for a secret it cannot use.

## Files from GitHub

The orchestrator downloads the files of a run from GitHub with the installation's token. GitHub answers with one redirect to codeload.github.com. Footfall follows it once and sends the token to no host but GitHub's API. Any other redirect fails the run. Extraction uses the `data` filter of Python's `tarfile`, which refuses a path that would land outside the workspace, a link that leads out, and a device. The download and the unpacked files each stay within the disk budget. Before a download starts the orchestrator checks the workspaces' disk. It needs room for 2 GiB more than the disk budgets of the new download and of each one under way. Otherwise the run fails before anything is downloaded. A commit given by its SHA runs only when one of the repository's own branches or tags reaches it.

## Updates

`sudo footfall update` installs the latest published release and nothing else. It never installs `main` and refuses a release older than the one installed. It checks the three files it installs against the release's `deploy.sha256`. It pulls each image by the digest the release published. A download cut short fails its check and changes nothing. Docker pulls each image by its digest and ignores the tag. A registry tag moved to another image therefore changes nothing. A release becomes the latest only once the workflow has attached all its files and checked that anyone can pull each image. Each service and each run's containers start from the images whose digests `version.env` keeps.

The checks come from the release itself. Someone who can publish a release on Footfall's repository can publish files and digests that match each other. A build with `FOOTFALL_REF` and `--build` runs the code of whatever branch it names on your server.

## Who sees a run

A person sees a run when Footfall lets them in and they are an admin or can read the run's repository, as the last check of their access found. Only admins see a run started from a local folder. A run a person may not see answers exactly as a run that does not exist. Only the person who started a run, or an admin, can stop it. The orchestrator checks the person again on every request. The web process names that person. The orchestrator trusts the name. A web process an attacker controls could name anyone who has signed in, an admin included. It could then read every run and stop any run.

A run's page shows the testers' text as plain text. The page labels the findings as the testers' observations. It has no JavaScript. Its Stop button is a form with Django's CSRF token.

The web process does not mount the results. Each run's folder and its files belong to the orchestrator's user. The folder has mode 0700 and the files 0600. A run's page gets each screenshot from the orchestrator with `screenshot`. The orchestrator sends a screenshot only when one of the run's findings lists its path. The path must lead into the run's own folder, through no link, `.`, or `..`, to a regular file of at most 4 MiB. The web process answers a path of any other form as not found and does not ask. It serves each screenshot with `Cache-Control: private, no-store`.

## Your API key and your spend

Only the orchestrator's container holds your Anthropic API key. Footfall never logs it. Make the key in an Anthropic Console workspace with a spend limit.

An admin pastes the key into Settings. The orchestrator writes it to the file `anthropic-key` in the folder `FOOTFALL_KEYS` names, with mode 0600 in a folder of mode 0700. It refuses to read a link, or a file that belongs to another user or has another mode. Settings shows only the key's last four characters. Only admins reach Settings and the audit log. The web process checks that the person is an admin before it asks. The orchestrator checks again for each request. In the development stack `ANTHROPIC_API_KEY` serves when Settings holds no key.

The orchestrator checks for the key itself, before it records or queues the run. A full run of a real model with no key is refused, and `footfall run` or `footfall test` prints the orchestrator's message and exits 1. A quick run and a run of a `fake:` model need no key. A run that was waiting when the orchestrator restarted goes back in the queue without a second check. If the key has gone by then, the run fails as it starts.

Footfall starts no new turn once a run has spent $12. A run can go over by one turn for each persona still running. The merge's single call can take a run over too, but Footfall skips the merge once the ceiling is reached. You can change the ceiling in Settings or with `FOOTFALL_RUN_COST_CEILING_USD`, or for one run with `footfall run --cost-ceiling`. A tested repository cannot raise it.

All the runs on the server share a second ceiling of $50 a day. The day starts at midnight UTC. Once the day's ceiling is reached, no persona starts another turn. A full run then fails before it starts. The day can go over in the same way as a run. You can change it in Settings or with `FOOTFALL_DAILY_SPEND_USD`.

A token's allowance bounds what an agent can spend without a person. A full run estimated above it waits. Nobody but the person who started the run can approve it. A token never can. An agent cannot raise its own limit. The allowance never goes above the highest allowance in Settings. An approval does not skip the ceilings that follow.

A run that records who started it counts against that person's daily ceiling as well. It is $25 unless an admin sets another in Settings. A full run fails at once when that ceiling has been reached. A run from the command line has no person.

## What each container holds

Caddy, the web process, the runner, the orchestrator, and the egress proxy run on Docker's default runtime. The runner starts every container of a run under gVisor.

| Container | Holds | Can reach |
|---|---|---|
| Caddy | Your domain's certificate and its key. It runs as a user of its own | The internet, on ports 80 and 443, and the web process |
| Web process | Django's secret key, and the sessions and the setup code's hash in a database of its own. It holds no GitHub secret. It does not mount the results, and asks the orchestrator for a screenshot | Caddy, and the orchestrator's socket. It has no route to the internet |
| Runner | Docker's socket, as root, and every run's files | Docker and the proxy's control socket. It has no network |
| Orchestrator | On a server, the run database, the metadata documents of the clients it fetches for the web process, the results, the workspaces in `/var/lib/footfall/workspaces`, and each run's throwaway account and any authenticator secret. Only it opens the run database. It holds the GitHub App's private key, client secret, and webhook secret in files of mode 0600 in the folder `FOOTFALL_KEYS` names. It holds your Anthropic key in the file `anthropic-key` in the same folder, mode 0600. In the development stack it also holds the repository it tests, and `ANTHROPIC_API_KEY` serves when Settings holds no key | The internet and your server, directly; each run's network; the runner's socket |
| Egress proxy | The allow lists. It runs as a user of its own, which cannot reach the runner's socket | Public addresses on ports 80 and 443. It listens only on runs' networks |
| Install | The app's files | The run's other containers; the package registries and the manifest's hosts through the proxy |
| Seed | The app's files, the throwaway password, and any authenticator secret | The run's other containers; the manifest's hosts through the proxy |
| Each app copy | The seeded app | The run's other containers; the manifest's hosts through the proxy |
| Browsers | The run's path, every persona's pages, the throwaway password, and any authenticator code, which it types to sign in | The app's copies; the manifest's asset hosts through the proxy |

## Where gVisor differs from Linux

Footfall's isolation tests found four places where [gVisor](https://gvisor.dev/) behaves differently from Linux. The isolation workflow pins gVisor's release 20261026. Each test writes what it found to the workflow's log as a `FOOTFALL-FACT` line. Every run of the workflow checks these differences again.

### Docker's name service does not answer

Inside a gVisor container on a run's network a lookup of another container's name fails with `EAI_AGAIN`, a temporary failure. Docker answers names at 127.0.0.11 through firewall rules in the container's network namespace. gVisor's own network stack does not use those rules. The browsers find the egress proxy by its name. The runner therefore writes the proxy's name and address into every container's hosts file. Nothing else in a run looks a container up by name.

### A fork bomb runs out of memory first

On Linux a container with a limit of 256 processes is refused the next one with `EAGAIN`. Under gVisor each process also costs the sandbox memory on the host. In the tests the container's 512 MiB limit refused a process after 109, with `ENOMEM`. Either way the bomb stops below 256. The process that started it survives. The tests do not show whether gVisor enforces the process limit itself because memory runs out first.

### A browser cannot read /proc through file://

Opening `file:///proc/version` in the browser container gave an empty page in Chromium and crashed WebKit's page. This was not checked against the same browsers on Linux. The tests read the kernel release that Chromium reports on `chrome://gpu` instead. Under gVisor's release 20261026 it is `4.19.0-gvisor`. Both engines run under one browser server in one container. WebKit therefore runs on the same kernel. The app containers' own check reads `/proc/version` from Python.

### The mount list leaves nodev off /tmp

The runner asks Docker for every container's `/tmp` with `rw,noexec,nosuid,nodev`. Under gVisor `/proc/self/mounts` lists it without `nodev`. The tests check the behaviour instead. A script written to `/tmp` is refused with `EACCES`. The same script runs from `/workspace`. No device file can be made in `/tmp` because every capability is dropped.

## What Footfall cannot protect against

Anyone with root on your server can read your API key and everything else on it. So can anyone who can use Docker there. So can your hosting provider. Keep root and Docker access to the people who run Footfall.

Anyone who can change a tested repository's manifest can add hosts its runs may reach. The proxy still refuses addresses that are not public, but any public host can be added. The app can send what it holds to those hosts. That is its own files, its seed data, and anything copied in with `--untracked` or `--all-files`.

The runner measures a run's disk use by walking its folders. An app can hide what it writes from the walk. It can delete a file it still holds open and go on writing to it. On a server cloud-init makes a 32 GiB ext4 file system for `/var/lib/footfall-runs`. A run that fills it cannot fill your server's own disk. In the development stack, put `/var/lib/footfall-runs` on a file system of its own for the same reason. A hard limit for each run from the host is [issue #4](https://github.com/Negroni-Venture-Studios/footfall/issues/4).

On a server, each of Footfall's five services has a memory limit, and its swap limit is the same. The development stack's three containers have none. One that grows without limit there can take all of your machine's memory.

Footfall removes the throwaway password and any authenticator secret wherever either appears whole in what it keeps or prints. It removes them from the reports, the step traces, the run database, the results, and the app's output in a failed run's reason. The isolation tests run a seed step that prints the password and the secret. They check that the commands' error output and the results show a marker in place of each. The isolation workflow then checks the logs of the proxy, the runner, and the orchestrator the same way. A screenshot can still show the password when the app shows what was typed. Hiding it in screenshots is [issue #7](https://github.com/Negroni-Venture-Studios/footfall/issues/7).

Someone with the webhook secret can end a person's sessions and start checks. A check costs one call to GitHub for each person on each repository. Checks start at least five minutes apart. That limits them to 12 an hour in all. Deleting the App and making it again replaces the secret.

A tester can be wrong. A page can also mislead it. Footfall keeps every screenshot and every step so that you can check a finding.

## Reporting a security problem

To report a vulnerability in Footfall, follow the [security policy](../SECURITY.md).
