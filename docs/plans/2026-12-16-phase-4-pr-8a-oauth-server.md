# OAuth server and consent implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A person approves an OAuth client on Footfall's consent page. The client gets tokens bound to the MCP endpoint. The endpoint takes those tokens as it takes agent tokens.

**Architecture:** django-oauth-toolkit 3.4.2 runs the authorisation server in the web process. A new Django app, `people`, gives the library its user model, keyed by the GitHub id. Middleware sets `request.user` from the session. Footfall routes its own subclasses of the library's views and serves the two metadata documents itself. A validator of Footfall's own holds the rules the spec fixes: redirect addresses, scopes, the resource, and the 30-day lapse of refresh tokens. The orchestrator records each approval and each OAuth caller's use through two new operations. Its hourly check covers people who used OAuth in the last 30 days. Runs a client starts keep the client's name. A client cannot approve a run an agent token started.

**Tech stack:** Python 3.12, Django 6.0, django-oauth-toolkit 3.4.2 with oauthlib, `stdmcp`, pytest.

**Spec:** [docs/specs/2026-12-10-phase-4-agents-design.md](../specs/2026-12-10-phase-4-agents-design.md), the sections "The endpoint", "Agent tokens", "Signing in with OAuth", "Confirming a costly run", "Pages", "Dependencies and packaging", and pull request 8 under "The pull requests". [docs/design.md](../design.md) under "Accounts and access" and "Data and retention". The approved mockups [consent.html](../design/mockups/consent.html), [consent-local.html](../design/mockups/consent-local.html), [runs.html](../design/mockups/runs.html), and [run.html](../design/mockups/run.html) fix the look and the copy.

Pull request 8 is two. This plan is 8a: the library, the Person model, sign-in's return, the consent page, tokens, the endpoint's half, and the metadata documents. 8b brings Client ID Metadata Documents with the orchestrator's fetch, Dynamic Client Registration with its rate limit and clean-up, the allow list in Settings, approved clients on the Tokens page, and the read-only hints. In 8a clients exist only as rows the tests make. No real client can connect until 8b. The second trial waits for 8b.

## Global constraints

- django-oauth-toolkit is pinned at `==3.4.2`. Django stays at 6.0. I approved downloading it and its dependencies from PyPI on 16 December 2026. Lock with `uvx --offline uv@0.13.13 lock`. Never use the laptop's own uv, and never upgrade it. No other new dependency, for running or for development.
- Tokens are stored only as checksums. PKCE uses S256 only. Redirect addresses match exactly, except that a loopback callback's port is ignored. `http` is allowed only for `127.0.0.1`, `::1`, and `localhost`. Responses carry the issuer. Tokens are issued only for `https://<domain>/mcp`.
- An access token lasts an hour. A refresh token rotates each time it is used and lapses after 30 days unused. A refresh token used twice revokes every token descended from it, with no grace period. An authorisation code lasts 60 seconds.
- The consent page shows the client's name, the host it returns to, the scope, the repositories, and the allowance. A loopback host is "this computer". The allowance starts at the instance's default and never goes above the cap. Deny is the first button and sends no `allow` field. Approve sends `allow=yes`. Every approval goes in the audit log.
- Only an OAuth client approves a run through the client. A run started with an agent token is approved only on its page.
- Nothing in 8a routes an address that 8b must close. The library's registration, introspection, application management, and OpenID Connect views are never routed.
- The web container stays off the internet. Nothing in 8a makes an outbound request.
- Never log a token, a code, a verifier, a checksum, or a digest. Only the runner talks to Docker. No secret enters a container.
- Run everything with `uv run`. Run the focused tests locally. CI runs the full suite.
- Interface text, documentation, the changelog, and commit messages are in British English, in sentence case, and free of em and en dashes. They are written with the writing-voice skill and checked with its `voice_audit.py`. On the laptop that is `V="/Users/aa/Library/Application Support/Claude/local-agent-mode-sessions/d0dfd490-3dba-4c54-b00a-b01802103e40/dafeee61-cf56-45c5-996b-e343dd24d30c/rpm/plugin_01VDnNEwZhrcKWYBYxNdJqzh/skills/writing-voice/scripts/voice_audit.py"`.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.
- Test values never coincide with a default: a default allowance of $3.25 and a cap of $7.50, never $5, $10, or $12. Loopback ports are 54321 and 61999. The verifier is `"footfall-test-verifier-" + "k" * 41`, 64 characters.

## Decisions the spec leaves open

These are rulings made while planning. Each says what it costs if it is wrong.

1. **Where the code lives.** The Person model is in `footfall/web/people/`, a Django app with the label `people`. `footfall/web/oauth.py` holds the rules, the validator, and the token helpers. `footfall/web/consent.py` holds the consent page and `footfall/web/oauth_views.py` the token, revocation, and metadata views. On the orchestrator's side `footfall/client_approvals.py` sits beside `agent_tokens.py`. Wrong, files move.
2. **Footfall routes only its own views.** The routes are `/oauth/authorize`, `/oauth/token`, `/oauth/revoke`, `/.well-known/oauth-authorization-server`, and `/.well-known/oauth-protected-resource/mcp`. The library's URL module is never included. Every routed view is a class or function in `footfall`, so a test can prove no library view is reachable. The server class is oauthlib's `WebApplicationServer`, which serves only the code and refresh grants. Clients are public and use PKCE, so the token endpoint's only authentication method is `none` until 8b. Wrong, 8b adds routes rather than removing them.
3. **Footfall serves the metadata documents itself.** Two small views return the exact documents the tests pin. The library's own discovery view belongs to OpenID Connect, which 8a does not turn on. Wrong, two views duplicate what a later version of the library may serve. Alasdair approved this on 16 December 2026.
4. **The scopes are `runs` and `read`, and `runs` is the default.** A scope Footfall does not know is dropped, and a request left with none gets `runs`. A request that names only `read` is offered only Read runs, and the page then has no allowance field. The person's choice is checked against `runs` and `read` only. Wrong, a client that asks for a scope of its own gets `runs` once the person has seen it.
5. **The orchestrator checks and records each approval first.** A new operation, `approve_client`, checks the scope, the repositories, and the allowance as `make_token` does and writes a `client_approved` entry. The web process then keeps the approval in `ClientApproval`, one row for each person and client, and the latest approval governs every token of that client. Only then does the library issue the code. A refusal shows the form again with the reason. Deny writes nothing. Wrong, an approval whose code the library then fails to issue stays in the log with no token.
6. **The consent page is always shown.** `ConsentView` never reads `approval_prompt` or `prompt` and never skips the page. Its own Content Security Policy adds the redirect address's origin to `form-action`, because Chrome applies `form-action` to the redirect that follows the form. An error that cannot go back to the client shows a page of fixed copy, never the library's description. Wrong, the `form-action` exception moves. Alasdair approved it on 16 December 2026, on the consent page alone and only for the redirect address's origin.
7. **Sign-in returns through the session.** Only the consent page keeps a return address, under `sign_in_next`. The callback returns there when it is a path on Footfall of at most 4,096 characters, and to `/` otherwise. The theme toggle's check becomes one helper, `chrome.local_path`, that both use. A new session made by the consent page lasts the sign-in's 10 minutes. Wrong, the person lands on Runs and must start the connection again.
8. **Footfall's own rule matches redirect addresses.** `oauth.redirect_allowed` compares scheme, host, port, path, and query exactly, and refuses a fragment or user information. `http` is allowed only for `127.0.0.1`, `[::1]`, and `localhost`, and for those the port is ignored on both sides. `localhost` and `127.0.0.1` never stand in for each other. The library's own rule allows extra query parameters and does not treat `localhost` as loopback, so the validator replaces it. Wrong, a client that registers one loopback name and calls back on the other must register both.
9. **The library's settings come from 3.4.2 itself.** Task 1 reads the installed `oauth2_provider/settings.py` and fills the ledger below. Where 3.4.2 has no setting for a value of the spec, Footfall's fallback in the ledger applies and a test pins the behaviour either way. Storing tokens only as checksums has no fallback: if 3.4.2 cannot, stop and report. Wrong, a setting's name changes in one place.
10. **A missing `resource` means the endpoint.** A request without one is for `https://<domain>/mcp`, the only resource Footfall serves. Any other value is refused with `invalid_target` at the consent page and at the token endpoint. If 3.4.2 records a token's resource, the endpoint compares it too. Wrong, a client that sends no resource still gets a token it can use only at `/mcp`.
11. **The person is checked wherever a token is used.** The endpoint, the code exchange, and a refresh each ask the orchestrator through a new operation, `oauth_person`. It answers as `person` does and records the person's use of OAuth at most once a minute. A refused or unknown person's OAuth tokens and codes are deleted, their sessions end, and the request fails. Their approvals stay for the Tokens page to list in 8b. Wrong, each swap of a code and each refresh costs one needless call to the orchestrator.
12. **A refusal voids every OAuth token issued before it.** Each refusal, by a sign-in, a check, a revocation of the App's authorisation, or the App's removal, sets `runs.Person.oauth_void_before` to its time and clears `oauth_used_at`. A token or refresh token made before that time is refused and deleted even after the person is let back in. The hourly check covers anyone with `oauth_used_at` in the last 30 days. Wrong, a person let back in connects their client once more.
13. **A client cannot answer for a run an agent token started.** `approve` and `drop` through a client refuse a run with a token's name, with `approval.ON_ITS_PAGE`. The task store never asks about such a run. This lands in 8a because 8a makes the client's path reachable. Wrong, the refusal and its test move to 8b.
14. **A run a client starts carries the client's name.** `Run.client_name` sits beside `token_name`, and a start names one or neither, never both. A client with no allowance is judged against $0, as a token is. The Runs list says "through Claude" and a run's page "Started by octocat through Claude", as the mockups show. The notice and the agent's message say "the client's allowance". The audit detail says ", with the client Claude". Wrong, copy changes in three places. Alasdair approved the three copy additions on 16 December 2026: the notice's "the client's allowance" (this ruling), the read-only page with no allowance field (ruling 4), and the page for a callback Footfall cannot use (ruling 6).
15. **One list of apps serves every process.** `INSTALLED_APPS` gains `django.contrib.contenttypes`, `django.contrib.auth`, `footfall.web.people`, and `oauth2_provider`. The web process migrates those four and `web` into its own database. The orchestrator still migrates only `runs`. The tests copy a web database migrated once for the session. Wrong, the web tests run slower or the run database gains tables.
16. **Housekeeping.** The library's loggers are held at WARNING from `WebConfig.ready()`. Expired tokens and codes are deleted where expired sessions are: when the web process starts and at each sign-in. mypy reads the library through overrides, not stub packages, which would be new dependencies. The signed-cookie check ends in a test that pins what it found.

### The ledger of the library's settings

Task 1 fills the third column from 3.4.2's `DEFAULTS`. Task 4 and Task 5 set the values.

| What the spec asks | Value | Setting in 3.4.2 | Footfall's fallback |
|---|---|---|---|
| Access token's life | 3,600 seconds | | `ACCESS_TOKEN_EXPIRE_SECONDS` | none needed |
| Code's life | 60 seconds | | `AUTHORIZATION_CODE_EXPIRE_SECONDS` | none needed |
| Refresh rotates on each use | on | | `ROTATE_REFRESH_TOKEN` | none needed |
| Reuse revokes the family | on | | `REFRESH_TOKEN_REUSE_PROTECTION` | stop and report |
| No grace period | 0 seconds | | `REFRESH_TOKEN_GRACE_PERIOD_SECONDS` | none needed |
| Refresh lapses after 30 days unused | 2,592,000 seconds | | `REFRESH_TOKEN_EXPIRE_SECONDS`, which only decides what `clear_expired` deletes and is not checked when a token is used | `Validator.validate_refresh_token` refuses one made more than 30 days ago |
| PKCE required, S256 only | on | | `PKCE_REQUIRED` and `COMPLIANT_BCP_RFC9700_PKCE_METHOD` | `ConsentView` refuses any other method with `invalid_request` |
| Tokens stored only as checksums | on | | `COMPLIANT_BCP_RFC9700_TOKEN_STORAGE` | stop and report |
| Exact redirect matching | on | | none, only the warning gate `COMPLIANT_BCP_RFC9700_REDIRECT_URI_MATCHING` | `Validator.validate_redirect_uri` with `redirect_allowed` |
| Issuer in responses | on | | `COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS`, which derives the issuer from a route Footfall does not serve | `ConsentView.redirect` adds `iss` |
| Refuse `http` redirects | off | | `ALLOWED_REDIRECT_URI_SCHEMES` | none needed |
| Client ID Metadata Documents | off | | `CIMD_ENABLED` | none needed |
| OpenID Connect | off | | `OIDC_ENABLED` | none needed |
| Server class | `oauthlib.oauth2.WebApplicationServer` | | `OAUTH2_SERVER_CLASS` | none needed |
| Validator class | `footfall.web.oauth.Validator` | | `OAUTH2_VALIDATOR_CLASS` | none needed |
| Scopes | `runs`, `read`; default `runs` | | `SCOPES` and `DEFAULT_SCOPES` | none needed |
| Redirect schemes | `http`, `https` | | `ALLOWED_REDIRECT_URI_SCHEMES` | none needed |

## Review focus

The five inputs most likely to bite someone that no other test covers. Each has its test in the task that owns the code.

1. A person refused by the hourly check who holds only an OAuth token, and who signs in again once let back in before the token is used. The old access token and its refresh token are refused and deleted (Task 3 and Task 7).
2. Redirect addresses that differ from the registered one: another port on a public host, `localhost` for `127.0.0.1`, a trailing slash, an extra query parameter, and `http` on a public host are refused. A loopback callback on any port is allowed (Task 4).
3. A refresh token used twice. The second use fails and revokes every token descended from it, with no grace period (Task 5).
4. A stored return address that leads off Footfall, such as `//evil.example/x`, `https://evil.example/`, `/\evil.example`, or a path longer than 4,096 characters. The callback sends the person to `/` (Task 4).
5. A client's answer, through the task store, to a run an agent token started. The task is never `input_required`, and the answer is refused (Task 6).

---

### Task 1: The library and its licences

**Files:**
- Modify: `pyproject.toml`, `uv.lock`, `THIRD_PARTY_LICENCES.md`, `AGENTS.md`, `footfall/settings.py` (only if the library signs a cookie)
- Test: `tests/test_package.py`, `tests/test_web.py`

**Interfaces:**
- Produces: the installed `oauth2_provider` package, and the ledger's third column filled in this plan's copy on the branch.

- [ ] **Step 1: Lock the new dependency**

I approved the download on 16 December 2026. Add `"django-oauth-toolkit==3.4.2",` to `[project] dependencies` after Django, with the comment `# The OAuth server for the MCP endpoint. 3.5 moves its modules (django-oauth-toolkit#1765).` Then run `uvx --offline uv@0.13.13 lock` and `uvx --offline uv@0.13.13 sync`. Expected: `uv.lock` gains django-oauth-toolkit 3.4.2, oauthlib, jwcrypto, requests, and their own dependencies, and Django stays at 6.0.11.

- [ ] **Step 2: Write the failing tests**

In `tests/test_package.py`:
- `test_django_oauth_toolkit_is_3_4_2`: `uv.lock` has django-oauth-toolkit at `"3.4.2"`, and `pyproject.toml` has `"django-oauth-toolkit==3.4.2"`.
- `test_third_party_licences_lists_every_runtime_package_on_its_own_row` stays as it is and now fails on the new packages.

- [ ] **Step 3: Run them to see them fail**

Run: `uv run pytest tests/test_package.py -q`
Expected: the licences test fails, naming the packages that have no row.

- [ ] **Step 4: Add the rows and the rule**

`THIRD_PARTY_LICENCES.md` gains a row for each package `uv tree --frozen --offline --no-dev` adds, with its licence from its own metadata and what Footfall uses it for. django-oauth-toolkit is "The OAuth server for the MCP endpoint". oauthlib is "The OAuth protocol under django-oauth-toolkit". jwcrypto is "django-oauth-toolkit's signed tokens, which Footfall does not use". requests is "django-oauth-toolkit's fetches, which Footfall does not use". The sentence above the table names every licence the table now holds and says the LGPL lets an MIT project install jwcrypto unchanged. AGENTS.md's ninth rule says: "Footfall has seven runtime dependencies: `anthropic`, `playwright`, `django`, `django-oauth-toolkit`, `asgiref`, `uvicorn`, and `cryptography`."

- [ ] **Step 5: Check the licences**

Run: `uv run python scripts/check_licences.py && uv run pytest tests/test_package.py -q`
Expected: pass.

- [ ] **Step 6: Check whether the library signs a cookie**

Run: `grep -rnE "signed_cookie|signing\.|Signer|TimestampSigner" .venv/lib/python3*/site-packages/oauth2_provider`
If it finds a cookie the library signs, set `SIGNED_COOKIE_LEGACY_SALT_FALLBACK: Final = False` in `footfall/settings.py` with a comment naming the cookie, and add `test_signed_cookies_never_fall_back_to_the_old_salt` to `tests/test_web.py`. If it finds none, add `test_django_oauth_toolkit_signs_no_cookie` there instead: it walks the installed package's `.py` files and asserts that none calls `set_signed_cookie` or `get_signed_cookie`, so that a later version that does fails the test. Either way the pull request's description says what the grep found.

- [ ] **Step 7: Fill the ledger**

Read `oauth2_provider/settings.py` in the installed package. Write each setting's name in the ledger's third column in this plan's copy on the branch, or "none" where 3.4.2 has none. Read also how 3.4.2 looks up an access token by its checksum and whether it records a token's resource. Note both under the ledger. Stop and report if 3.4.2 cannot store tokens only as checksums or revoke a reused refresh token's family.

- [ ] **Step 8: Commit**

`git commit -m "Add django-oauth-toolkit 3.4.2 and its licences"`

### Task 2: People in the web database

**Files:**
- Create: `footfall/web/people/__init__.py`, `footfall/web/people/apps.py`, `footfall/web/people/models.py`, `footfall/web/people/migrations/0001_initial.py`, `tests/test_web_people.py`
- Modify: `footfall/settings.py` (`INSTALLED_APPS`, `AUTH_USER_MODEL`, `MIDDLEWARE`), `footfall/db.py`, `footfall/web/middleware.py`, `footfall/web/apps.py`, `pyproject.toml` (ruff's exclusions, mypy's overrides), `tests/conftest.py`
- Test: `tests/test_web_people.py`, `tests/test_async_database.py`

**Interfaces:**
- Consumes: `signin.current_person(request) -> PersonAccess | None`.
- Produces: `people.models.Person` with `github_id = BigIntegerField(primary_key=True)` and `login = CharField(max_length=39)`, on `AbstractBaseUser` with `password = None` and `last_login = None`, `USERNAME_FIELD = "github_id"`, and `REQUIRED_FIELDS = []`. `AUTH_USER_MODEL = "people.Person"`.
- Produces: `middleware.PersonUser`, which sets `request.user` to a lazy object: the `Person` row for the signed-in person, made or given their current login, or `AnonymousUser`. It asks the orchestrator only when something reads `request.user`. No asynchronous code reads it.
- Produces: `db.WEB_APPS = ("contenttypes", "auth", "people", "oauth2_provider", "web")`, which `db.setup(file, "web")` migrates in that order.

- [ ] **Step 1: Write the failing tests**

In `tests/test_async_database.py`, `test_the_web_database_has_the_web_tables_and_no_others` expects `{"django_migrations", "web_setupcode", "people_person", "oauth2_provider_accesstoken"} <= tables`, and every table to start with `web_`, `django_`, `auth_`, `people_`, or `oauth2_provider_`. `test_the_run_database_has_the_runs_tables_and_no_others` stays as it is.

In `tests/test_web_people.py`:
- `test_a_signed_in_person_is_the_requests_user`: after `sign_in`, a request through `PersonUser` has `request.user.github_id == OCTOCAT`, `login == "octocat"`, and `is_authenticated`. One `people_person` row exists.
- `test_a_signed_out_request_has_the_anonymous_user`.
- `test_the_orchestrator_is_asked_only_when_the_user_is_read`: a request that never reads `request.user` makes no `person` call.
- `test_a_renamed_person_keeps_their_row_with_the_new_login`: the orchestrator answers `"octo-renamed"`. The row with `OCTOCAT` has that login and no second row exists.
- `test_a_refused_person_is_anonymous`: `allowed=False` gives `AnonymousUser` and ends the session.
- `test_the_person_has_no_password`: `Person._meta.get_fields()` has no field named `password` or `last_login`.
- `test_djangos_checks_pass`: `call_command("check")` raises nothing.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_web_people.py tests/test_async_database.py -q`
Expected: the people tests fail on the missing module and the tables test on the missing tables.

- [ ] **Step 3: Add the app and the settings**

`PeopleConfig` has `name = "footfall.web.people"` and `label = "people"`. `INSTALLED_APPS` becomes `["django.contrib.contenttypes", "django.contrib.auth", "footfall.runs", "footfall.web.people", "oauth2_provider", "footfall.web"]`. `PersonUser` goes after `SessionMiddleware` and before `CsrfViewMiddleware`. Make the migration with `uv run python -m django makemigrations people` under the test settings. Add `footfall/web/people/migrations` to ruff's `extend-exclude`. Add mypy overrides with `ignore_missing_imports = true` for `oauth2_provider.*` and `oauthlib.*` if 3.4.2 ships no `py.typed`, and `disallow_subclassing_any = false` for the modules of Footfall's own that subclass the library's classes. The module docstring of `settings.py` and of `db.py` says the web process migrates five apps.

- [ ] **Step 4: Migrate a template once for the tests**

A session fixture in `tests/conftest.py` runs `db.setup(file, "web")` once into a file under `tmp_path_factory` and closes every connection. `web_database` copies that file into the test's own `tmp_path` and then calls `db.setup` on the copy, which finds every migration applied.

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_web_people.py tests/test_async_database.py tests/test_web.py tests/test_web_tokens.py tests/test_orchestrator_protocol.py -q`
Expected: pass. The orchestrator's tests show its database unchanged.

- [ ] **Step 6: Commit**

`git commit -m "Give the web process a Person model for the OAuth server"`

### Task 3: The orchestrator learns of OAuth callers and approvals

**Files:**
- Create: `footfall/client_approvals.py`, `tests/test_client_approvals.py`, `footfall/runs/migrations/0013_oauth_people.py`
- Modify: `footfall/runs/models.py` (`Person`, `AuditEvent.Action`), `footfall/agent_tokens.py`, `footfall/accounts.py`, `footfall/orchestrator/server.py` (`_OPS`, `WEB_OPERATIONS`, the docstring's list), `footfall/orchestrator/client.py`, `footfall/web/admin.py` (`_ACTIONS`), `tests/web_fakes.py`
- Test: `tests/test_client_approvals.py`, `tests/test_accounts.py`, `tests/test_orchestrator_protocol.py`, `tests/test_orchestrator_client_parsing.py`, `tests/test_web_admin.py`

**Interfaces:**
- Produces: `runs.Person.oauth_used_at` and `runs.Person.oauth_void_before`, both `DateTimeField(null=True)`. `AuditEvent.Action.CLIENT_APPROVED = "client_approved"`, labelled "Client approved".
- Produces: `agent_tokens.allowance_from(text, cap, default) -> Decimal`, `agent_tokens.readable_by(person) -> dict[str, str]`, and `agent_tokens.WHAT`, the three helpers made public under these names.
- Produces: `client_approvals.approve(person: Person, *, client: str, returns_to: str, scope: str, repositories: list[str], allowance: str, cap: Decimal, default: Decimal, now: datetime) -> dict[str, object]`, answering `{"scope", "repositories", "allowance"}`. It raises `agent_tokens.TokenRefused`.
- Produces: `accounts.OAUTH_USE_COUNTS = timedelta(days=30)` and `Accounts.oauth_person(person_id: int) -> dict[str, Any]`, beside `Accounts.person`. It answers what `person` answers and `"void_before"`, and reads the time from the class's clock.
- Produces, on the socket: `"oauth_person": {"id": _ID}` and `"approve_client": {"by": _ID, "client": _CLIENT, "returns_to": _RETURNS_TO, "scope": _TEXT, "repositories": _REPOSITORIES, "allowance": _TEXT}`. `_CLIENT` is 1 to 64 printable characters. `_RETURNS_TO` is 1 to 253. Both are web operations: `WEB_OPERATIONS` has 29 and `OPERATIONS` 35.
- Produces, on the client: `PersonAccess.void_before: str | None = None`. `oauth_person(person_id: int) -> PersonAccess`. `ClientApproved(scope: str, repositories: tuple[str, ...], allowance_usd: str | None)` and `approve_client(by, *, client, returns_to, scope, repositories, allowance) -> ClientApproved`. The fake gains both, with `refusals` as for every operation.

- [ ] **Step 1: Write the failing tests**

In `tests/test_client_approvals.py`, with octocat able to read `acme/shop` and `acme/api`, a cap of $7.50, and a default of $3.25:
- `test_an_approval_is_recorded_with_where_the_client_returns`: `approve(..., client="Claude", returns_to="claude.ai", scope="runs", repositories=["ACME/shop"], allowance="")` answers `{"scope": "runs", "repositories": ["acme/shop"], "allowance": "3.25"}` and writes one `client_approved` entry for octocat whose detail is `"Claude, returning to claude.ai, start and read runs"`.
- `test_a_read_approval_has_no_allowance`: `scope="read"` answers `"allowance": None`, and the detail ends `"read runs"`.
- `test_an_approval_refuses_a_repository_the_person_cannot_read`: `"acme/secret"` raises `TokenRefused("You cannot read acme/secret on GitHub.")` and writes nothing.
- `test_an_approval_refuses_an_allowance_above_the_cap`: `"7.51"` raises the refusal `make_token` gives, and `"7.50"` is kept.
- `test_an_approval_refuses_an_unknown_scope`: `"admin"` raises `TokenRefused("Choose what the client can do.")`.

In `tests/test_accounts.py`:
- `test_the_check_covers_people_who_used_oauth_in_the_last_30_days`: someone with no session and no token whose `oauth_used_at` is 29 days ago is in `_to_check`. At 31 days ago they are not.
- `test_a_check_saves_the_verdict_of_an_oauth_user`: `_save_check` writes the new verdict for someone whose only claim is OAuth use 29 days before `started`.
- `test_each_refusal_voids_earlier_oauth_tokens`: a refusal by `_save_check`, `_revoke`, `_end_access`, and `_save_sign_in` each sets `oauth_void_before` to its time and `oauth_used_at` to None (Review focus 1).
- `test_oauth_person_records_use_at_most_once_a_minute`: two calls 30 seconds apart leave the first time. A third at 61 seconds records it.
- `test_oauth_person_records_no_use_for_a_refused_person`.
- `test_oauth_person_answers_void_before`: the answer holds `"void_before"` as ISO 8601, or None.

In `tests/test_orchestrator_protocol.py`:
- `test_approve_client_refuses_a_refused_person` with `NO_ACCESS`.
- `test_approve_client_uses_the_cap_and_default_from_settings`: with Settings at $7.50 and $3.25, a blank allowance answers `"3.25"`.
- `test_the_two_operations_check_their_fields`: a `client` of 65 characters, a `returns_to` of 254, and a missing `id` are each refused with the field's rule.
- `test_the_operations_are_counted`: `len(OPERATIONS) == 35` and `len(WEB_OPERATIONS) == 29`.

In `tests/test_orchestrator_client_parsing.py`: an `oauth_person` answer with `"void_before"` parses into `PersonAccess(..., void_before=...)`, and an `approve_client` answer into `ClientApproved`. A garbled one raises `OrchestratorError`.

In `tests/test_web_admin.py`: the audit page shows a `client_approved` entry as "Client approved".

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_client_approvals.py tests/test_accounts.py tests/test_orchestrator_protocol.py tests/test_orchestrator_client_parsing.py tests/test_web_admin.py -q -k "client or oauth or operations_are_counted"`
Expected: failures on the missing module, columns, and operations.

- [ ] **Step 3: Add the columns and the approval**

Make the migration with `uv run python -m django makemigrations runs --name oauth_people`. `client_approvals.approve` checks the scope against `agent_tokens.SCOPES`, the repositories against `readable_by`, and the allowance with `allowance_from` for `runs` alone, as `make` does. It records `CLIENT_APPROVED` with the detail `f"{client}, returning to {returns_to}, {WHAT[scope]}"`. The server's `_approve_client` reads the cap and default from `load(self._base)` inside one transaction, as `_make_token` does.

- [ ] **Step 4: Cover OAuth use in the check**

`_holders` adds `Q(oauth_used_at__gt=now - OAUTH_USE_COUNTS)`. `_save_check` skips a person only when they have no session, no unexpired token, and no OAuth use within 30 days of `started`. One helper, `_void_oauth(person, at)`, sets `oauth_void_before = at` and `oauth_used_at = None`. Every path that refuses a person calls it before saving. `oauth_person` reads like `person`, and records `oauth_used_at` for an allowed person when it is None or at least a minute old.

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_client_approvals.py tests/test_accounts.py tests/test_agent_tokens.py tests/test_orchestrator_protocol.py tests/test_orchestrator_client_parsing.py tests/test_web_admin.py -q`
Expected: pass.

- [ ] **Step 6: Commit**

`git commit -m "Record client approvals and OAuth callers in the orchestrator"`

### Task 4: The consent page and sign-in's return

**Files:**
- Create: `footfall/web/oauth.py`, `footfall/web/consent.py`, `footfall/web/templates/footfall/consent.html`, `footfall/web/templates/footfall/consent_refused.html`, `footfall/web/migrations/0003_clientapproval.py`, `tests/oauth_flows.py`, `tests/test_oauth_rules.py`, `tests/test_web_consent.py`
- Modify: `footfall/settings.py` (`OAUTH2_PROVIDER`, `LOGIN_URL`), `footfall/web/models.py`, `footfall/web/urls.py`, `footfall/web/signin.py`, `footfall/web/chrome.py`, `footfall/web/templates/footfall/base.html`
- Test: `tests/test_oauth_rules.py`, `tests/test_web_consent.py`, `tests/test_web_chrome.py`

**Interfaces:**
- Consumes: `request.user` from Task 2. `approve_client` on the orchestrator's client from Task 3, and its existing `tokens`.
- Produces, in `oauth.py`: `SCOPES = ("runs", "read")`, `issuer() -> str` (`https://<domain>`), `resource() -> str` (`https://<domain>/mcp`), `redirect_allowed(uri: str, registered: Iterable[str]) -> bool`, `returns_to(uri: str) -> str | None` (the host, or None for a loopback host), `client_name(application: Application, uri: str) -> str`, and `Validator`, the library's validator with the redirect and scope rules.
- Produces: `web.models.ClientApproval` with `person` (to `AUTH_USER_MODEL`), `application` (to `oauth2_provider.Application`), `scope`, `repositories` (a JSON list), `allowance_usd` (decimal, null for `read`), and `approved_at`, unique on person and application. Both keys cascade.
- Produces: `signin.SIGN_IN_NEXT = "sign_in_next"` and `chrome.local_path(text: str) -> str`.
- Produces, in `tests/oauth_flows.py`: `CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"`, `LOCAL_CALLBACK = "http://localhost:54321/callback"`, `VERIFIER`, `challenge(verifier) -> str`, `claude_client() -> Application`, `local_client() -> Application`, `asked(app, redirect_uri, **extra) -> dict[str, str]`, and `approve(client, app, redirect_uri, *, scope="runs", repositories=(), allowance="") -> str`, which returns the code.

- [ ] **Step 1: Write the failing tests**

In `tests/test_oauth_rules.py`, `test_redirect_allowed` is parametrised over the given address, the registered list, and the answer (Review focus 2):
- `https://claude.ai/api/mcp/auth_callback` against itself: allowed.
- `https://claude.ai:8443/api/mcp/auth_callback`, `https://claude.ai/api/mcp/auth_callback/`, `https://claude.ai/api/mcp/auth_callback?x=1`, `https://claude.ai/api/mcp/auth_callback#f`, `https://u@claude.ai/api/mcp/auth_callback`, and `http://claude.ai/api/mcp/auth_callback` against it: refused.
- `http://localhost:54321/callback` and `http://localhost:61999/callback` against `http://localhost/callback`: allowed. `http://127.0.0.1:54321/callback` against the same: refused.
- `http://[::1]:61999/callback` against `http://[::1]/callback`, and `http://127.0.0.1:54321/callback` against `http://127.0.0.1:61999/callback`: allowed.
- `http://localhost:54321/other` against `http://localhost/callback`: refused.

Also `test_returns_to_names_a_loopback_host_this_computer`: `returns_to(CLAUDE_CALLBACK) == "claude.ai"` and `returns_to(LOCAL_CALLBACK) is None`. `test_a_client_is_named_on_one_line`: a name of `"Claude\n\u202eCode"` gives `"Claude Code"` cut to 64, and an empty name gives the host of its callback.

In `tests/test_web_chrome.py`: `test_local_path_keeps_only_paths_on_footfall`, over `/runs` (kept), `//evil.example/x`, `https://evil.example/`, `/\evil.example`, `""`, and `"/" + "a" * 4096` (each `/`). The theme toggle's tests stay as they are.

In `tests/test_web_consent.py`, with the fake's `allowance_default="3.25"` and `allowance_most="7.50"`, and octocat able to read two repositories:
- `test_a_signed_out_person_signs_in_and_comes_back`: the authorisation request answers 302 to `/signin` and keeps the full path in `sign_in_next`. The session's expiry is 10 minutes. After the callback, the redirect leads to that path and the key is gone.
- `test_sign_in_never_returns_off_footfall`, parametrised over the five bad values of `local_path`'s test set straight in the session: the callback leads to `/` (Review focus 4).
- `test_the_page_shows_the_mockups_content`: the title and the heading read `Connect claude.ai to Footfall`, with `claude.ai` in `<span class="mono">`. The page has `It calls itself Claude. It asks to start and read runs as octocat.`, the two radios with `runs` checked, a checkbox for each repository, `None ticked means every repository you can read.`, the allowance at `value="3.25"` with the hint `Runs estimated above this wait until you approve them. At most $7.50.`, and no `<nav class="tabs"`. The first button is `<button class="btn" type="submit">Deny</button>` and the second has `name="allow" value="yes"`.
- `test_a_loopback_client_is_an_app_on_this_computer`: the heading reads `Connect an app on this computer to Footfall` and the line `It calls itself Claude Code.`
- `test_a_read_request_offers_only_read`: `scope=read` shows only the Read runs radio, checked, the line `It asks to read runs as octocat.`, and no allowance field.
- `test_unknown_scopes_are_dropped`: `scope="runs admin"` and `scope="admin"` each offer both radios with `runs` checked.
- `test_the_page_lets_its_form_reach_the_client`: the `Content-Security-Policy` header's `form-action` is `'self' https://claude.ai`, and for the loopback client `'self' http://localhost:54321`. Every other directive is `SECURE_CSP`'s.
- `test_approving_records_the_approval_and_returns_a_code`: posting `scope=runs`, one repository, `allowance=4.00`, and `allow=yes` calls `approve_client` with exactly `{"by": OCTOCAT, "client": "Claude", "returns_to": "claude.ai", "scope": "runs", "repositories": ["acme/shop"], "allowance": "4.00"}`. One `ClientApproval` row holds what the fake answered. The 302 leads to `CLAUDE_CALLBACK` with a `code`, the request's `state`, and `iss=https://footfall.example`.
- `test_a_second_approval_replaces_the_first`: one row, with the second's scope.
- `test_denying_records_nothing`: a post with no `allow` field leads to the callback with `error=access_denied`, the `state`, and `iss`. No `approve_client` call and no row.
- `test_a_refused_allowance_shows_why_and_keeps_what_was_typed`: the fake refuses. The answer is 400 with the refusal, `value="9.00"`, the repository still ticked, and no `Location`.
- `test_the_page_is_shown_even_when_asked_not_to_be`: with an approval and a live token already held, `approval_prompt=auto` still shows the page with status 200.
- `test_a_request_footfall_cannot_return_shows_fixed_copy`: an unknown `client_id`, a `client_id` that is an address, and a `redirect_uri` the client never registered each answer 400 with `consent_refused.html`'s copy, no `Location`, and no orchestrator call but `person`.
- `test_pkce_must_be_s256`: no `code_challenge`, and `code_challenge_method=plain`, each lead to the callback with `error=invalid_request`.
- `test_another_resource_is_refused`: `resource=https://elsewhere.example/mcp` leads to the callback with `error=invalid_target`. `resource=https://footfall.example/mcp` shows the page.
- `test_only_the_code_response_type_is_served`: `response_type=token` leads to the callback with `error=unsupported_response_type`.
- `test_the_form_needs_the_csrf_token`, with `Client(enforce_csrf_checks=True)`.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_oauth_rules.py tests/test_web_consent.py tests/test_web_chrome.py -q`
Expected: failures on the missing modules and route.

- [ ] **Step 3: Write the rules and the validator**

`redirect_allowed` parses with `urllib.parse.urlsplit` and follows ruling 8. `Validator` subclasses the library's `OAuth2Validator`. `validate_redirect_uri` uses `redirect_allowed` with the application's registered addresses. `validate_scopes` keeps the known scopes in `request.scopes`, or `["runs"]` when none is left, and answers true. Set `OAUTH2_PROVIDER` from the ledger, and `LOGIN_URL = "/signin"`.

- [ ] **Step 4: Write the consent page**

`ConsentView` subclasses the library's `AuthorizationView` with `template_name = "footfall/consent.html"` and `form_class = ConsentForm`. `ConsentForm` subclasses `AllowForm`. Its `scope` is a choice of `runs` or `read`, `repositories` a list of text, and `allowance` optional text. The view's parts:
- `handle_no_permission` keeps `request.get_full_path()` in `sign_in_next`, gives a session with no person the sign-in's 10 minutes, and redirects to `/signin`.
- `get` refuses a `resource` other than `oauth.resource()` and a `code_challenge_method` other than `S256` with the library's redirect to the client. It never skips the page. It reads the person through `chrome.viewer(request)` after `request.user`, so a request asks the orchestrator once. The allowance's default and cap come from the orchestrator's `tokens` answer.
- `form_valid` with `allow` calls `approve_client`, writes the `ClientApproval` with `update_or_create`, and then calls the library's `form_valid`. A refusal draws the page again with status 400.
- `error_response` draws `consent_refused.html` with status 400 for an error that cannot redirect, and otherwise leaves it to the library.
- `redirect` adds `iss` unless the library already did.
- The page's answer has the `form-action` exception, set as `django.views.decorators.csp.csp_override` sets one.

`base.html` wraps the tabs in `{% block tabs %}`, which `consent.html` leaves empty. `consent_refused.html` reads: heading `This app cannot connect`, then `Footfall cannot check where this app wants to return. Ask its makers to check how it connects.`

- [ ] **Step 5: Return from sign-in**

`chrome.local_path` holds the theme toggle's check and the 4,096-character limit, and `theme` uses it. `signin_callback` pops `sign_in_next` and redirects to `local_path` of it, or `/` when there is none.

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_oauth_rules.py tests/test_web_consent.py tests/test_web_chrome.py tests/test_web.py tests/test_web_people.py -q`
Expected: pass.

- [ ] **Step 7: Check the page in the browser**

Draw both consent pages and the refused page from the test client in the light and dark themes at 1440 and 390 pixels. Compare them with consent.html and consent-local.html.

- [ ] **Step 8: Commit**

`git commit -m "Add the consent page, and return to it after sign-in"`

### Task 5: Tokens and the metadata documents

**Files:**
- Create: `footfall/web/oauth_views.py`, `tests/test_web_oauth.py`
- Modify: `footfall/web/urls.py`, `footfall/web/oauth.py` (`Validator.validate_refresh_token`, `clear_expired`), `footfall/web/apps.py`, `footfall/web/signin.py`, `footfall/__main__.py`, `tests/oauth_flows.py`
- Test: `tests/test_web_oauth.py`

**Interfaces:**
- Consumes: `ConsentView`, `oauth.issuer()`, `oauth.resource()`, `oauth.SCOPES`, and the flows in `tests/oauth_flows.py` from Task 4.
- Produces: `oauth_views.TokenView` and `oauth_views.RevokeView`, subclasses of the library's, and `authorization_server(request)` and `protected_resource(request)`, GET only, JSON with `Cache-Control: no-store`.
- Produces: `oauth.REFRESH_LAPSES = timedelta(days=30)` and `oauth.clear_expired() -> None`.
- Produces, in `tests/oauth_flows.py`: `exchange(client, app, code, redirect_uri, verifier=VERIFIER) -> HttpResponse`, `refresh(client, app, refresh_token) -> HttpResponse`, and `connect(client, orchestrator, app) -> dict[str, Any]`, which signs octocat in, approves, and answers the token response.

- [ ] **Step 1: Write the failing tests**

In `tests/test_web_oauth.py`:
- `test_a_code_becomes_tokens`: the answer has `access_token`, `refresh_token`, `token_type == "Bearer"`, `expires_in == 3600`, and `scope == "runs"`, with `Cache-Control: no-store`.
- `test_a_code_works_once` and `test_a_code_lasts_60_seconds`: the grant's expiry is 60 seconds after it was made. With the expiry moved a second into the past the exchange fails with `invalid_grant`.
- `test_the_verifier_and_the_address_must_match_the_code`: a wrong verifier and another registered address each fail with `invalid_grant`.
- `test_a_refresh_rotates_the_refresh_token`: the new refresh token differs from the old.
- `test_a_refresh_token_used_twice_revokes_its_family`: the second use of the first refresh token fails with `invalid_grant`. The refresh token it was swapped for then fails too, and the access token issued with it is revoked as 3.4.2 records revocation (Review focus 3).
- `test_a_refresh_token_lapses_after_30_days_unused`: one made 30 days and a minute ago fails with `invalid_grant`. One made 29 days ago works.
- `test_the_database_keeps_no_token_value`: after an exchange and a refresh, no column of any `oauth2_provider_` table holds an access or refresh token's value.
- `test_only_the_code_and_refresh_grants_are_served`: `grant_type=password` and `grant_type=client_credentials` fail with `unsupported_grant_type`.
- `test_a_token_for_another_resource_is_refused`: `resource=https://elsewhere.example/mcp` fails with 400 and `invalid_target`. The endpoint's own address works.
- `test_revoking_a_refresh_token_ends_it`: `/oauth/revoke` answers 200 and the token then fails with `invalid_grant`.
- `test_the_authorisation_server_metadata`: GET `/.well-known/oauth-authorization-server` answers exactly `{"issuer": "https://footfall.example", "authorization_endpoint": "https://footfall.example/oauth/authorize", "token_endpoint": "https://footfall.example/oauth/token", "revocation_endpoint": "https://footfall.example/oauth/revoke", "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"], "token_endpoint_auth_methods_supported": ["none"], "revocation_endpoint_auth_methods_supported": ["none"], "code_challenge_methods_supported": ["S256"], "scopes_supported": ["runs", "read"], "authorization_response_iss_parameter_supported": true}`.
- `test_the_protected_resource_metadata`: GET `/.well-known/oauth-protected-resource/mcp` answers exactly `{"resource": "https://footfall.example/mcp", "authorization_servers": ["https://footfall.example"], "scopes_supported": ["runs", "read"], "bearer_methods_supported": ["header"], "resource_name": "Footfall"}`.
- `test_the_documents_take_only_get`: POST answers 405.
- `test_every_route_is_footfalls_own`: every view in `urlpatterns` is defined in a module under `footfall`. `/oauth/introspect`, `/oauth/applications/`, `/oauth/authorized-tokens/`, `/oauth/register`, `/oauth/userinfo`, `/oauth/logout`, `/.well-known/openid-configuration`, and `/oauth/.well-known/jwks.json` each answer 404.
- `test_no_secret_reaches_the_log`: with `caplog.set_level(logging.DEBUG)`, a whole connection and a refresh leave none of the code, the verifier, the access token, or the refresh token in `caplog.text`.
- `test_expired_tokens_go_with_expired_sessions`: a sign-in deletes a grant whose expiry has passed and keeps a live one.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_web_oauth.py -q`
Expected: failures on the missing routes.

- [ ] **Step 3: Write the views and the lapse**

`TokenView.post` refuses a `resource` other than `oauth.resource()` with 400, `{"error": "invalid_target"}`, and `no-store`, before the library sees it. `Validator.validate_refresh_token` refuses a refresh token made more than `REFRESH_LAPSES` ago when 3.4.2 has no setting for it. Route the five addresses of ruling 2. `WebConfig.ready()` sets the `oauthlib` and `oauth2_provider` loggers to WARNING. Grep the installed library for log calls at WARNING or above that format a token, a code, or a verifier, and report any. `oauth.clear_expired()` calls the library's `clear_expired`, and `footfall web` and `signin_github` call it beside `end_expired_sessions()`.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_web_oauth.py tests/test_web_consent.py tests/test_web.py tests/test_cli.py -q`
Expected: pass.

- [ ] **Step 5: Commit**

`git commit -m "Issue tokens for the endpoint and serve the metadata documents"`

### Task 6: Runs started through a client

**Files:**
- Create: `footfall/runs/migrations/0014_run_client_name.py`
- Modify: `footfall/runs/models.py` (`Run.client_name`), `footfall/orchestrator/approval.py`, `footfall/orchestrator/server.py` (`_OPS`, `start_from_github`, `_allowance_limit`, `_run_detail`, `_answerer`, the runs' answers), `footfall/orchestrator/run_page.py`, `footfall/orchestrator/client.py`, `footfall/web/runs.py`, `footfall/web/templates/footfall/runs.html`, `footfall/web/templates/footfall/run.html`, `footfall/web/tools.py`, `footfall/web/run_tasks.py`, `tests/web_fakes.py`
- Test: `tests/test_orchestrator_protocol.py`, `tests/test_orchestrator_client_parsing.py`, `tests/test_web_runs.py`, `tests/test_web_tools.py`, `tests/test_web_run_tasks.py`

**Interfaces:**
- Produces: `Run.client_name = CharField(max_length=64, blank=True)`. `approval.ON_ITS_PAGE = "A run started with an agent token is approved only on its page."`
- Produces: `start_from_github` takes `"client"`: null, or 1 to 64 printable characters. A start with both a token and a client is refused with `"A run is started with a token or through a client, not both."` `_allowance_limit(starter: str, asked, cap)` treats a client as it treats a token. `_run_detail(source, run_id, token="", how="", client="")` adds `", with the client {client}"`.
- Produces: `RunListing.client_name: str = ""` and `RunSummary.client_name: str = ""`. `start_from_github(..., client: str | None = None)` on the client.
- Produces: `Caller.client: str = ""`, the client's name for an OAuth caller and empty for an agent token. `awaiting_message(*, login, page, awaiting, by_client: bool = False)`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_orchestrator_protocol.py`:
- `test_a_client_start_over_its_allowance_waits`: 5 personas with `client="Claude"` and `allowance="3.25"` wait. The row has `client_name == "Claude"` and `token_name == ""`. The `run_started` detail ends `", with the client Claude, awaiting approval"`.
- `test_a_client_start_with_no_allowance_is_judged_against_nothing`.
- `test_a_start_names_a_token_or_a_client_not_both`.
- `test_a_client_cannot_answer_for_a_run_a_token_started`: `approve` and `drop` with `through="Claude"` on a run that `ci-checks` started are each refused with `ON_ITS_PAGE`, and the run still waits. With `through=None` the approval works.
- `test_a_client_answers_for_a_run_a_client_started`: `approve` with `through="Claude"` queues it.
- `test_the_runs_answers_name_the_client`: `runs_for` and `run_page` give `"client_name": "Claude"`.

In `tests/test_orchestrator_client_parsing.py`: `client_name` parses on both, and an answer without it gives `""`.

In `tests/test_web_runs.py`:
- `test_the_list_says_which_client_started_a_run`: the row's By cell is `octocat<span class="sub">through Claude</span>`, as runs.html shows.
- `test_a_runs_page_says_which_client_started_it`: the meta line reads `Started by octocat through Claude at`.
- `test_the_notice_names_the_clients_allowance`: a client's run awaiting approval says `is above the client's allowance of $3.25.`

In `tests/test_web_tools.py`:
- `test_a_client_starts_a_run_as_a_client`: a caller with `client="Claude"`, `token=""`, and `allowance_usd="3.25"` sends `token=None`, `client="Claude"`, and `allowance="3.25"`.
- `test_a_client_is_told_of_the_clients_allowance`: the awaiting message says `the client's allowance`.
- `test_an_answer_through_a_client_names_the_client`: `answer_approval` sends `through="Claude"`.

In `tests/test_web_run_tasks.py`:
- `test_a_client_is_never_asked_about_a_run_a_token_started`: a caller that may approve polls a run awaiting approval whose `token_name` is `"ci-checks"`. The task is `working` with the page's address (Review focus 5).
- `test_a_clients_answer_for_a_run_a_token_started_is_refused`: with the fake refusing `approve` with `ON_ITS_PAGE`, `answer` gives False and the task stays `working`.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_orchestrator_protocol.py tests/test_orchestrator_client_parsing.py tests/test_web_runs.py tests/test_web_tools.py tests/test_web_run_tasks.py -q -k "client"`
Expected: failures on the missing field and refusal.

- [ ] **Step 3: Carry the client's name**

Make the migration with `uv run python -m django makemigrations runs --name run_client_name`. `_answerer` takes `through` and refuses a run with a `token_name` when `through` is not None. `runs.html` adds `{% elif run.client %}<span class="sub">through {{ run.client }}</span>`. `run.html` adds `{% elif meta.client %} through {{ meta.client }}`, and `_Meta.text` matches. `_state` in `run_tasks.py` asks only when the run's `token_name` is empty. Every caller of `awaiting_message` passes `by_client`: the run's `client_name` where a run is read, and the caller's `client` where `start_run` answers. The comment in `RunTasks.answer` about pull request 8 goes, because the orchestrator now refuses. `Caller`'s docstring says it is one agent token or one approved client.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_orchestrator_protocol.py tests/test_orchestrator_client_parsing.py tests/test_web_runs.py tests/test_web_tools.py tests/test_web_run_tasks.py tests/test_web_endpoint.py -q`
Expected: pass.

- [ ] **Step 5: Check the pages in the browser**

Draw the Runs list and a run's page with a client's run from the test client in the light and dark themes at 1440 and 390 pixels. Compare them with runs.html and run.html.

- [ ] **Step 6: Commit**

`git commit -m "Name the client that started a run, and keep token runs to their page"`

### Task 7: The endpoint takes OAuth access tokens

**Files:**
- Modify: `footfall/web/oauth.py` (`allowed_person`, `forget_tokens_of`, `caller_for`, `Validator.validate_code`, `Validator.validate_refresh_token`), `footfall/web/endpoint.py` (`authorise`), `footfall/web/signin.py` (`current_person`, `signin_callback`)
- Test: `tests/test_web_endpoint.py`, `tests/test_web_oauth.py`, `tests/test_web.py`

**Interfaces:**
- Consumes: `oauth_person` from Task 3, `ClientApproval` from Task 4, `connect` from Task 5, and `Caller.client` from Task 6.
- Produces: `oauth.allowed_person(person_id: int) -> PersonAccess | None`. It asks `oauth_person`. For a refused or unknown person it calls `forget_tokens_of(person_id)` and `end_sessions_of(person_id)` and answers None. An orchestrator that does not answer raises.
- Produces: `oauth.forget_tokens_of(person_id: int, before: datetime | None = None) -> None`, which deletes the person's access tokens, refresh tokens, and codes, or only those made before `before`. Approvals stay.
- Produces: `oauth.caller_for(token: str) -> Caller | None`. It looks the token up by its checksum as 3.4.2 does, and refuses one that has expired, was issued for another resource, or has no approval. It asks `allowed_person`, and deletes and refuses a token made before the person's `void_before`. The caller has `token=""`, `client` from `client_name`, `may_approve` only when the scope is `runs` (ruling, final review: a read-only client never answers for a run), the approval's allowance, `scope="read"` unless both the token and the approval say `runs`, and `limited` when the approval lists repositories. `repositories` are those the approval lists that the person can still read, or all the person's when it lists none.

- [ ] **Step 1: Write the failing tests**

In `tests/test_web_endpoint.py`, each with a token from `connect`:
- `test_an_oauth_token_calls_a_tool`: `tools/call` of `list_apps` with the access token reaches the orchestrator for octocat. The endpoint asked `oauth_person` and never `agent_token`.
- `test_an_oauth_caller_is_the_approved_client`: a capture of the caller shows `client == "Claude"`, `token == ""`, `may_approve`, `allowance_usd == "3.25"`, and the approval's repositories that octocat can still read.
- `test_a_read_approval_makes_a_read_caller`.
- `test_an_expired_oauth_token_is_refused`: with its expiry passed, 401 with `error="invalid_token"` and the resource metadata's address.
- `test_a_token_without_an_approval_is_refused`.
- `test_a_refused_person_gets_401_and_loses_their_tokens`: with the fake answering `allowed=False`, 401. The person's access tokens, refresh tokens, and codes are gone, their sessions have ended, and the approval stays.
- `test_a_token_made_before_a_refusal_stays_void`: the fake answers `allowed=True` with `void_before` after the token was made. The answer is 401 and the token and its refresh token are gone. A connection made after `void_before` works (Review focus 1).
- `test_an_orchestrator_that_does_not_answer_gives_503`.
- `test_the_401_leads_to_both_documents`: the `WWW-Authenticate` header's `resource_metadata` serves the resource document, and its first authorisation server's `/.well-known/oauth-authorization-server` names the same issuer.

In `tests/test_web_oauth.py`:
- `test_a_refused_person_cannot_refresh` and `test_a_refused_person_cannot_swap_a_code`: each fails with `invalid_grant` and leaves the person no tokens.

In `tests/test_web.py`:
- `test_a_refused_person_loses_their_oauth_tokens_on_their_next_page`, through `current_person`.
- `test_a_refused_sign_in_deletes_their_oauth_tokens`.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_web_endpoint.py tests/test_web_oauth.py tests/test_web.py -q -k "oauth or refused or void or 401"`
Expected: the OAuth tests fail with 401 for every token.

- [ ] **Step 3: Take the tokens**

`authorise` sends a `footfall_` token down the agent path as before and any other to `oauth.caller_for`. The comment above `authorise` says that an unknown OAuth token costs one indexed lookup in the web database and no call to the orchestrator. `Validator.validate_code` and `validate_refresh_token` call `allowed_person` for `request.user` once the library has accepted the code or token, and refuse one made before `void_before`. `current_person` and `signin_callback` call `forget_tokens_of` where they end a refused person's sessions.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_web_endpoint.py tests/test_web_oauth.py tests/test_web.py tests/test_web_consent.py tests/test_web_tools.py tests/test_web_run_tasks.py tests/test_web_endpoint_sdk.py -q`
Expected: pass.

- [ ] **Step 5: Commit**

`git commit -m "Accept OAuth access tokens at the endpoint"`

### Task 8: The documents

**Files:**
- Create: `docs/diagrams/connect.svg`, and its two built copies in `docs/images/diagrams/`
- Modify: `docs/architecture.md`, `docs/security.md`, `docs/using-footfall.md`, `CHANGELOG.md`, `AGENTS.md` (the layout table), and `docs/design.md` only where a line has become wrong
- Test: `tests/test_docs_story.py`, `tests/test_doc_links.py`, and the documentation tests that already run

- [ ] **Step 1: Draw the diagram**

Draw `docs/diagrams/connect.svg` by hand in the style of `sign-in.svg`. It shows the client, Footfall's web process, GitHub, and the orchestrator. It has five steps. The first is the 401 with the two documents. The second is the consent page with sign-in through GitHub. The third is the approval the orchestrator records. The fourth is the code and its swap for tokens. The last is a call to `/mcp` that asks the orchestrator about the person. Run `python3 docs/diagrams/build.py`.

- [ ] **Step 2: Write the changes**

- **architecture.md:** a new section, "The OAuth server", after "Agent tokens", with the diagram and an alt text that gives every step. It covers the Person model, the routes, the consent page, the rules for redirect addresses, the lifetimes, the two documents, `approve_client` and `oauth_person`, and that clients reach Footfall only from 8b. "Signing in" says sign-in returns to the consent page. "The MCP endpoint" replaces the sentence that refuses every token not starting with `footfall_`. The hourly check covers OAuth use in the last 30 days, and a refusal voids earlier OAuth tokens.
- **security.md:** "What Footfall keeps" gains the web database's people, approvals, and token checksums. "The MCP endpoint" says an agent reaches `/mcp` with an agent token or an OAuth access token issued for it. It also covers the consent page's `form-action` exception and that every OAuth token of a refused person is deleted on its next use.
- **using-footfall.md:** a section, "Connecting an app", says what the consent page shows and what Approve and Deny do. It has no screenshot until a client can reach the page after 8b.
- **AGENTS.md:** the layout table names `client_approvals.py`.
- **CHANGELOG.md, under Added:** `- Footfall runs an OAuth server for the MCP endpoint. A person approves each client on a consent page and chooses what it can do, its repositories, and its allowance.` and `- The Runs list and a run's page say which client started a run. A client cannot approve a run that an agent token started.`

- [ ] **Step 3: Check the voice**

Run `python3 -I "$V" --register docs` on each changed document, and `python3 -I "$V" --register ui` on the new interface text in `consent.html`, `consent_refused.html`, `runs.py`, `tools.py`, and `approval.py`. Expected: no errors. Read each changed sentence back against the skill.

- [ ] **Step 4: Run the documentation tests and the hooks**

Run: `uv run pytest tests/test_docs_story.py tests/test_doc_links.py -q && SKIP=pytest uv run pre-commit run --all-files`
Expected: pass.

- [ ] **Step 5: Commit**

`git commit -m "Describe the OAuth server in the documents"`

3.4.2's own answers, read from the installed package on 16 December 2026:

- Two settings the table counts as fallbacks are in the library. `REFRESH_TOKEN_REUSE_PROTECTION` revokes the family, so there is nothing to stop and report. The refresh lapse has a setting, but it only reclaims rows, so `Validator.validate_refresh_token` still refuses a token made more than 30 days ago.
- The issuer fallback applies. The library derives `iss` from a route Footfall does not serve, so `ConsentView.redirect` adds it and `COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS` stays off.
- An access token is found by `sha256` of its value in `token_checksum`, through `AccessToken.objects.filter(token_checksum=...)`. With `COMPLIANT_BCP_RFC9700_TOKEN_STORAGE` on, the `token` column is stored blank and only the checksum remains.
- A token records its resource: `AccessToken.resource`, `RefreshToken.resource`, and `Grant.resource` are JSON lists. The endpoint compares the access token's list with `oauth.resource()`.
