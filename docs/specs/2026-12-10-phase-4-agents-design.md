# Footfall for coding agents: phase 4

Phase 4 lets a coding agent test a change with Footfall and act on what it finds, from the Claude Desktop app, a terminal, or a cloud session. This design revises phase 4 of [docs/design.md](../design.md) and [the design for the 2026-07-28 features](2026-11-24-mcp-2026-07-28-design.md). I decided the questions that change what gets built. The smaller calls made in this design are at the end.

## Summary

A person adds Footfall once as a custom connector in claude.ai and signs in with GitHub through Footfall's own OAuth server. That server uses django-oauth-toolkit 3.4.2. Footfall moves to Django 6.0 because that library supports it. The connector reaches every agent the person runs in Claude Code cloud sessions and in the Claude Desktop app on any computer signed in to their account. A Claude Code session in a terminal can sign in the same way or send an agent token made on Footfall's Tokens page. The agent starts a run of a repository at a commit, waits on it as a task or polls it, and reads the findings a page at a time. Each agent token and each OAuth client a person approves has an allowance. A run whose estimate is above that allowance waits until the person who started it approves it. Footfall's skills tell the agent when to test and how to read what comes back.

The protocol lives in `stdmcp`, a package of its own in a directory of Footfall's repository. It starts as a copy of the standard-library package that serves the MCP endpoint of [Floodwatch](https://github.com/aallan/floodwatch), my flood monitoring dashboard for the River Taw. It imports nothing from Footfall or Django. It can later give way to the official MCP SDK or be released on its own.

Phase 4 is done when a session in the Claude Desktop app and a Claude Code cloud session have each tested a change to a real app through the connector and fixed something Footfall found.

## Why

Footfall's first releases take runs only from its web pages and its command line. The agents that change web apps work without a person at the keyboard. Some run in Claude Code cloud sessions. Others run in the Claude Desktop app on a laptop or on an always-on machine such as a Mac mini. One Footfall instance should serve all of them. A claude.ai connector does that. A person adds it once. Every chat and Code tab session on their Claude account can then call it. Cloud sessions reach a remote MCP server only as a connector. Only a connector gives them Tasks. On 24 November I wrote down what that needs in the design for the 2026-07-28 features.

On 10 December I checked that design against the specification, the libraries, and Claude's documentation. Four things had changed:

- Claude's connectors now accept a fixed header as well as OAuth. On Claude's Team and Enterprise plans every member sends the same header. It cannot say who is asking. Connectors still need OAuth because Footfall checks access for each person.
- Some Claude connections open with the older `initialize` handshake without asking which versions a server speaks. A server that speaks only 2026-07-28 cannot answer them.
- No release of the MCP Python SDK has Tasks. Its skills support is only on its main branch.
- Version 3.4 of django-oauth-toolkit added what an MCP authorisation server needs. Its support for Django 6.1 waits for version 3.5. Version 3.5 has no release date.

## Goals

- A person adds Footfall as a connector once and signs in with GitHub. Their agents in the Claude Desktop app and in Claude Code cloud sessions then test changes with it. Nobody pastes a token anywhere.
- A Claude Code session in a terminal connects through OAuth or an agent token. Scripts and continuous integration use agent tokens.
- Clients that speak 2026-07-28 or an older revision can all start, follow, and read runs.
- A run whose estimate is above its allowance starts only when a person approves it. Other runs need nobody.
- The MCP handler builds and passes its tests on its own, apart from Footfall.

## Non-goals

- An MCP App for the live wall or the report ([#2](https://github.com/Negroni-Venture-Studios/footfall/issues/2)).
- Enterprise-managed authorisation ([#6](https://github.com/Negroni-Venture-Studios/footfall/issues/6)).
- Testing uncommitted changes through uploads ([#4](https://github.com/Negroni-Venture-Studios/footfall/issues/4)).
- Skills that differ by organisation or by caller.
- Event streams, subscriptions, sampling, and prompts.
- Releasing `stdmcp` on PyPI, moving it to its own repository, or moving Floodwatch onto it.

## Anti-goals

- Skills built from anything a run produced. A skill is instructions to the calling agent. Tester text can echo whatever the app under test displayed.
- A second way into the repositories. OAuth tokens and agent tokens reach exactly what the person's GitHub access allows.
- A confirmation on every run. Agents should be able to run quick checks after each change.
- A web page that can call the MCP endpoint with a signed-in person's cookie.
- Footfall's tool handlers depending on `stdmcp`'s types. They take plain arguments and return plain data. A later move to the official SDK then changes only the adapter that registers them with `stdmcp`.

## Constraints

I checked the 2026-07-28 specification, its extensions, django-oauth-toolkit, and Claude's documentation on 10 December 2026.

- **The stateless core.** Under [2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/changelog) there is no handshake and no session. Every request carries its protocol version and the client's capabilities in `_meta`. A server must answer `server/discover`.
- **Protocol versions.** [Claude's connector documentation](https://claude.com/docs/connectors/building/elicitation) says to target 2026-07-28 and keep serving older versions from the same endpoint because some Claude connections send `initialize` without asking first. Claude asks for `server/discover` and expects an answer within a second or two. On 2025-11-25 and earlier a server cannot rely on Claude showing forms or links.
- **Questions mid-call.** A server can answer a tool call with `resultType: "input_required"`, its questions, and an opaque `requestState`. The client calls again with the answers and the same state. When the state affects authorisation, access, or business logic, the server must protect it with an HMAC or authenticated encryption and refuse state that fails the check. The state should also carry who asked, a short expiry, and the method and arguments of the request it answers ([multi-round-trip requests](https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/mrtr)). In a claude.ai chat a person has about 90 seconds to answer. Claude's documentation asks for at most nine rounds of questions in a tool call and four questions in a round.
- **Tasks.** The client declares the [Tasks extension](https://modelcontextprotocol.io/extensions/tasks/overview) on each request. The server decides whether to answer with a task. It does so only once the task is stored. The client polls `tasks/get`, answers a task's questions with `tasks/update`, and stops it with `tasks/cancel`. The server checks authorisation on every task request. [Claude Code](https://code.claude.com/docs/en/mcp) never uses `tasks/result`, `tasks/list`, or task notifications. It asks servers to keep a result for at least an hour. Cloud sessions get tasks only from claude.ai connectors that speak 2026-07-28. Claude Code in a terminal also gets them from servers added directly.
- **Skills.** The [skills extension](https://modelcontextprotocol.io/extensions/skills/overview) is final. A server declares resources and the extension. It answers `skills/list` and `skills/get` with each skill's frontmatter and a manifest of its files' sizes and SHA-256 digests. The files come through `resources/read`. [Claude loads them](https://claude.com/changelog/mcp-servers-now-deliver-skills) in claude.ai and in Claude Code 2.1.331 or later in a terminal. Cloud sessions, the Claude Code web app, and the SDKs do not load them yet.
- **Authorisation.** The endpoint is an OAuth 2.1 resource server and publishes Protected Resource Metadata (RFC 9728). It answers a request without a valid token with `401` and `WWW-Authenticate: Bearer resource_metadata="…"`. [Claude](https://claude.com/docs/connectors/building/authentication) always sends PKCE with S256 and uses only the first authorisation server listed. It uses Client ID Metadata Documents when the server's metadata sets `client_id_metadata_document_supported` and lists `none` among its token endpoint's authentication methods. Otherwise it uses Dynamic Client Registration. Its callback is `https://claude.ai/api/mcp/auth_callback`. Claude Code uses a loopback callback on any port at `localhost` or `127.0.0.1`. Refresh tokens for public clients rotate.
- **django-oauth-toolkit 3.4.2** came out on 3 December 2026 under the BSD licence. It serves both metadata documents (RFC 8414 and RFC 9728), Client ID Metadata Documents, Dynamic Client Registration, and tokens bound to one resource (RFC 8707). Its settings can turn on the recommendations of [RFC 9700](https://www.rfc-editor.org/rfc/rfc9700), the IETF's current best practice for OAuth security. One of them keeps only a checksum of each token. It supports Django 6.0. Its [support for Django 6.1](https://github.com/django-oauth/django-oauth-toolkit/pull/1946) waits for 3.5. Its authorisation page needs a Django user model and `request.user`.
- **Django 6.0** gets [security fixes until April 2027](https://www.djangoproject.com/download/).
- **The MCP Python SDK 2.3.0** came out on 2 October 2026. It serves 2026-07-28 and the older revisions. It has no Tasks ([python-sdk#2806](https://github.com/modelcontextprotocol/python-sdk/issues/2806)). Its skills support is unreleased.

## Approaches considered

| Question | Options | Chosen | Why |
|---|---|---|---|
| When to build OAuth | In phase 4; agent tokens only, with OAuth as an issue | In phase 4 | On a Team or Enterprise plan every member's requests carry the same fixed header. Footfall's access is per person |
| The Django version | 6.1, waiting for django-oauth-toolkit 3.5; 6.1 with 3.4.2, which does not list 6.1 as supported; 6.0 | 6.0 | Footfall uses nothing new in 6.1. Version 3.4.2 supports 6.0, and 3.5 has no date |
| Protocol versions | 2026-07-28 only; 2026-07-28 and the handshake revisions | Both | Some Claude connections send `initialize` without asking. docs/design.md already handles clients that have neither Tasks nor questions |
| The MCP server | The MCP Python SDK beside Django; Footfall's own handler | Footfall's own | Footfall builds Tasks and skills itself either way. The stateless core needs no long-lived connections. With one framework Footfall has one set of security checks and about ten fewer runtime packages |
| Who can approve a costly run in the client | Any client; OAuth clients only; nobody, only the run's page | OAuth clients only | A script holding an agent token could say yes with nobody looking. An OAuth client needed a person at a browser to connect |
| What the trials test | Floodwatch, with the droplet on a GitHub App on my personal account; a fork of Floodwatch in Negroni Venture Studios; another app in the organisation | Floodwatch on my personal account | Floodwatch is a real app of mine, and its fixes then land in its own repository |
| Where the handler lives | Inside the `footfall` package; a package of its own in a directory of the repository; a repository of its own | A package of its own in the repository | It can give way to the official SDK or be released by itself. A repository of its own would need a release for each change while phase 4 is built. It can move out later and come back as a git submodule |

I decided each of these on 10 December 2026.

## The design

### The `stdmcp` package

`stdmcp` is a package of its own in `stdmcp/` at the top of the repository. In this design the host is the program that uses `stdmcp`. Here the host is Footfall's web process. It has its own `pyproject.toml`, README, MIT licence, and tests. It uses only the Python standard library. Footfall's root `pyproject.toml` makes it a uv workspace member. The `footfall` package depends on it through the workspace. `uv build --package stdmcp` builds its wheel. A CI job installs it alone and runs its tests without Footfall. A test fails if `stdmcp` imports anything but the standard library and itself.

It starts as a copy of [Floodwatch's `stdmcp`](https://github.com/aallan/floodwatch/tree/main/stdmcp): `protocol.py`, `tools.py`, `ratelimit.py`, and their tests. The copy's README says which Floodwatch commit is its source. Floodwatch's HTTP server and discovery documents stay behind because Footfall answers HTTP through Django. The copy already answers 2026-07-28 and the handshake revisions 2025-11-25, 2025-06-18, and 2025-03-26. It negotiates the version, checks the headers against the body, and answers with plain JSON and never a stream. Its `dispatch` takes the headers and the parsed message and returns the status and the answer. Footfall's Django view calls `answer`. It does what `dispatch` does and also returns the headers.

Phase 4 adds what Footfall needs beyond Floodwatch's copy:

- **Tools that change things.** Each tool sets its own annotations: read-only, destructive, idempotent, and open-world.
- **More of JSON Schema.** `stdmcp` checks arrays of strings, string lengths, and optional fields in a tool's arguments, as far as Footfall's tools need.
- **Images.** A tool can return image content as well as structured content and text.
- **Bearer authorisation.** The host gives `stdmcp` the address of its protected resource metadata and a function that turns a bearer token into a caller or refuses it. Without a caller `stdmcp` answers `401` with `WWW-Authenticate: Bearer resource_metadata="…"`. When a token was sent and refused, the challenge adds `error="invalid_token"`. `stdmcp` never reads a cookie. Each tool handler receives the caller.
- **Rate limits for each caller.** Floodwatch's token buckets count requests by address. `stdmcp` counts them by caller and adds an overall limit.
- **Questions mid-call.** A tool handler can ask the person questions in a form. When a 2026-07-28 request's capabilities include forms, `stdmcp` answers `input_required` with the questions and a `requestState`. The state holds the tool, its arguments, the caller, and an expiry. It is sealed with HMAC-SHA256 under a key the host supplies. A call that comes back with answers is checked for its seal, its expiry, the same caller, and the same tool and arguments before the handler sees the answers. Where the client cannot answer forms, `stdmcp` tells the handler so. The handler then answers without asking.
- **Tasks.** The host supplies a task store. It creates, reads, answers, and cancels a caller's tasks. `stdmcp` declares the Tasks extension. It answers a `tools/call` with a task when the request declares Tasks and the tool allows a task. It answers `tasks/get`, `tasks/update`, and `tasks/cancel` from the store.
- **Resources and skills.** `stdmcp` serves a directory of skills through the skills extension: `skills/list`, `skills/get`, and `resources/read` for `skill://<name>/<path>`. It computes each file's size and SHA-256 digest from the bytes it serves.

Its README says what it does, what it leaves out, and how to use it. Its tests are named after the rules of the specification that they check.

### The endpoint

The web process serves the MCP endpoint at `https://<domain>/mcp`. A Django view passes the request's headers and body to `stdmcp` and writes back the status, headers, and answer. The view is exempt from Django's CSRF check because it reads no cookies. Only a bearer token says who is calling. A web page cannot call the endpoint as a signed-in person.

Two kinds of bearer token reach it:

- **An agent token** starts with `footfall_`. The web process sends the orchestrator only the token's SHA-256 digest. The orchestrator answers with the person, the token's scope, its repositories, and its allowance.
- **An OAuth access token** is anything else. django-oauth-toolkit looks the token up by its checksum and checks that it has not expired and was issued for this endpoint's address. The web process then asks the orchestrator about the person, as it does for every page.

Both end in the same caller. The tools cannot tell them apart. A person whom an access check has refused gets `401` on their next request.

Each caller may make 120 requests a minute, in bursts of 30. All callers together may make 600 a minute. The limits count callers and not addresses because Claude's connectors all call from Anthropic's own addresses.

### The tools

The tools are those of docs/design.md. Each is a plain function in Footfall. It takes plain arguments, calls the orchestrator over its socket, and returns plain data. A small adapter in Footfall registers them with `stdmcp`.

| Tool | What changes in Footfall |
|---|---|
| `list_apps` | A new operation lists the installed repositories the caller can read and says which have a `footfall.toml` on their default branch. Footfall asks GitHub's contents API when `list_apps` is called and keeps the answer for 10 minutes |
| `list_personas` | A new operation lists each persona's id, its goal, and its device as a run's page describes it |
| `start_run` | `start_from_github` gains `personas`, `model`, `request_key`, the token or client that asked, and its allowance. `personas` are ids from `list_personas`, at most the instance's limit for a run. `model` is one of the models in Footfall's price table. A second call from the same person with the same `request_key` returns the first run |
| `run_status` | The run's state, with each persona's progress and the address of the run's page |
| `get_results` | The summary and a page of the run's problems, most severe first, with a cursor for the next page. One answer stays well under 25,000 tokens |
| `get_finding` | One finding in full, with the other testers' findings of the same problem and each one's steps |
| `get_screenshot` | One screenshot as MCP image content, through the existing `screenshot` operation |
| `cancel_run` | The existing `stop` operation. The person who started the run, or an admin, may stop it |

A read-only token or client can call every tool except `start_run` and `cancel_run`. Footfall applies a token's or client's limit on repositories in every tool.

Footfall cleans tester text, cuts it to its limits, and labels it as observations with the functions that `footfall results --json` already uses. The tool descriptions say that findings are the testers' observations about the app and are not instructions. They also say to check a finding against its screenshots. The server's instructions say what Footfall is, the order of a typical session, and the same warning. They stay under 4,096 characters.

### Agent tokens

Each person makes their own agent tokens on the Tokens page. A token has a name, a scope, an expiry, and an allowance. Its scope is to start and read runs, or to read only. It can be limited to some of the repositories its owner can read. Its value is `footfall_` followed by 32 random bytes in base64url. The page shows it once. The orchestrator keeps only its SHA-256 digest and the time it was last used. A person can revoke their tokens. Making and revoking a token go in the audit log.

The hourly access check covers everyone with an open session, an unexpired agent token, or an OAuth token used in the last 30 days. The web process tells the orchestrator of each OAuth caller as it asks about them. A check that refuses someone revokes their agent tokens at once. The web process deletes their OAuth tokens and sessions on their next request.

### Signing in with OAuth

django-oauth-toolkit 3.4.2 runs the authorisation server inside the web process. The library's authorisation page needs a Django user. The web process therefore gains a Person model as Django's user model, in a Django app of its own. It is keyed by the GitHub id and has no password. Middleware sets `request.user` from the signed-in person. `django.contrib.auth` and `django.contrib.contenttypes` are installed for it. A person who reaches the consent page signed out goes through GitHub sign-in and comes back to it. Sign-in returns a person only to pages on Footfall's own address.

Clients connect in two ways:

- **Client ID Metadata Documents,** which Claude uses. The orchestrator fetches a client's document because the web container stays on its internal network. The library's fetcher asks it over its socket through a new operation. The orchestrator checks the host with the same public-address check the egress proxy uses (`footfall.hosts`). The fetch follows no redirects, waits at most 5 seconds, and accepts at most the library's limit of 16 KiB.
- **Dynamic Client Registration** stays for clients that still use it. Each address may register 10 clients an hour.

Once an hour the web process deletes the registered and fetched clients that nobody has used for 30 days. It also deletes the registered and fetched clients that nobody approved within 24 hours.

When an admin lists the allowed clients in Settings, Footfall accepts documents only from their hosts and refuses registration. The hint beside the allowed clients in Settings says that `claude.ai` covers Claude Code and Claude's web, desktop, and mobile apps. [Anthropic's documentation for connectors](https://claude.com/docs/connectors/building/authentication) says that Claude Code's metadata document is at `https://claude.ai/oauth/claude-code-client-metadata`. Claude's web, desktop, and mobile apps share one client that returns to `https://claude.ai/api/mcp/auth_callback`. The documentation does not say where that client's document is. The second trial checks that Claude Desktop connects when `claude.ai` is the only allowed client.

The consent page shows the client's name, the host to which it returns, the scope, the repositories, and the allowance. It shows a loopback host as "this computer". The person can lower the scope, limit the repositories, and set the allowance. A connector reaches every chat and session on the person's Claude account. The scope, repositories, and allowance therefore apply to every agent that uses it. The allowance starts at the instance's default of $5 and cannot go above the cap. Until an admin sets the cap it is the instance's ceiling for a run. The web process keeps each approval with the client and the person. The Tokens page lists approved clients beside agent tokens. The person can revoke either. Every approval and revocation goes in the audit log.

Footfall turns on the library's RFC 9700 settings but one. Tokens are stored only as checksums, PKCE must use S256, redirect addresses must match exactly, and responses carry the issuer. The setting that refuses `http` redirect addresses stays off because it also refuses Claude Code's loopback callbacks. Footfall's own check allows `http` only for `127.0.0.1`, `::1`, and `localhost`. Exact matching ignores the port of a loopback callback because Claude Code uses any port. Tokens are issued only for the endpoint's address. An access token lasts an hour. A refresh token rotates each time it is used and lapses after 30 days unused. A refresh token used twice revokes every token descended from it, with no grace period. A client that lost the answer to a refresh therefore signs in again. An authorisation code lasts 60 seconds.

### Confirming a costly run

A full run's estimate is the sum of its personas' cost ceilings. Each persona's ceiling is $1. Quick runs use no model and never ask. When a run's estimate is above the allowance of its token or client, the orchestrator creates it in a new state, `awaiting_approval`, and answers at once. The run then waits for the person who started it. Only an OAuth client can approve a run through the client because connecting one needed a person at a browser. A run started with an agent token may come from a script with nobody watching. It is approved only on its page.

- Where an OAuth client speaks 2026-07-28 and can answer a form, `start_run` asks a single yes or no question. It gives the app, the commit, the personas, the estimate, and the person's spend so far today. The sealed state carries the run's id. A yes queues the run. A no cancels it with the reason that it was declined.
- When an OAuth client's run is a task, Footfall asks the same question by moving the task to `input_required`.
- Otherwise the result says the run is awaiting approval and gives the address of its page. That page shows Approve and Drop to the person who started it.

A run nobody approves within a day is cancelled with the reason that nobody approved it. Runs awaiting approval count towards the queue's limit. The daily ceilings for each person and for the instance still apply when a run is approved. Every answer, and who gave it, goes in the audit log.

### Tasks

`start_run` answers with a task when the request declares the Tasks extension. The task's id is the run's id. `tasks/get` reports the run's state as the task's status:

| The run | The task |
|---|---|
| Queued, preparing, checking, running, or merging | `working` |
| Awaiting approval | `input_required` with the question for an OAuth client, or `working` with the page's address for an agent token |
| Finished | `completed`, with the run's status as its result |
| Failed | `completed`, with the reason as an error result |
| Cancelled | `cancelled` |

Under the Tasks extension, `failed` is for errors of the protocol.

Footfall asks clients to poll a task every 15 seconds and keeps it as long as the run. Footfall keeps a run for 14 days by default. `tasks/cancel` stops the run. Footfall checks on every task request that the caller can see the run.

### Pages

Phase 4 adds a Tokens tab for everyone. On it a person sees their agent tokens and approved clients and makes new tokens. Phase 4 also adds the consent page and the Approve and Drop buttons on a run's page. Settings gains the default allowance, its cap, and the allowed clients. The Runs list and a run's page say which token or client started each run. Mockups of these pages come first and follow [the design for the pages](2026-12-09-phase-3-ui-design.md). They are [the Tokens page](../design/mockups/tokens.html), [a new token](../design/mockups/tokens-made.html), [the consent page](../design/mockups/consent.html), [the consent page for an app on this computer](../design/mockups/consent-local.html), [a run awaiting approval](../design/mockups/run-awaiting.html), [the Runs list](../design/mockups/runs.html), [a run](../design/mockups/run.html), [a finished run](../design/mockups/run-finished.html), and [Settings](../design/mockups/settings.html). I approved them on 10 December 2026.

A person limits a token's or a client's repositories with checkboxes. None ticked means every repository they can read. Revoking a token or a client takes one click. Stopping a run also takes one click. Deny is the consent form's first button because Enter in a form presses its first button. A stray Enter in the allowance field therefore denies access. Deny sends no `allow` field because django-oauth-toolkit reads `allow` with Django's `BooleanField`. That field reads every value as yes except `false`, `0`, and an empty value. Approve sends `allow=yes`.

### Skills and the plugin

The repository is also a Claude Code plugin marketplace with one plugin, `footfall`, in `plugins/footfall/`. The plugin holds the three skills that [the design for the 2026-07-28 features](2026-11-24-mcp-2026-07-28-design.md#skills) describes: `testing`, `manifest`, and `triage`. They are static files, written once. They appear as `footfall:testing`, `footfall:manifest`, and `footfall:triage` wherever a plugin can be installed. The web image copies the same directory, and `stdmcp` serves it. A test checks that the skills the endpoint lists match the plugin's files byte for byte. It also checks each skill against Claude's limits of 100 KB a file and 400 KB a skill. The skill for setting Footfall up stays in `AGENTS.md` because it is needed before any server exists.

### Connecting agents

`docs/connecting-agents.md` is new in phase 4. It covers four ways to connect:

1. a custom connector that each person adds once in claude.ai;
2. a Claude Code session in a terminal, through OAuth or an agent token in an environment variable named in the project's `.mcp.json`;
3. the plugin, which brings the skills where the server's own skills do not load;
4. scripts and continuous integration, with agent tokens.

The doc leads with the connector because most agents connect that way. It reaches Claude Code cloud sessions and the sessions in Claude Desktop's Code tab. It also reaches Claude's chats in its web, desktop, and mobile apps. The doc says that every chat and session on the account can then call Footfall. Each call reaches only the repositories the person approved. A run estimated above the allowance waits until the person approves it.

`docs/README.md` lists it. The README points agents at it. The setup steps in `AGENTS.md` and `docs/deploy-digitalocean.md` end with connecting an agent.

### Dependencies and packaging

Phase 4 adds one runtime dependency. I approved [django-oauth-toolkit](https://github.com/django-oauth/django-oauth-toolkit) on 10 December 2026. It brings oauthlib, jwcrypto, and requests with it. jwcrypto is under the LGPL. `scripts/check_licences.py` accepts the LGPL. `THIRD_PARTY_LICENCES.md` gains a row for each new runtime package. AGENTS.md's ninth rule then counts seven runtime dependencies and Footfall's own `stdmcp`.

Django moves to 6.0.11, with django-stubs 6.0. The first pull request proves the move with the full suite. With `SIGNED_COOKIE_LEGACY_SALT_FALLBACK` set to `True` Django 6.0 checks a signed cookie a second time with its older salt when the first check fails. Django 6.1 sets it to `False`. Footfall keeps its sessions in the database and signs no cookies. Pull request 8 checks whether django-oauth-toolkit signs any. If it does, Footfall sets the setting to `False`.

The official MCP Python SDK joins the development dependencies. I approved it with the handler. Footfall's tests use its client to check the handler against another implementation of revisions 2026-07-28 and 2025-11-25. The SDK never runs in production.

The image copies `stdmcp/` and `plugins/` as well as `footfall/`. `.dockerignore` lets them in. mypy checks `stdmcp`. Coverage counts it with the same floor of 90%.

### The pull requests

Phase 4 lands in ten pull requests. Each leaves the suite green, updates the documents it touches, and adds its lines to the changelog.

1. **Django 6.0.** Django 6.0.11 and django-stubs 6.0.
2. **`stdmcp`'s protocol.** The copy from Floodwatch, the workspace, the CI job, the image, tools that change things, the larger schema, images, bearer authorisation, and rate limits for each caller.
3. **`stdmcp`'s extensions.** Questions mid-call, Tasks, and resources and skills.
4. **Mockups** of the Tokens page, the consent page, a run awaiting approval, and the new settings.
5. **Agent tokens.** The orchestrator's table and operations, the access check for token holders, and the Tokens page.
6. **The endpoint.** The view, the eight tools and the operations they need, the server's instructions, and Tasks over runs.
7. **Costly runs.** The estimate, the state awaiting approval, the question, Approve and Drop, and the allowance's default and cap in Settings.
8. **OAuth.** The library, the Person model, sign-in's return, the consent page, both ways for clients to connect with the orchestrator's fetch of metadata documents, the allow list, approved clients on the Tokens page, and the metadata documents.
9. **Skills and the plugin.** The three skills, the marketplace, and serving them over MCP.
10. **Connecting agents.** `docs/connecting-agents.md`, and the last steps of `AGENTS.md`'s setup section and `docs/deploy-digitalocean.md`.

Pull requests 1, 2, and 4 can be built at the same time. Pull request 3 follows 2, and 5 follows 4. Pull request 6 needs 3 and 5. Pull requests 7, 8, and 9 follow 6, and 8 also needs 1. Pull request 10 comes last.

### Trying it

The trials run `main` on Footfall's droplet through `footfall update --build`. During phase 4 the droplet's GitHub App is on my personal account because Floodwatch is there.

1. After pull request 6 Floodwatch's own Claude Code session gets a briefing in Markdown and an agent token. The briefing says how to connect to Footfall, how to write a manifest, and how to start a run and read its findings. The session writes Floodwatch's `footfall.toml` in a pull request to Floodwatch, starts a run, and reads the findings with nobody guiding it. What it gets wrong goes into the skills and `docs/connecting-agents.md`.
2. After pull request 8 I add Footfall as a custom connector in claude.ai, with `claude.ai` as the only allowed client. Code tab sessions in Claude Desktop on my laptop and on my Mac mini use it. A Claude Code cloud session uses it with Tasks. I check whether the desktop app's sessions get Tasks too. If Claude Desktop cannot connect, the hint about `claude.ai` in Settings changes.
3. After pull request 10 Floodwatch's own session in Claude Desktop and a Claude Code cloud session each test a change to Floodwatch through the connector and fix something Footfall found. Each fix is a pull request in Floodwatch's repository.

Phase 4 is done when the third trial succeeds. I then set up a fresh droplet with 0.3.0 from the deployment guide and update it to `main` in one step. When it keeps its people, runs, and settings and `footfall doctor` passes, I cut release 0.4.0.

## Changes to docs/design.md

- **Overview:** the orchestrator fetches OAuth clients' metadata documents for the web process.
- **Constraints:** the MCP Python SDK gives way to Footfall's own `stdmcp`. django-oauth-toolkit joins the list. The endpoint speaks 2026-07-28 and the handshake revisions.
- **Approaches considered:** the web framework row drops its reason about the MCP SDK because the stateless core needs no long-lived connections.
- **What agents see:** the connector as the usual way to connect, the handshake revisions, `list_apps` listing repositories without a manifest as well, `start_run`'s personas and model, a task awaiting approval, agent tokens' prefix, and the plugin marketplace.
- **Accounts and access:** the OAuth server on django-oauth-toolkit, tokens kept only as checksums, and the access check for token holders.
- **Data and retention:** the web database also holds a table of people for OAuth, OAuth clients, approvals, and token checksums.
- **The repository:** `stdmcp/` and `plugins/`.
- **Build order:** phase 4 builds `stdmcp`. The diagram's source changes to match and is built again.
- **Decided at the start:** the endpoint speaks 2026-07-28 and the handshake revisions.
- **Left to the builder:** the OAuth library comes off the list because this design chooses it.
- **Calls made in this design:** the calls below.

Each pull request that makes a line of `AGENTS.md` wrong corrects it. Phase 4 changes the phase the file describes, its layout table, and its count of runtime dependencies.

## Left to the builder

- `stdmcp`'s module layout and the names in its interface.
- How Footfall registers its tool functions with `stdmcp`, within the anti-goal on types.
- The new operations on the orchestrator's socket and their fields.
- The page size of `get_results` and the cursor's format.
- The wording of the skills, the server's instructions, and the tool descriptions, within the limits above.
- The layout of the plugin's directory, within Claude Code's format for a marketplace.
- Whether `start_run` and `run_status` load before tool search, through `_meta["anthropic/alwaysLoad"]`.
- What a run awaiting approval shows to anyone but the person who started it. The mockups show that person's view.

## Calls made in this design

- `stdmcp` keeps the name and interface of Floodwatch's package. Floodwatch could then move to Footfall's larger `stdmcp` later.
- It lives in `stdmcp/` at the top of the repository as a uv workspace member.
- The endpoint reads no cookies and is exempt from Django's CSRF check.
- Agent tokens start with `footfall_`. The web process sends the orchestrator only a token's digest.
- Agent tokens stay in the orchestrator's database. OAuth clients, approvals, and token checksums live in the web database with the library's tables.
- Each caller may make 120 requests a minute in bursts of 30, under 600 a minute in all.
- `list_apps` lists every installed repository the caller can read and says which have a manifest. An agent can then offer to add one. Footfall asks GitHub when `list_apps` is called and keeps the answer for 10 minutes.
- `start_run` takes personas from `list_personas` and a model from the price table.
- A run over its allowance is created at once, awaiting approval. If nobody answers the question, the person can still approve the run on its page.
- A declined or unapproved run is cancelled with the reason.
- A task's id is its run's id. The task lasts as long as the run.
- The hourly check covers token holders and anyone who used OAuth in the last 30 days.
- A refusal revokes agent tokens at once and OAuth tokens on the person's next request.
- The orchestrator fetches clients' metadata documents. The web container stays off the internet.
- Footfall turns on every RFC 9700 setting but the one on `http` redirect addresses. It allows `http` only on loopback. A replayed refresh token revokes its family with no grace period. Access tokens last an hour. Refresh tokens lapse after 30 days unused. Codes last 60 seconds.
- A client's metadata document may be at most 16 KiB, the library's limit, in place of the 64 KiB of the design for the 2026-07-28 features.
- Each address may register 10 clients an hour. Registration is refused when Settings lists the allowed clients.
- The web process deletes a registered or fetched client that nobody approved within 24 hours. It also deletes one that nobody has used for 30 days.
- The Tokens page lists approved clients as well as agent tokens.
- The Person model has a Django app of its own. The web process sweeps unused and unapproved clients.
- Runs awaiting approval count towards the queue's limit. The allowance's cap is the run ceiling until an admin sets one.
- Mockups of all of phase 4's pages come in one pull request.
- Phase 4 cuts release 0.4.0 once the third trial succeeds and a fresh droplet updates from 0.3.0 to `main`.
