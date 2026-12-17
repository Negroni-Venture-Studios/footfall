# Clients connecting implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Claude and other OAuth clients connect to Footfall by themselves, through a client ID metadata document that the orchestrator fetches or by registering. An admin can list the clients allowed. A person sees the clients they approved on the Tokens page and can revoke each.

**Architecture:** A pure module, `footfall/client_metadata.py`, holds the rules a client's metadata must meet, for a registration and a fetched document alike. The orchestrator fetches a document through a new operation, `client_document`. It vets the host with `footfall.hosts`, connects to the vetted address, and answers only what it checked. The web process gives django-oauth-toolkit a fetcher that asks the orchestrator, and serves registration from a view of its own with a limit for each address. Settings gains the allowed clients, which the web process applies before a first fetch, on the consent page, at each code swap and refresh, and on each call to `/mcp`. The Tokens page lists approved clients and revokes them. The web process deletes unused clients once an hour.

**Tech stack:** Python 3.12, Django 6.0, django-oauth-toolkit 3.4.2, asyncio with the standard library's `ssl` and `http.client`, `stdmcp`, pytest.

**Spec:** [docs/specs/2026-12-10-phase-4-agents-design.md](../specs/2026-12-10-phase-4-agents-design.md), the sections "Signing in with OAuth", "Pages", pull request 8 under "The pull requests", the second trial under "Trying it", and "Calls made in this design". [docs/design.md](../design.md) under "Accounts and access", "Limits and spend", and "Data and retention". [8a's plan](2026-12-16-phase-4-pr-8a-oauth-server.md) and its rulings, which still hold. The approved mockups [settings.html](../design/mockups/settings.html), its Agents section, and [tokens.html](../design/mockups/tokens.html), its Approved clients section, fix the look and the copy.

This plan is 8b, the second half of pull request 8. Its branch is cut from 8a's head, `5c92540`, and merges after 8a. The second trial follows it: I add Footfall as a custom connector in claude.ai, with `claude.ai` as the only allowed client.

## Global constraints

- No new dependency, for running or for development, and no download. The fetch uses the standard library's `asyncio`, `ssl`, and `http.client`. Never import `urllib3` or `requests`, which arrive only as the library's own dependencies.
- django-oauth-toolkit stays at `==3.4.2`. Its registration and management views are never routed. `DCR_ENABLED` stays false. Footfall serves `/oauth/register` from a view of its own.
- The web container stays off the internet. The orchestrator makes the only new outbound request, to a document's host on port 443, once `footfall.hosts.resolve_public` has passed each of the host's addresses.
- A fetch follows no redirect, takes at most 5 seconds in all, and keeps a body of at most 16 KiB, 16,384 bytes. Each address may register 10 clients an hour. Clients unused for 30 days are deleted once an hour.
- Clients are public and use PKCE. No client is given a secret or a registration access token.
- Never log a document's contents, a registration's body, a token, a code, a verifier, or a client secret. The orchestrator logs a refused document's host and a fixed reason, never the rest of its address.
- No test reaches the internet or resolves a name. Every orchestrator that fetches in a test gets its resolver and its exchange from the test. The real exchange is tested against a TLS server on `127.0.0.1`.
- Test values never coincide with a default: the allowed clients `claude.ai` and `zed.example`, cache lifetimes of 3,600 and 7,200 seconds, the public address `93.184.215.14`, the client addresses `198.51.100.7` and `198.51.100.8`, a default allowance of $3.25, and a cap of $7.50. Loopback ports are 54321 and 61999.
- Run everything with `uv run`. Run the focused tests locally. CI runs the full suite.
- Interface text, documentation, the changelog, and commit messages are in British English, in sentence case, and free of em and en dashes. They are written with the writing-voice skill and checked with its `voice_audit.py`. On the laptop that is `V="/Users/aa/Library/Application Support/Claude/local-agent-mode-sessions/d0dfd490-3dba-4c54-b00a-b01802103e40/dafeee61-cf56-45c5-996b-e343dd24d30c/rpm/plugin_01VDnNEwZhrcKWYBYxNdJqzh/skills/writing-voice/scripts/voice_audit.py"`.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.

## Decisions the spec leaves open

These are rulings made while planning. Each says what it costs if it is wrong.

1. **Where the code lives.** `footfall/client_metadata.py` holds the rules for a client's metadata. It is pure and imports only `footfall.hosts`, so the orchestrator and the web process share it. `footfall/orchestrator/client_documents.py` holds the fetch. `footfall/web/clients.py` holds the fetcher the library calls, the allow list's checks, registration, and the sweep. It never imports `footfall.web.oauth`, which imports it. Approved clients join `footfall/web/tokens.py`. Wrong, files move.
2. **No client holds a secret.** Registration makes only public clients. A registration with no `token_endpoint_auth_method` gets `none`, where RFC 7591 would give `client_secret_basic`. Any other method is refused with `invalid_client_metadata`. A document must say `none` or nothing, as the library already requires. Wrong, a client that insists on a secret cannot register. It can still connect with a metadata document.
3. **Footfall registers clients with a view of its own.** The library's view issues a registration access token, serves RFC 7592's endpoints for reading, changing, and deleting a registration, and makes confidential clients by default. Footfall's view at `/oauth/register` takes a POST of JSON and answers 201 with the client's id and what Footfall accepted. It issues no secret, no registration access token, and no management address. Wrong, a client that wants to change its registration registers again. The old one goes after 24 hours if nobody approved it. If someone did, it goes after 30 days unused.
4. **One set of rules serves registrations and documents.** A client has from 1 to 10 redirect addresses. Each is at most 2,000 characters of printable ASCII with no space. Each uses `https` with a host name that `validate_host_name` returns unchanged, or `http` or `https` with `localhost`, `127.0.0.1`, or `[::1]`. Its authority is exactly the host and an optional port from 1 to 65535: no user information, no IP literal but loopback, and no fragment. Grant types are `authorization_code`, and may add `refresh_token`. Response types are `code`. A name is text of at most 255 characters. `client_secret` and `client_secret_expires_at` are refused when present. `scope` is ignored, because the consent page offers only `runs` and `read` whatever a client asks. Each refusal has fixed words that never repeat the input. Wrong, a native app with a callback on a scheme of its own, or a client that writes its host in capitals, cannot connect.
5. **What the orchestrator fetches.** A document's address must be `https` on port 443, at most 255 characters of printable ASCII, with a host name that `validate_host_name` returns unchanged and a path, and with no user information, fragment, or dot segment. The host must be on the allow list when Settings has one. `resolve_public` must pass each of the host's addresses. The orchestrator connects to the address it returns, with the host for SNI and the certificate check. It sends one `GET` with `Connection: close` and `Accept-Encoding: identity`. It reads at most 32 KiB of response. One deadline of 5 seconds covers the whole fetch. Only a 200 with the media type `application/json` and no content coding is read. A chunked body is decoded. The body may be at most 16 KiB and must be a JSON object that passes ruling 4 with a `client_id` equal to the address. The cache lifetime follows the library's own rule: `max-age` held between 300 and 86,400 seconds, `no-store` or `no-cache` the least, and no header the most. The server's own addresses are not refused. The orchestrator has no `FOOTFALL_DOMAIN`, and nothing Caddy serves passes ruling 4. Wrong, a client whose document is on another port cannot connect.
6. **The web process never sees a document.** `client_document` answers a name, the redirect addresses, and the lifetime. It refuses with one message, "Footfall could not use that client's metadata document.", whatever the reason. The fetcher that the library's `CIMD_METADATA_FETCHER` names builds the library's dictionary from that answer. It raises only `CIMDError`, with fixed words, so the library's log of an unexpected error never holds a traceback. Wrong, a field Footfall wants later, such as a logo, needs the operation to grow.
7. **The allow list.** Settings holds at most 20 host names, one on each line. Each is kept in the form `validate_host_name` gives. Empty allows any client. When it lists hosts, only a client from a metadata document on a listed host is accepted, matched exactly. A registered client and a client made by hand are refused, and registration answers 403. The list applies at five points: the library's permission check before a first fetch, which sets no backoff; the consent page, before the library sees the request, with a page that says why; each code swap and refresh; each call to `/mcp`; and the orchestrator's fetch. It refuses clients already connected without deleting their tokens, so clearing the list lets them back. Wrong, see ruling 16.
8. **The list reaches the web process two ways.** A new operation, `allowed_clients`, answers it for the permission check, the consent page, and registration. `oauth_person`'s answer carries it too, so a call to `/mcp`, a code swap, and a refresh need no second call. The client treats an `oauth_person` answer without it as garbled, so a fault never opens the list. Wrong, two answers must stay in step, and a test pins both.
9. **Ten registrations an hour for each address.** A window of the last hour counts registrations by `REMOTE_ADDR`, which Uvicorn takes from Caddy's forwarded header. Every request that passes the allow list counts, valid or not. The eleventh within the hour gets 429 with `Retry-After` in whole seconds. It counts an IPv6 address by its /64 and an IPv4 address by itself. The window lives in the web process's memory and holds at most 10,000 addresses. It never resets a count that is still inside its hour. When the table is full, a new address waits until the oldest entry expires. Wrong, a restart resets the count, and while #125 is open every IPv6 client shares the Docker gateway's address and its 10.
10. **The sweep.** When the web process starts, and once an hour after, it deletes each registered or fetched client made more than 30 days ago that has had no code, access token, or refresh token made, and no approval given or used, in the last 30 days. It deletes a registered or fetched client that nobody approved within 24 hours. A client's tokens, codes, and approvals go with it. The sweep writes no audit entry, as the hourly sweep of expired agent tokens writes none. It also deletes expired tokens and codes. A client made by hand is never swept. Wrong, a fetched client is fetched again at its next use, and its person approves it again, as they would once its refresh token had lapsed.
11. **Approved clients come from the web database.** The Tokens page reads them from `ClientApproval`, which gains where the client returns to, set at consent, and when it last called `/mcp`, set at most once a minute. An allowance shows at no more than the highest allowance, as a token's does. The section shows whenever the list of tokens does, with "No clients yet." when there are none. The approved date reads "2 Dec", as the mockup shows. Wrong, copy changes.
12. **Revoking a client.** `POST /tokens/clients/<id>/revoke` names one of the person's approvals. The orchestrator records `client_revoked` first, through a new operation, `revoke_client`. An entry it refuses for its `client` or `returns_to` field no longer stops the revocation. Any other refusal, and an orchestrator that does not answer, delete nothing: a refusal of the person shows the sign-in page, and the rest show the page that says to try again. The web process then deletes, in one transaction, the person's access tokens, refresh tokens, and codes for that client, and the approval. Other people's stay. The client's row stays. An orchestrator that does not answer deletes nothing and the page says to try again. A client's name and where it returns are cut to what the operation takes. Wrong, an entry may stand for a revocation the web database then failed to make, and the person clicks again.
13. **The read-only hints exist.** Pull request 6 gave every tool its hints in commit `1c3c738`. 8a's plan listed them for 8b from an older note. 8b adds `get_screenshot` to the test that checks them. Wrong, nothing is lost.
14. **The authorisation server's document is fixed.** It always lists `registration_endpoint` and `client_id_metadata_document_supported`, whatever Settings holds. Claude uses a metadata document when the server supports one. Wrong, a registering client tries while registration is closed and gets 403 with the reason.
15. **The tests make up a document for Claude's apps.** Anthropic documents Claude Code's metadata document at `https://claude.ai/oauth/claude-code-client-metadata`. It does not say where the document of Claude's web, desktop, and mobile apps is. The tests use `https://claude.ai/oauth/footfall-test-client-metadata` for those. The second trial finds the real one. Wrong, the trial finds it on another host, and the hint in Settings changes as the spec says.
16. **Three questions I settled on 16 December.** All three went as recommended. The Settings hint about `claude.ai` ships in 8b. A client connected before the allow list was set, and not on it, is refused at its next call, code swap, or refresh, and its tokens are not deleted. Both new lines of copy stand as written. Wrong, the same as for rulings 7, 14, and 11.
17. **Registration and first sights are held tighter than the spec says, after a security review.** An IPv6 address is counted by its /64 and an IPv4 address by itself, which is how I read "each address" in the spec. The table of addresses never evicts one that is still inside its hour: when it is full of such addresses, a new address waits until the oldest expires. There is no limit across all addresses, because any such limit is itself a lever that a few addresses could pull. At most 1,000 registered clients that nobody has approved and that were made in the last 24 hours may exist, and registration answers 429 beyond that, so the cap clears itself without waiting for the sweep. The token and revocation endpoints never fetch a document, so a `client_id` that is not stored is an unknown client there. A document is fetched and stored only on the consent page, only for a person who has signed in, and the first sight of a client counts per person, 10 an hour, answering 429 beyond that. First sights and registrations share no window and no cap, so strangers who register cannot shut the way Claude connects. The hourly sweep also deletes a registered or fetched client that nobody has approved within 24 hours, which tightens the spec's 30 days for an unused client, and a fetched client is fetched again on its next use. The counts live in the web process's memory, which is one worker, so a restart forgets them. Wrong, a flood of registrations from many addresses can delay registration for up to a day, and a client that takes a day to be approved connects again.

## Review focus

The five inputs most likely to bite someone that no other test covers. Each has its test in the task that owns the code.

1. A host holding `;`, a space, a quote, a carriage return or line feed, a capital, or a letter outside ASCII, in a redirect address or a document's address. Registration and the fetch refuse each, and none reaches a request line or a Content Security Policy (Task 1 and Task 3).
2. A document's host that resolves to a private, loopback, link-local, shared, or metadata address, alone or beside a public one, and a document that answers with a redirect. The fetch refuses each and makes no second request (Task 3).
3. A document that trickles past 5 seconds, one of 16,385 bytes, and a chunked one past the limit with no length. Each is refused (Task 3).
4. An allow list set after clients connected. A registered client's access token, refresh token, and new request are refused, a listed client keeps working, and clearing the list lets the first back (Task 4).
5. A document or registration that names another address as its `client_id`, asks for `client_credentials` or `implicit`, carries a secret, or asks for a scope Footfall lacks. Each is refused, or its scope ignored (Task 1, Task 3, and Task 5).

---

### Task 1: The rules for a client's metadata

**Files:**
- Create: `footfall/client_metadata.py`, `tests/test_client_metadata.py`
- Modify: `footfall/web/oauth.py`, which imports `LOOPBACK` in place of its own `_LOOPBACK`

**Interfaces:**
- Produces: `LOOPBACK: Final = frozenset({"127.0.0.1", "::1", "localhost"})`, `REDIRECTS_MOST: Final = 10`, `REDIRECT_MOST: Final = 2000`, and `NAME_MOST: Final = 255`.
- Produces: `redirect_fit(uri: str) -> bool`.
- Produces: `class MetadataRefused(ValueError)`, whose `error` is `"invalid_redirect_uri"` or `"invalid_client_metadata"` and whose message is fixed words.
- Produces: `@dataclass(frozen=True) class ClientMetadata` with `name: str` and `redirect_uris: tuple[str, ...]`.
- Produces: `check(metadata: object, *, client_id: str | None = None) -> ClientMetadata`. With `client_id`, the metadata's own `client_id` must equal it.

- [ ] **Step 1: Write the failing tests**

In `tests/test_client_metadata.py`:
- `test_a_fit_redirect_address_passes`: `https://claude.ai/api/mcp/auth_callback`, `https://zed.example:8443/cb?from=footfall`, `https://xn--bcher-kva.example/cb`, `http://localhost:54321/callback`, `http://127.0.0.1/callback`, and `http://[::1]:61999/callback` each pass.
- `test_an_unfit_redirect_address_is_refused`, parametrised (Review focus 1): `https://zed.example;script-src/cb`, `https://zed.example /cb`, `https://zed.example'/cb`, `"https://zed.example\r\n/cb"`, `https://Zed.example/cb`, `https://bücher.example/cb`, `https://zed_x.example/cb`, `https://user@zed.example/cb`, `https://zed.example/cb#here`, `http://zed.example/cb`, `https://10.0.0.1/cb`, `https://[2001:db8::1]/cb`, `https://zed.example:0/cb`, `https://zed.example:65536/cb`, `https://zed.example:/cb`, `https:///cb`, `javascript:alert(1)`, `com.zed.app:/cb`, and `"https://zed.example/" + "a" * 2000` each fail.
- `test_metadata_within_the_rules_is_kept`: `check({"client_name": "Zed", "redirect_uris": ["https://zed.example/cb", "http://localhost/cb"], "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": "none", "scope": "runs admin", "logo_uri": "https://zed.example/logo.png"})` equals `ClientMetadata("Zed", ("https://zed.example/cb", "http://localhost/cb"))`.
- `test_what_is_left_out_takes_footfalls_values`: `check({"redirect_uris": ["https://zed.example/cb"]})` equals `ClientMetadata("", ("https://zed.example/cb",))`.
- `test_metadata_outside_the_rules_is_refused`, parametrised with the error each gets (Review focus 5). `[]` is `invalid_client_metadata`. No addresses, eleven addresses, a string in place of the list, and one unfit address are each `invalid_redirect_uri`. Grant types `["client_credentials"]`, `["implicit"]`, `["refresh_token"]`, and the string `"authorization_code"`; response types `["token"]` and `["code", "token"]`; the methods `client_secret_basic`, `client_secret_post`, and `private_key_jwt`; a `client_secret` of `""`; a `client_secret_expires_at` of `0`; and a `client_name` of `7` or of 256 characters are each `invalid_client_metadata`.
- `test_a_document_must_name_its_own_address`: with `client_id="https://claude.ai/oauth/footfall-test-client-metadata"`, a document naming that address passes. One naming `https://claude.ai/oauth/claude-code-client-metadata`, and one naming none, are refused with `invalid_client_metadata`.
- `test_no_refusal_repeats_what_it_was_given`: each refused case of the two tests above, with `zed-marker-31` in its failing field, gives a message without `zed-marker-31`.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_client_metadata.py -q`
Expected: an error, because `footfall.client_metadata` does not exist.

- [ ] **Step 3: Write the rules**

`redirect_fit` checks the characters first, every one from `!` to `~`. It then splits the address, matches the raw authority against `(?P<host>[a-z0-9.-]+|\[::1\])(?::(?P<port>[1-9][0-9]{0,4}))?` in full, and checks the port is at most 65535. A host in `LOOPBACK` may use `http` or `https`. Any other needs `https` and `validate_host_name(host) == host`. `check` applies ruling 4 in the order of the tests. Its messages are exactly these:
- "The client's metadata must be a JSON object."
- "Give from 1 to 10 redirect addresses. Each must use https, or http on this computer, and a plain host name."
- "Footfall serves only the authorization_code and refresh_token grants and the code response type."
- "Footfall's clients are public and hold no secret. Leave token_endpoint_auth_method out or set it to none."
- "client_name must be text of at most 255 characters."
- "The document's client_id must be the address it was fetched from."

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_client_metadata.py tests/test_web_consent.py tests/test_web_oauth.py -q`
Expected: pass.

- [ ] **Step 5: Commit**

`git commit -m "Hold registrations and metadata documents to one set of rules"`

### Task 2: Allowed clients in Settings

**Files:**
- Create: `footfall/runs/migrations/0015_allowed_clients.py`
- Modify: `footfall/runs/models.py`, `footfall/orchestrator/instance_settings.py`, `footfall/orchestrator/server.py`, `footfall/orchestrator/client.py`, `footfall/web/orchestrator.py`, `footfall/web/admin.py`, `footfall/web/templates/footfall/settings.html`, `tests/web_fakes.py`
- Test: `tests/test_instance_settings.py`, `tests/test_orchestrator_protocol.py`, `tests/test_orchestrator_client_parsing.py`, `tests/test_web_admin.py`, `tests/test_runs_models.py`

**Interfaces:**
- Produces: `InstanceSettings.allowed_clients = models.JSONField(null=True)`, a list of host names.
- Produces, in `instance_settings`: `"allowed_clients"` in `NAMES`, `LABELS["allowed_clients"] = "Allowed clients"`, `Effective.allowed_clients: tuple[str, ...]` with the default `()`, `ALLOWED_CLIENTS_MOST: Final = 20`, and `allowed_clients() -> tuple[str, ...]`, synchronous, what Settings lists now.
- Produces: the operation `{"op": "allowed_clients"}`, which answers `{"hosts": [...]}` to the web process, and `"allowed_clients": [...]` in every answer of `oauth_person`.
- Produces: `OrchestratorClient.allowed_clients() -> tuple[str, ...]`, the same on the web `Protocol`, and `PersonAccess.allowed_clients: tuple[str, ...] = ()`, which only `oauth_person` answers and which it must answer.
- Produces: `FakeOrchestrator.allowed: tuple[str, ...] = ()`, which `allowed_clients` gives and `oauth_person` puts in the person it answers.

- [ ] **Step 1: Write the failing tests**

In `tests/test_instance_settings.py`:
- `test_allowed_clients_take_one_host_on_each_line`: `parse("allowed_clients", "claude.ai\r\nZed.example\n\n", persona_ids=(), organisation=True) == ["claude.ai", "zed.example"]`. `"claude.ai, zed.example"` gives the same.
- `test_allowed_clients_refuse_what_is_not_a_host_name`: `https://claude.ai`, `claude.ai/x`, `*.claude.ai`, `localhost`, `10.0.0.1`, and `claude.ai;x` each raise `SettingsRefused` with "Allowed clients holds '<text>', which is not a host name."
- `test_allowed_clients_refuse_a_host_listed_twice`: `"claude.ai\nCLAUDE.AI"` is refused with "Allowed clients lists 'claude.ai' twice."
- `test_allowed_clients_list_at_most_20_hosts`: `h1.example` to `h20.example` pass. Twenty-one hosts are refused with "Allowed clients must list at most 20 hosts."
- `test_an_allowed_clients_change_names_what_was_added_and_removed`: from `["zed.example"]` to `claude.ai` the entry's detail is "Allowed clients: added claude.ai; removed zed.example".
- `test_clearing_the_allowed_clients_says_any_client`: the detail is "Allowed clients: back to any client" and the stored value is None.

In `tests/test_orchestrator_protocol.py`:
- `test_allowed_clients_answers_what_settings_lists`: with nothing set it answers `()`. With `InstanceSettings(id=1, allowed_clients=["claude.ai", "zed.example"])` it answers `("claude.ai", "zed.example")`.
- `test_oauth_person_answers_the_allowed_clients`: with that row, `(await live.client.oauth_person(2)).allowed_clients == ("claude.ai", "zed.example")`.
- `test_settings_shows_the_allowed_clients_one_on_each_line`: `settings` answers `values["allowed_clients"]` with `set` `"claude.ai\nzed.example"` and source `settings`. With nothing set it is `""` and `default`.
- The count of operations becomes `len(OPERATIONS) == 36` and `len(WEB_OPERATIONS) == 30`.

In `tests/test_orchestrator_client_parsing.py`:
- `test_an_oauth_person_without_the_allowed_clients_is_garbled`: an `oauth_person` reply with every other field and no `allowed_clients`, or with `[7]`, raises `OrchestratorError` with the client's garbled message. A `person` reply needs none.

In `tests/test_web_admin.py`:
- `test_the_agents_section_holds_the_allowed_clients_as_the_mockup_does`: with `set` `"claude.ai\nzed.example"`, the page has `<textarea class="mono-input" id="allowed_clients" name="allowed_clients" rows="3" aria-describedby="allowed_clients-source">` holding both lines, and the hint `<p class="source" id="allowed_clients-source">One host on each line. When it lists hosts, Footfall accepts only clients from them and refuses clients that register themselves. Leave it empty to allow any client. <span class="mono">claude.ai</span> covers Claude Code and Claude's web, desktop, and mobile apps.</p>`.
- `test_saving_the_agents_section_sends_the_allowed_clients`: `change_settings` gets `"allowed_clients": "claude.ai\nzed.example"` beside the two allowances. No other section sends it.
- `test_a_refused_list_keeps_what_was_typed`: after a refusal the textarea holds what the admin typed.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_instance_settings.py tests/test_orchestrator_client_parsing.py tests/test_web_admin.py -q && uv run pytest tests/test_orchestrator_protocol.py -q -k "allowed_clients or oauth_person or settings or operations"`
Expected: failures on the missing name, operation, and field.

- [ ] **Step 3: Write the setting, the operation, and the field**

`parse` splits on commas and white space, drops empty pieces, and passes each through `validate_host_name`. `_describe` uses `_list_change`, and a cleared list says "back to any client". The server's `_settings` gives the list's `set` as one host on each line, where `_text_of` would join with commas. The server adds `allowed_clients` to `oauth_person`'s answer. The client parses `oauth_person` strictly, as Interfaces says. The Agents form gains the textarea after its row of allowances, with the mockup's hint, and `_SECTIONS["agents"]` gains `"allowed_clients"`. Make the migration with `uv run python -m django makemigrations runs --name allowed_clients`, with `DJANGO_SETTINGS_MODULE=footfall.settings`.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_instance_settings.py tests/test_orchestrator_client_parsing.py tests/test_web_admin.py tests/test_runs_models.py -q && uv run pytest tests/test_orchestrator_protocol.py -q -k "allowed_clients or oauth_person or settings or operations"`
Expected: pass, with the migrations matching the models.

- [ ] **Step 5: Commit**

`git commit -m "Let Settings list the clients allowed to connect"`

### Task 3: The orchestrator fetches metadata documents

**Files:**
- Create: `footfall/orchestrator/client_documents.py`, `tests/test_client_documents.py`
- Modify: `footfall/orchestrator/server.py`, `footfall/orchestrator/client.py`, `footfall/web/orchestrator.py`, `tests/orchestrator_fakes.py`
- Test: `tests/test_client_documents.py`, `tests/test_orchestrator_protocol.py`, `tests/test_orchestrator_client_parsing.py`

**Interfaces:**
- Consumes: `client_metadata.check` and `MetadataRefused` from Task 1, and `instance_settings.allowed_clients()` from Task 2.
- Produces, in `client_documents`: `FETCH_SECONDS: Final = 5`, `BODY_MOST: Final = 16 * 1024`, `RAW_MOST: Final = 32 * 1024`, `AGE_LEAST: Final = 300`, and `AGE_MOST: Final = 86400`.
- Produces: `@dataclass(frozen=True) class Document` with `name: str`, `redirect_uris: tuple[str, ...]`, and `max_age: int`, and `class DocumentRefused(Exception)`, whose message is a fixed reason.
- Produces: `type Exchange = Callable[[str, str, bytes], Awaitable[bytes]]` and `async def exchange(address: str, host: str, request: bytes, *, port: int = 443, context: ssl.SSLContext | None = None) -> bytes`, which reads until the server closes or past `RAW_MOST` bytes.
- Produces: `document_url(url: str) -> tuple[str, str]`, the host and the request target, or `DocumentRefused`.
- Produces: `async def fetch(url: str, *, allowed: Collection[str], resolver: Resolver = system_resolver, exchange: Exchange = exchange, within: float = FETCH_SECONDS) -> Document`.
- Produces: the operation `{"op": "client_document", "url": "..."}` for the web process, with `url` a string of 1 to 255 characters. It answers `{"name": ..., "redirect_uris": [...], "max_age": ...}` or refuses with `UNUSABLE_DOCUMENT = "Footfall could not use that client's metadata document."`.
- Produces: `Orchestrator(..., resolver: Resolver = system_resolver, exchange: Exchange = client_documents.exchange)`. `serving` in `tests/orchestrator_fakes.py` takes both, and by default gives a resolver that raises `OSError("tests resolve no names")`.
- Produces: `@dataclass(frozen=True) class ClientDocument` in `footfall/orchestrator/client.py` with `name: str`, `redirect_uris: tuple[str, ...]`, and `max_age: int`, `parse_client_document(reply)`, and `OrchestratorClient.client_document(url: str) -> ClientDocument`, also on the web `Protocol`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_client_documents.py`, `URL = "https://claude.ai/oauth/footfall-test-client-metadata"`. A helper `answers(*addresses)` makes a resolver, `canned(raw)` an exchange that records each call and returns `raw`, and `served(body, *, headers)` the bytes of an HTTP/1.1 response.
- `test_a_document_is_fetched_from_its_vetted_address`: with the resolver answering `93.184.215.14`, a 200 with `Content-Type: application/json; charset=utf-8` and `Cache-Control: max-age=3600`, and a document naming `URL`, Claude, and `https://claude.ai/api/mcp/auth_callback`, `fetch` answers `Document("Claude", ("https://claude.ai/api/mcp/auth_callback",), 3600)`. The exchange was called once, with `"93.184.215.14"`, `"claude.ai"`, and exactly `b"GET /oauth/footfall-test-client-metadata HTTP/1.1\r\nHost: claude.ai\r\nAccept: application/json\r\nAccept-Encoding: identity\r\nUser-Agent: Footfall\r\nConnection: close\r\n\r\n"`.
- `test_an_address_footfall_cannot_fetch_is_refused_before_any_lookup`, parametrised (Review focus 1): `http://claude.ai/x`, `https://claude.ai`, `https://user@claude.ai/x`, `https://claude.ai/x#f`, `https://claude.ai/a/../x`, `https://claude.ai/./x`, `https://claude.ai:8443/x`, `https://10.0.0.1/x`, `https://[::1]/x`, `https://localhost/x`, `https://claude.ai/x y`, `"https://claude.ai/x\r\nHost: zed.example"`, `https://Claude.ai/x`, `https://bücher.example/x`, `https://claude.ai;x/y`, and `"https://claude.ai/" + "a" * 240` each raise `DocumentRefused`, and the resolver is never called. `https://claude.ai:443/x` is fetched with `Host: claude.ai`.
- `test_a_host_off_the_list_is_refused_before_any_lookup`: with `allowed=("claude.ai",)`, `https://zed.example/client.json` is refused and the resolver is never called. With `allowed=()` it is fetched.
- `test_a_host_with_any_address_that_is_not_public_is_refused`, parametrised (Review focus 2): `["10.0.0.5"]`, `["127.0.0.1"]`, `["169.254.169.254"]`, `["100.64.0.1"]`, `["::1"]`, `["fe80::1"]`, `["::ffff:10.0.0.1"]`, and `["93.184.215.14", "192.168.1.9"]` are each refused, and the exchange is never called.
- `test_a_redirect_is_not_followed`: a 302 with `Location: https://claude.ai/other` is refused, and the exchange was called once. 301, 307, 308, 204, 404, and 500 are refused the same way.
- `test_a_document_that_takes_too_long_is_refused` (Review focus 3): an exchange that sends nothing for a second, with `within=0.05`, is refused in under half a second. So is a resolver that takes a second.
- `test_the_limits_are_the_librarys`: `FETCH_SECONDS == oauth2_settings.CIMD_FETCH_TIMEOUT_SECONDS == 5`, `BODY_MOST == oauth2_settings.CIMD_MAX_DOCUMENT_SIZE == 16384`, and the server's operation calls `fetch` with `within` left at its default.
- `test_a_body_over_16_kib_is_refused` (Review focus 3): a document padded with spaces to 16,384 bytes is read. One of 16,385 bytes is refused.
- `test_a_chunked_body_is_held_to_the_same_limit` (Review focus 3): the same two bodies sent chunked, with no `Content-Length`, are read and refused in the same way.
- `test_an_answer_past_32_kib_is_refused`: an exchange that returns `RAW_MOST + 1` bytes is refused.
- `test_an_answer_that_is_not_a_json_object_is_refused`: `Content-Type: text/html`, `Content-Encoding: gzip`, a body of `[]`, a body that is not JSON, and one that is not UTF-8 are each refused.
- `test_a_document_is_held_to_the_rules` (Review focus 1 and 5): a document whose `client_id` is another address, one with grant types `["client_credentials"]`, one with a `client_secret`, and one with the redirect address `https://zed.example;script-src/cb` are each refused.
- `test_the_lifetime_follows_cache_control`: no header gives 86,400, `max-age=10` gives 300, `max-age=999999` gives 86,400, `no-store` gives 300, and `public, max-age=7200` gives 7,200.
- `test_no_document_reaches_the_log`: with `caplog` at DEBUG, a document with `zed-marker-31` in its name and an unfit redirect address is refused. The log names `claude.ai` and the reason, and holds neither `zed-marker-31` nor the address's path.
- `test_the_exchange_speaks_tls_to_the_address_it_is_given`: a TLS server on `127.0.0.1`, with a certificate for `claude.ai` that the test makes with `cryptography` and a context that trusts it, receives exactly the request and sees `claude.ai` as the SNI name. `exchange` returns its answer.
- `test_the_exchange_refuses_a_certificate_for_another_host`: with a certificate for `zed.example` the exchange raises `ssl.SSLCertVerificationError`, and `fetch` turns that into `DocumentRefused`.
- `test_the_exchange_stops_reading_past_32_kib`: a server that sends 40 KiB gives at most `RAW_MOST + 1` bytes.
- `test_the_default_context_checks_certificates`: the context `exchange` makes when given none has `check_hostname`, `verify_mode == ssl.CERT_REQUIRED`, and `minimum_version` at least TLS 1.2.

In `tests/test_orchestrator_protocol.py`:
- `test_client_document_answers_the_document`: an orchestrator served with the test's resolver and exchange answers `ClientDocument("Claude", ("https://claude.ai/api/mcp/auth_callback",), 3600)`.
- `test_client_document_refuses_with_one_message`: an unfit address, a private address, and a 404 each give `OrchestratorRefused(UNUSABLE_DOCUMENT)`.
- `test_client_document_holds_to_the_allowed_clients`: with Settings listing `zed.example`, a document on `claude.ai` is refused and the resolver is never called.
- `test_client_document_checks_its_field`: an empty `url`, one of 256 characters, and a number are refused with the field's message.
- The count becomes `len(OPERATIONS) == 37` and `len(WEB_OPERATIONS) == 31`.

In `tests/test_orchestrator_client_parsing.py`:
- `test_a_client_document_out_of_bounds_is_garbled`: a name of 256 characters, no addresses, eleven, an address that fails `redirect_fit`, and a `max_age` of 299 or 86,401 each raise `OrchestratorError`.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_client_documents.py tests/test_orchestrator_client_parsing.py -q`
Expected: an error, because `footfall.orchestrator.client_documents` does not exist.

- [ ] **Step 3: Write the fetch and the operation**

`fetch` runs everything under `asyncio.timeout(within)`. It calls `document_url`, checks the allow list, calls `resolve_public(host, 443, resolver)`, and calls the exchange with the address it returns. `exchange` opens `asyncio.open_connection(address, port, ssl=context, server_hostname=host)` with `ssl.create_default_context()` when given no context. It reads in pieces until the server closes or it holds more than `RAW_MOST` bytes, and closes the connection either way. Parse the bytes with `http.client.HTTPResponse` over an object whose `makefile` returns them, so chunked bodies are decoded by the standard library. Read at most `BODY_MOST + 1` bytes of body. `HostError`, `OSError`, `ssl.SSLError`, `TimeoutError`, `http.client.HTTPException`, `ValueError`, and `MetadataRefused` each become `DocumentRefused` with a fixed reason, logged at INFO with the host. The server's operation reads `allowed_clients()` through `sync_to_async`.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_client_documents.py tests/test_orchestrator_client_parsing.py tests/test_hosts.py -q && uv run pytest tests/test_orchestrator_protocol.py -q -k "client_document or operations"`
Expected: pass.

- [ ] **Step 5: Commit**

`git commit -m "Fetch clients' metadata documents in the orchestrator"`

### Task 4: Clients connect with metadata documents

**Files:**
- Create: `footfall/web/clients.py`, `tests/test_web_clients.py`
- Modify: `footfall/settings.py`, `footfall/web/consent.py`, `footfall/web/oauth.py`, `footfall/web/oauth_views.py`, `footfall/web/templates/footfall/consent_refused.html`, `tests/oauth_flows.py`, `tests/web_fakes.py`
- Test: `tests/test_web_clients.py`, `tests/test_web_endpoint.py`, `tests/test_web_oauth.py`, `tests/test_web_consent.py`

**Interfaces:**
- Consumes: `OrchestratorClient.allowed_clients`, `PersonAccess.allowed_clients`, and `FakeOrchestrator.allowed` from Task 2, and `client_document` and `ClientDocument` from Task 3.
- Produces, in `clients`: `allowed_hosts(wait: float | None = None) -> tuple[str, ...]`; `listed(client_id: str, hosts: Collection[str]) -> bool`, true when `hosts` is empty or `client_id` is an `https` address whose host is in it; and `client_allowed(application: Application, hosts: Collection[str]) -> bool`, true when `hosts` is empty or the application came from a metadata document and `listed` passes its `client_id`.
- Produces: `clients.FETCH_WAIT: Final = 8.0`, `clients.OrchestratorFetcher` with `fetch(self, client_id: str) -> tuple[dict[str, object], int]`, and `clients.ListedHosts` with `has_permission(self, request: object, client_id: str) -> bool`, which is false when the orchestrator does not answer.
- Produces: `oauth.Validator._person_allows(person_id: int, made: datetime, application: Application) -> bool`.
- Produces, in `tests/oauth_flows.py`: `CLAUDE_DOCUMENT = "https://claude.ai/oauth/footfall-test-client-metadata"`, `CLAUDE_CODE_DOCUMENT = "https://claude.ai/oauth/claude-code-client-metadata"`, and `@dataclass(frozen=True) class Unseen` with `client_id: str`, a client Footfall has not stored yet. `asked`, `approve`, `exchange`, `refresh`, and `connect` take anything with a `client_id`. `connect` takes `redirect_uri: str | None = None`.
- Produces: `FakeOrchestrator.documents: dict[str, ClientDocument]`, which `client_document` gives by address, refusing any other with `UNUSABLE_DOCUMENT`.

- [ ] **Step 1: Write the failing tests**

`tests/test_web_clients.py` and `tests/test_web_endpoint.py` each gain an autouse fixture that clears Django's cache, which holds the library's backoff.

In `tests/test_web_clients.py`:
- `test_the_library_fetches_through_the_orchestrator`: `oauth2_settings.CIMD_ENABLED` is true, `oauth2_settings.CIMD_METADATA_FETCHER is OrchestratorFetcher`, `CIMD_REGISTRATION_PERMISSION_CLASSES` holds only `ListedHosts`, and `DCR_ENABLED` is false.
- `test_a_first_request_fetches_the_document_once`: octocat signed in, a GET of the consent page for `CLAUDE_DOCUMENT` answers 200 with "Connect <span class=\"mono\">claude.ai</span> to Footfall" and "It calls itself Claude.". `client_document` was called once with `CLAUDE_DOCUMENT`. The stored application is public, came from a metadata document, is named Claude, and returns to `https://claude.ai/api/mcp/auth_callback`.
- `test_a_document_is_fetched_again_once_its_lifetime_has_passed`: with `cimd_expires_at` moved into the past and the fake's document renamed Claude Two, the next request fetches again and the page says "It calls itself Claude Two.".
- `test_a_refused_document_leaves_an_unknown_client`: with no document in the fake the page is 8a's page of fixed copy with status 400, and no application is stored.
- `test_a_client_off_the_list_is_told_so_and_nothing_is_fetched`: with `allowed=("zed.example",)`, a GET and a POST for `CLAUDE_DOCUMENT` each answer 403 with "An admin has listed the apps that may connect to this Footfall. This app is not on the list.", and `client_document` is never called. A client made by hand gets the same page.
- `test_the_permission_check_refuses_when_the_orchestrator_does_not_answer`: `ListedHosts().has_permission(None, CLAUDE_DOCUMENT)` is false with the fake down, true with an empty list, and true with `claude.ai` listed.
- `test_a_consent_page_without_the_orchestrator_is_unavailable`: with the fake down the page answers 503 and nothing is fetched.
- `test_the_list_stops_clients_already_connected_and_clearing_it_lets_them_back` (Review focus 4): octocat connects Claude by its document and a client made by hand. With `allowed=("claude.ai",)`, the hand-made client's access token gets 401 at `/mcp`, its refresh gets `invalid_grant`, and its consent page answers 403. Claude's token still calls a tool and its refresh still works. With `allowed=()` again the hand-made client's access token calls a tool.
- `test_the_fetcher_raises_only_the_librarys_error_with_fixed_words`: with the fake refusing, down, and taking longer than `FETCH_WAIT`, `OrchestratorFetcher().fetch(CLAUDE_DOCUMENT)` raises `CIMDError` each time, with one of two fixed messages. Patch `FETCH_WAIT` to 0.05 for the last.
- `test_the_fetcher_gives_the_library_only_what_was_checked`: its dictionary has exactly the keys `client_id`, `client_name`, `redirect_uris`, `grant_types`, and `token_endpoint_auth_method`, with `["authorization_code"]` and `"none"`, and the lifetime is the fake's 3,600.

In `tests/test_web_endpoint.py`, the second trial's flow:
- `test_claude_connects_through_its_metadata_document_and_calls_a_tool`: with `allowed=("claude.ai",)` and the fake's document for `CLAUDE_DOCUMENT`, `connect(client, orchestrator, Unseen(CLAUDE_DOCUMENT))` answers tokens. `client_document` was called once across the page, the approval, and the swap. A `tools/call` of `list_apps` with the access token answers a result that is not an error, and the orchestrator's `apps` call names octocat. The approval's client is the stored application.
- `test_claude_code_connects_through_its_documented_metadata_document`: with the fake's document for `CLAUDE_CODE_DOCUMENT` naming Claude Code with `http://localhost/callback` and `http://127.0.0.1/callback`, and a lifetime of 7,200, `connect(..., redirect_uri="http://localhost:54321/callback")` answers tokens, and the page said "Connect an app on this computer to Footfall".
- `test_tools_list_lists_the_eight_tools_with_their_hints` also asserts `hints["get_screenshot"]["readOnlyHint"] is True`.

In `tests/test_web_oauth.py`:
- `test_the_authorisation_server_metadata` adds `"client_id_metadata_document_supported": true` to the exact document.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_web_clients.py tests/test_web_endpoint.py tests/test_web_oauth.py -q`
Expected: failures on the missing module and settings.

- [ ] **Step 3: Write the fetcher, the checks, and the settings**

`OAUTH2_PROVIDER` gains `"CIMD_ENABLED": True`, `"CIMD_METADATA_FETCHER": "footfall.web.clients.OrchestratorFetcher"`, and `"CIMD_REGISTRATION_PERMISSION_CLASSES": ("footfall.web.clients.ListedHosts",)`. The fetcher asks through `async_to_sync` under `asyncio.timeout(FETCH_WAIT)`, as `oauth.allowed_person` does. Its two messages are "The orchestrator refused the client's metadata document." and "The orchestrator did not answer about the client's metadata document.". `ConsentView.dispatch` checks `listed` against `allowed_hosts()` before anything else, and renders `consent_refused.html` with `unlisted` and status 403 and `no-store` when it fails. The template keeps 8a's words for every other case. `_person_allows` also refuses when `client_allowed(application, access.allowed_clients)` fails, and `validate_code` and `validate_refresh_token` pass it `client`. `caller_for` refuses in the same way after it asks about the person. The authorisation server's document gains `"client_id_metadata_document_supported": True`.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_web_clients.py tests/test_web_endpoint.py tests/test_web_oauth.py tests/test_web_consent.py -q`
Expected: pass. If the library's own `full_clean` refuses an address that ruling 4 accepts, stop and report it.

- [ ] **Step 5: Commit**

`git commit -m "Let clients connect with their metadata documents"`

### Task 5: Clients that register themselves

**Files:**
- Modify: `footfall/web/clients.py`, `footfall/web/urls.py`, `footfall/web/oauth_views.py`
- Test: `tests/test_web_clients.py`, `tests/test_web_oauth.py`

**Interfaces:**
- Consumes: `client_metadata.check` from Task 1, and `allowed_hosts` and `tests/oauth_flows.py`'s `Unseen` from Task 4.
- Produces: `clients.REGISTRATIONS_AN_HOUR: Final = 10`, `clients.REGISTRATION_MOST: Final = 16 * 1024`, and `class Window` with `__init__(self, most: int, seconds: float, *, addresses_most: int = 10_000, clock: Callable[[], float] = time.monotonic)` and `admit(self, address: str) -> float`, which counts the address and answers 0, or answers the seconds until it may and counts nothing.
- Produces: `clients.registrations() -> Window`, made once by `functools.cache` with 10 an hour, and `clients.register(request: HttpRequest) -> HttpResponse`, exempt from CSRF and POST only, routed at `oauth/register`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_web_clients.py`, with an autouse fixture that calls `clients.registrations.cache_clear()`:
- `test_a_client_registers_itself`: a POST of JSON with the name Zed, `https://zed.example/cb`, both grant types, `code`, `none`, and the scope `runs admin`, from `198.51.100.7`, answers 201 with `Cache-Control: no-store` and exactly `client_id`, `client_id_issued_at`, `client_name` Zed, `redirect_uris`, `grant_types` `["authorization_code", "refresh_token"]`, `response_types` `["code"]`, and `token_endpoint_auth_method` `none`. The stored application is public, came from registration, and has no user. No access token was made.
- `test_a_registered_client_connects`: `connect(client, orchestrator, Unseen(registered_id), redirect_uri="https://zed.example/cb")` answers tokens.
- `test_a_registration_with_no_method_is_public`: leaving `token_endpoint_auth_method` out answers 201 with `none`.
- `test_a_registration_that_wants_a_secret_is_refused`: `client_secret_basic`, `client_secret_post`, and `private_key_jwt` each answer 400 with `invalid_client_metadata`, and no application is stored.
- `test_a_registration_outside_the_rules_is_refused` (Review focus 1 and 5): the redirect address `https://zed.example;script-src/cb` answers 400 with `invalid_redirect_uri`. Grant types `["client_credentials"]` and `["implicit"]`, and response types `["token"]`, answer 400 with `invalid_client_metadata`. No body repeats what was sent.
- `test_a_body_that_is_not_a_json_object_is_refused`: a form, `[]`, and text that is not JSON answer 400 with `invalid_client_metadata`. A body of 16,385 bytes answers 413.
- `test_the_eleventh_registration_in_an_hour_gets_429`: ten from `198.51.100.7` answer 201. The eleventh answers 429 with `Retry-After` from 3,590 to 3,600 and stores nothing. One from `198.51.100.8` answers 201.
- `test_the_window_admits_an_address_again_after_an_hour`: a `Window(10, 3600)` on a fake clock admits ten at once, answers 3,600 to the eleventh, still refuses at 3,599 seconds, and admits at 3,600.
- `test_a_full_table_refuses_new_addresses_and_never_resets_a_live_count`: with `addresses_most=2`, a third address waits until the first one's hour ends. Trying again leaves the first two counts as they were.
- `test_registration_is_closed_while_settings_lists_clients`: with `allowed=("claude.ai",)` a valid registration answers 403 with `access_denied` and "An admin has listed the clients that may connect to this Footfall, so clients cannot register themselves.". Nothing is stored and the window counts nothing.
- `test_registration_takes_only_post`: GET answers 405.
- `test_no_registration_reaches_the_log`: with `caplog` at DEBUG, a registration named `zed-marker-31` leaves no `zed-marker-31` in the log.

In `tests/test_web_oauth.py`:
- `test_every_route_is_footfalls_own` drops `/oauth/register` from its addresses that answer 404 and asserts a GET of it answers 405.
- `test_the_authorisation_server_metadata` adds `"registration_endpoint": "https://footfall.example/oauth/register"`.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_web_clients.py tests/test_web_oauth.py -q`
Expected: failures on the missing route.

- [ ] **Step 3: Write the view and the window**

The view checks, in order: the allow list, then the window by `request.META["REMOTE_ADDR"]`, then a `Content-Length` of at most `REGISTRATION_MOST`, the media type `application/json`, and the body through `check`. It stores the application with the library's own `client_id` and `full_clean(exclude=["client_secret"])`. Errors are JSON with `error` and a fixed `error_description`, and every answer has `Cache-Control: no-store`. The 429's description is "This address has registered 10 clients in the last hour. Try again later.". `Window` keeps a deque of times for each address in an `OrderedDict`, behind a lock, as `stdmcp`'s `Limiter` does.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_web_clients.py tests/test_web_oauth.py tests/test_web_endpoint.py -q`
Expected: pass.

- [ ] **Step 5: Commit**

`git commit -m "Let clients register themselves, 10 an hour from each address"`

### Task 6: Approved clients on the Tokens page

**Files:**
- Create: `footfall/web/migrations/0004_clientapproval_returns_used.py`, `footfall/runs/migrations/0016_client_revoked.py`
- Modify: `footfall/web/models.py`, `footfall/web/consent.py`, `footfall/web/oauth.py`, `footfall/web/tokens.py`, `footfall/web/urls.py`, `footfall/web/templates/footfall/tokens.html`, `footfall/web/admin.py`, `footfall/runs/models.py`, `footfall/client_approvals.py`, `footfall/orchestrator/server.py`, `footfall/orchestrator/client.py`, `footfall/web/orchestrator.py`, `tests/web_fakes.py`
- Test: `tests/test_web_tokens.py`, `tests/test_web_consent.py`, `tests/test_web_endpoint.py`, `tests/test_client_approvals.py`, `tests/test_orchestrator_protocol.py`, `tests/test_web_admin.py`, `tests/test_runs_models.py`

**Interfaces:**
- Consumes: `oauth.client_name`, `oauth.forget_tokens_of`'s three models, and `tests/oauth_flows.py`'s `connect`.
- Produces: `ClientApproval.returns_to = models.CharField(max_length=253, blank=True, default="")`, empty for this computer, and `ClientApproval.last_used_at = models.DateTimeField(null=True)`.
- Produces: `oauth.USE_EVERY: Final = timedelta(minutes=1)`. `caller_for` sets the approval's `last_used_at` with one conditional update when it is empty or older than that.
- Produces: `AuditEvent.Action.CLIENT_REVOKED = "client_revoked"`, `client_approvals.revoke(person: Person, *, client: str, returns_to: str, now: datetime) -> None`, and `_ACTIONS["client_revoked"] = "Client revoked"`.
- Produces: the operation `{"op": "revoke_client", "by": ..., "client": ..., "returns_to": ...}` for the web process, with the fields `approve_client` checks, answering `{}`, and `OrchestratorClient.revoke_client(by: int, *, client: str, returns_to: str) -> None`, also on the web `Protocol` and the fake.
- Produces: `tokens.revoke_client(request: HttpRequest, approval: int) -> HttpResponse`, POST only, routed at `tokens/clients/<int:approval>/revoke`, and `_NO_SUCH_CLIENT: Final = "There is no such client."`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_web_consent.py`:
- `test_an_approval_keeps_where_the_client_returns`: an approval of Claude keeps `claude.ai`. One of Claude Code on `http://localhost:54321/callback` keeps `""`.

In `tests/test_web_endpoint.py`:
- `test_a_call_marks_the_approval_used_at_most_once_a_minute`: the first call sets `last_used_at`. A call 30 seconds later leaves it. One 61 seconds after the first moves it.

In `tests/test_web_tokens.py`, with `allowance_most = "7.50"`:
- `test_the_page_lists_approved_clients_as_the_mockup_does`: octocat's approval of Claude, returning to `claude.ai`, for start and read, every repository, $3.25, approved 2 Dec 2026 at 09:00 UTC, and last used 10 Dec 2026 at 11:40 UTC, and of Claude Code, returning to this computer, with `acme/shop`, $9.00, approved 8 Dec 2026, never used. Under `<h2 id="clients-h">Approved clients</h2>` and "Agents you approved when they asked to sign in, such as Claude.", Claude Code's row comes first and shows "this computer", `<span class="mono">acme/shop</span>`, "$7.50", "8 Dec", and "Never". Claude's row shows `<th scope="row" class="full">Claude</th>`, `<span class="mono">claude.ai</span>`, "Start and read runs", "Every repository you can read", "$3.25", "2 Dec", "10 Dec 11:40", and a form posting to `/tokens/clients/<id>/revoke` with `aria-label="Revoke Claude"`.
- `test_a_read_approval_shows_no_allowance`: its allowance cell says "None".
- `test_a_person_with_no_approved_clients_is_told_so`: the section says "No clients yet.".
- `test_only_the_persons_own_approvals_are_listed`: another person's approval is not on octocat's page.
- `test_revoking_a_client_ends_its_access_and_keeps_others`: octocat connects Claude. Person 7 holds an approval, an access token, and a refresh token for Claude, made as rows. Octocat's revoke answers 303 to `/tokens`. Octocat's access tokens, refresh tokens, codes, and approval for Claude are gone, and `oauth.caller_for` refuses the old token. Person 7's remain. The application remains. `revoke_client` was called with `{"by": OCTOCAT, "client": "Claude", "returns_to": "claude.ai"}`.
- `test_revoking_an_app_on_this_computer_says_so`: `revoke_client` gets `returns_to` "this computer".
- `test_revoking_a_client_that_is_not_the_persons_finds_none`: person 7's approval id, 0, and `2**63` each answer 404 with "There is no such client.", delete nothing, and call nothing.
- `test_revoking_without_the_orchestrator_deletes_nothing`: with the fake down the answer is 503 and every token remains.
- `test_a_refused_person_who_revokes_is_sent_to_sign_in`: with `revoke_client` refused with `NO_ACCESS`, the sign-in page answers 403 and every token remains.
- `test_the_forms_need_the_csrf_token` also posts the revoke form without one and gets 403.

In `tests/test_client_approvals.py`:
- `test_a_revocation_names_the_client_and_where_it_returned`: `revoke(person, client="Claude", returns_to="claude.ai", now=NOW)` records `client_revoked` for the person and their login, with the detail "Claude, returning to claude.ai".

In `tests/test_orchestrator_protocol.py`:
- `test_revoke_client_records_the_revocation`: the entry above, made through the socket for person 2.
- `test_revoke_client_refuses_a_refused_person`: `NO_ACCESS`, and no entry.
- `test_revoke_client_checks_its_fields`: an empty client, one of 65 characters, one with a control character, an empty `returns_to`, and one of 254 characters are each refused with the field's message.
- The count becomes `len(OPERATIONS) == 38` and `len(WEB_OPERATIONS) == 32`.

In `tests/test_web_admin.py`:
- `test_the_audit_log_names_a_revoked_client`: a `client_revoked` entry shows as "Client revoked".

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_web_tokens.py tests/test_web_consent.py tests/test_web_endpoint.py tests/test_client_approvals.py tests/test_web_admin.py -q`
Expected: failures on the missing fields, route, and operation.

- [ ] **Step 3: Write the fields, the section, and the revocation**

`ConsentView.form_valid` keeps `oauth.returns_to(uri) or ""`. `_render` adds the person's approvals, newest first, when the tokens are listed. A row's allowance is `min(approval.allowance_usd, Decimal(view.allowance_most))` with two places, or "None" for a read approval. The section sits between Agent tokens and Make a token, as the mockup has it. `revoke_client` finds the approval by its id and the person, asks the orchestrator, then deletes in `transaction.atomic()`. Make both migrations with `makemigrations`.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_web_tokens.py tests/test_web_consent.py tests/test_web_endpoint.py tests/test_client_approvals.py tests/test_web_admin.py tests/test_runs_models.py -q && uv run pytest tests/test_orchestrator_protocol.py -q -k "revoke_client or operations"`
Expected: pass.

- [ ] **Step 5: Commit**

`git commit -m "List approved clients on the Tokens page and let people revoke them"`

### Task 7: The hourly sweep of unused clients

**Files:**
- Modify: `footfall/web/clients.py`, `footfall/web/server.py`, `footfall/__main__.py`
- Test: `tests/test_web_clients.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `ClientApproval.last_used_at` from Task 6.
- Produces: `clients.UNUSED_FOR: Final = timedelta(days=30)` and `clients.sweep(now: datetime | None = None) -> int`, which deletes the clients of ruling 10, then the library's expired tokens and codes, and answers how many clients it deleted.
- Produces: `async def serve(config: uvicorn.Config, *, every: float = 3600.0, sweep: Callable[[], object] | None = None) -> None` in `footfall/web/server.py`. It serves Uvicorn and, beside it, sweeps once at the start and then every `every` seconds until Uvicorn stops. `None` means `clients.sweep`, imported when it first runs. `_web` calls `asyncio.run(serve(web_config()))`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_web_clients.py`, with `NOW` fixed and each row's `created` set by an update:
- `test_a_client_unused_for_30_days_goes_with_what_it_holds`: a registered client made 31 days ago, with an approval given and last used 31 days ago and a refresh token made 31 days ago, is deleted with both. `sweep(NOW)` answers 1.
- `test_a_client_used_within_30_days_stays`, parametrised: a client made 31 days ago stays when, 29 days ago, an access token was made, a refresh token was made, a code was made, an approval was given, or an approval was used.
- `test_an_approved_registration_stays_for_30_days`: an approved one made and approved 29 days ago stays. One made and approved 31 days ago goes.
- `test_a_registration_nobody_approved_goes_after_24_hours`: one made 23 hours ago stays. One made 25 hours ago goes, unless someone approved it.
- `test_a_fetched_client_unused_for_30_days_goes_and_is_fetched_again`: a client from `CLAUDE_DOCUMENT` made 31 days ago goes. The next consent page fetches its document again.
- `test_a_fetched_client_nobody_approved_goes_after_24_hours`: as for a registration, a fetched client made 25 hours ago that nobody approved goes.
- `test_a_client_made_by_hand_is_never_swept`: one made 400 days ago stays.
- `test_the_sweep_deletes_expired_codes`: a code whose expiry has passed goes, and a live one stays.

In `tests/test_cli.py`:
- `test_the_web_process_sweeps_when_it_starts_and_every_hour`: `serve(config, every=0.01, sweep=count)`, with `uvicorn.Server.serve` replaced by a coroutine that waits until `count` has run three times, returns, and leaves the count still after a further 0.05 seconds.
- `test_a_failed_sweep_is_logged_by_its_class_and_the_next_still_runs`: a sweep that first raises `DatabaseError("/srv/zed-marker-31")` logs a warning naming `DatabaseError` without `zed-marker-31`, and the next sweep runs.
- `test_the_sweep_runs_once_an_hour`: `inspect.signature(serve).parameters["every"].default == 3600`.
- `test_the_web_process_serves_its_config_when_both_are_set` still passes unchanged.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_web_clients.py tests/test_cli.py -q -k "sweep or swept or unused or new_registration or serves"`
Expected: failures on the missing functions.

- [ ] **Step 3: Write the sweep and the task beside Uvicorn**

`sweep` selects applications whose `registration_source` is registration or a metadata document and whose `created` is before `now - UNUSED_FOR`, and excludes, with `Exists`, any with an access token, refresh token, or code made since then, or an approval given or used since then. It deletes them, then calls the library's `clear_expired`. `serve` runs each sweep through `sync_to_async` in a function that calls `close_old_connections()` before and after. It catches any exception from a sweep and logs its class alone at WARNING. It cancels the task when Uvicorn's `serve` returns.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_web_clients.py tests/test_cli.py -q`
Expected: pass.

- [ ] **Step 5: Commit**

`git commit -m "Delete clients unused for 30 days once an hour"`

### Task 8: The documents

**Files:**
- Modify: `docs/architecture.md`, `docs/security.md`, `docs/using-footfall.md`, `docs/configuration.md`, `docs/diagrams/connect.svg` and its built copies, `CHANGELOG.md`, `AGENTS.md` (the layout table), and `docs/design.md` only where a line has become wrong
- Test: `tests/test_docs_story.py`, `tests/test_doc_links.py`, and the documentation tests that already run

- [ ] **Step 1: Change the diagram**

Step 2 of `docs/diagrams/connect.svg` gains "The first time, the orchestrator fetches the client's metadata document." Its alt text in `architecture.md` says the same. Run `python3 docs/diagrams/build.py`.

- [ ] **Step 2: Write the changes**

- **architecture.md:** "The OAuth server" names the sixth route, `/oauth/register`, and says the library's registration views are not routed. A new paragraph, "How a client connects", covers the metadata document, the `client_document` operation and what it refuses, the library's backoff of a minute after a failed fetch, registration and its limit, the allow list and the five places it applies, the sweep, and revoking from the Tokens page. The sentence "No client can connect until Footfall lets one register itself." goes.
- **security.md:** a new section, "OAuth clients", says what the fetch can reach: public addresses on port 443, no redirect, 5 seconds, and 16 KiB. It says what registration allows, that clients hold no secret, and what the allow list refuses. "What Footfall keeps" gains registered and fetched clients, swept after 30 days unused. The table of what each container holds gives the orchestrator the clients' metadata documents.
- **using-footfall.md:** "Tokens" gains a paragraph on approved clients and revoking one. "Connecting an app" drops the sentence that no app can connect yet. "Settings" says Agents also holds the allowed clients, and what an empty list means.
- **configuration.md:** the Settings table gains "Allowed clients | Any client |". "What Footfall never logs" gains clients' metadata documents, registrations, OAuth tokens, and codes.
- **AGENTS.md:** the layout table names `client_metadata.py`.
- **CHANGELOG.md, under Added:** `- Claude and other OAuth clients connect by themselves, with a client ID metadata document that the orchestrator fetches or by registering. Each address may register 10 clients an hour.`, `- Settings can list the clients allowed to connect. Footfall then accepts metadata documents only from those hosts and refuses registration.`, and `- The Tokens page lists the clients each person approved. Revoking one ends its access at once. Clients unused for 30 days are deleted.`

- [ ] **Step 3: Check the voice**

Run `python3 -I "$V" --register docs` on each changed document, and `python3 -I "$V" --register ui` on the new interface text in `settings.html`, `tokens.html`, `consent_refused.html`, `tokens.py`, `clients.py`, and `client_metadata.py`. Expected: no errors. Read each changed sentence back against the skill.

- [ ] **Step 4: Run the documentation tests and the hooks**

Run: `uv run pytest tests/test_docs_story.py tests/test_doc_links.py -q && SKIP=pytest uv run pre-commit run --all-files`
Expected: pass.

- [ ] **Step 5: Commit**

`git commit -m "Describe how clients connect in the documents"`
