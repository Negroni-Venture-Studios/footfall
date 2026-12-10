# Agent tokens implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Each person makes, lists, and revokes their own agent tokens on a new Tokens page. The orchestrator keeps only each token's digest, finds the person behind a digest, and keeps checking the access of everyone who holds a token.

**Architecture:** Two new tables in the run database hold the tokens and each token's list of repositories. `footfall/agent_tokens.py` holds the orchestrator's work on them, and four new operations reach it over the socket. The web process makes each token's value, shows it once, and sends the orchestrator only its SHA-256 digest. The hourly access check covers people with an unexpired token as well as those with an open session. Every place that ends someone's access revokes their tokens. The endpoint that accepts the tokens comes in pull request 6, which uses the lookup this pull request adds.

**Tech stack:** Python 3.12, Django 6.0, `asgiref`, and pytest.

**Spec:** [docs/specs/2026-12-10-phase-4-agents-design.md](../specs/2026-12-10-phase-4-agents-design.md), the sections "The endpoint", "Agent tokens", and "Pages", and pull request 5 under "The pull requests". The approved mockups are [the Tokens page](../design/mockups/tokens.html) and [a new token](../design/mockups/tokens-made.html).

## Global constraints

- A token's value is `footfall_` followed by 32 random bytes in base64url, 52 characters in all. Footfall shows it once.
- The orchestrator keeps only the SHA-256 digest of the value, as 64 lowercase hexadecimal characters, and the time it was last used.
- A token has a name, a scope, an expiry, and an allowance. It can be limited to some of the repositories its owner can read.
  - The scope is to start and read runs, or to read only.
  - The expiry is 30 days, 90 days, a year, or never.
  - None ticked means every repository its owner can read.
- Making and revoking a token go in the audit log.
- The hourly access check covers everyone with an open session or an unexpired agent token. A check that refuses someone revokes their agent tokens at once.
- The web process sends the orchestrator only a token's digest. The orchestrator answers with the person, the scope, the repositories, and the allowance.
- The Tokens tab is for everyone. Revoking a token takes one click.
- Approved clients appear on the Tokens page in pull request 8. This pull request shows agent tokens and the form alone.
- The allowance's cap is the run ceiling until an admin sets one. Pull request 7 adds that setting. The default allowance is $5.
- Only the runner talks to Docker. No secret enters a container. Never log a token's value or its digest.
- The pages' strict content security policy allows no scripts and no inline styles.
- No new dependencies.
- Run everything with `uv run`. Run the focused tests locally. CI runs the full suite.
- Every person is named by their GitHub id, an `int`, as `Person.github_id` and the operations' `by` are now.
- Interface text, documentation, the changelog, and commit messages are in British English, in sentence case, and free of em and en dashes. They are written with the writing-voice skill and checked with its `voice_audit.py`. On the laptop that is `V="/Users/aa/Library/Application Support/Claude/local-agent-mode-sessions/d0dfd490-3dba-4c54-b00a-b01802103e40/dafeee61-cf56-45c5-996b-e343dd24d30c/rpm/plugin_01VDnNEwZhrcKWYBYxNdJqzh/skills/writing-voice/scripts/voice_audit.py"`.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.

## Decisions the spec leaves open

These are rulings made while planning. Each says what it costs if it is wrong.

1. **The web process makes the value.** `secrets.token_bytes(32)` gives the bytes. The orchestrator receives only the digest when the token is made, as it does when it is used. No value ever crosses the socket. Nothing is lost if this is wrong, because the orchestrator never needs the value.
2. **The page shows the value in the answer to the form.** It does not redirect, because nothing keeps the value for a second page. `page()` already sends `no-store`. A double press sends the form twice. The second is refused because a person's tokens have distinct names, and the browser shows that refusal. The person then revokes the token that was made and makes another. Wrong, a person who double-clicks never sees the value and must make the token again.
3. **Revoking deletes the token.** The audit log keeps the record. The page lists unexpired tokens only. A lookup refuses an expired token at once. The hourly sweep deletes expired tokens with nothing in the audit log. Wrong, a person cannot see a token that has expired.
4. **A name is 1 to 64 letters, digits, dots, hyphens, and underscores, and a person's tokens have distinct names.** The mockups show names such as `ci-checks` in a monospaced face. Wrong, a person who wants a space in a name must use a hyphen.
5. **The form's values are those of the mockups.** The scope is `runs` or `read`. The expiry is `30`, `90`, `365`, or `never`. The repositories are `owner/name`, one checkbox each. The allowance is text in dollars. The web process sends them unchanged. The orchestrator checks them and refuses with the message the page shows, as Settings does.
6. **The allowance is from $0 to the cap, in dollars with at most two decimal places.** Blank text gives the default, $5, or the cap when that is lower. $0 makes every full run wait for approval. A read-only token starts no runs, so it keeps no allowance, whatever the form sent. The page shows "None" for it.
7. **A limited token's repositories are those it lists that its owner can still read.** The lookup answers `limited` beside the list. A limited token whose owner can no longer read any of its repositories reaches none. It never falls back to every repository. The spec allows no other reading.
8. **The lookup records use at most once a minute.** The page shows the time to the minute. A caller may make 120 requests a minute. Each request would otherwise write a row.
9. **The lookup refuses an unknown digest, an expired token, and a person who is not allowed with the same message**, "That token is not valid." A caller then learns nothing about whose token it held.
10. **Every place that ends someone's access revokes their tokens.** That is the hourly check, a refused sign-in, the webhook's revocation of the App's authorisation, and the App's removal or suspension. Each token revoked gets its own `token_revoked` entry in the audit log. Its detail is the token's name and "when access ended".
11. **No admin view of other people's tokens.** The spec gives each person their own. An admin who removes someone from the team ends their tokens through the access check.
12. **The token tables live in the run database,** as the spec says, beside `Person`. A token's rows go when its person's row goes.
13. **Native execution.** Task 2's operations feed Tasks 3 and 4. One implementer keeps the names consistent, with a fresh review of the branch at the end.

## Review focus

1. **A person with no tokens and no session.** A query that joins tokens can match a person with none because a missing token's expiry reads as null. The hourly check must not ask GitHub about them. Task 3 pins it.
2. **A limited token whose repositories have all gone.** It must reach no repository and never every repository. Task 2 pins it.
3. **A repository forged into the form,** one the person cannot read or one that is not `owner/name`. It is refused, and no token is made. Task 2 pins it.
4. **Another person's token id in the address to revoke.** It is refused with the message for a token that does not exist, and the other person's token stays. Task 2 pins it.
5. **The value on any page but the one that made it.** The list and the audit log show the name only. Nothing writes the value or its digest to a log. Task 4 pins it with a captured log.

---

### Task 1: The tables, the value, and the audit's new entries

**Files:**
- Create: `footfall/token_value.py`
- Create: `footfall/runs/migrations/0009_agent_tokens.py`
- Modify: `footfall/runs/models.py` (`AgentToken`, `AgentTokenRepository`, `AuditEvent.Action`)
- Modify: `footfall/web/admin.py` (`_ACTIONS`)
- Test: `tests/test_token_value.py`, `tests/test_runs_models.py`, `tests/test_web_admin.py`

**Interfaces:**
- Produces, in `footfall.token_value`, with the standard library alone:
  - `PREFIX: Final = "footfall_"`
  - `new_value() -> str`
  - `digest(value: str) -> str`, the SHA-256 of the value's UTF-8 bytes in lowercase hexadecimal
  - `DIGEST_PATTERN: Final = re.compile(r"[0-9a-f]{64}")`
- Produces, in `footfall.runs.models`:
  - `AgentToken`:
    - `person` is a foreign key to `Person`, with `on_delete=CASCADE` and `related_name="agent_tokens"`;
    - `name` is a `CharField(max_length=64)`;
    - `digest` is a `CharField(max_length=64, unique=True)`;
    - `scope` is a `CharField(max_length=8)` with the choices `runs` and `read`;
    - `allowance_usd` is a `DecimalField(max_digits=10, decimal_places=2, null=True)`;
    - `made_at` is a `DateTimeField()`;
    - `expires_at` and `last_used_at` are `DateTimeField(null=True)`.
    - A `UniqueConstraint` on `person` and `name` is named `token_name_once`.
  - `AgentTokenRepository` has `token`, a foreign key to `AgentToken` with `on_delete=CASCADE` and `related_name="repositories"`, and `repository`, a `CharField(max_length=140)`. A `UniqueConstraint` on both is named `token_repository_once`.
  - `AuditEvent.Action` gains `TOKEN_MADE = "token_made"` and `TOKEN_REVOKED = "token_revoked"`.
- `_ACTIONS` gains `"token_made": "Token made"` and `"token_revoked": "Token revoked"`.

- [ ] **Step 1: Write the failing tests**
  - `tests/test_token_value.py`:
    - `test_a_value_is_the_prefix_and_32_random_bytes`: 52 characters, starting `footfall_`. The rest decodes as base64url, with `=` padding added, to 32 bytes. A hundred values are distinct.
    - `test_a_value_fits_the_bearer_token_syntax`: it matches `stdmcp.auth`'s pattern for a token.
    - `test_the_digest_is_sha_256_in_hex`: `digest("footfall_abc") == hashlib.sha256(b"footfall_abc").hexdigest()`, and it matches `DIGEST_PATTERN`.
  - `tests/test_runs_models.py`:
    - `test_a_person_cannot_have_two_tokens_with_one_name`: `IntegrityError`.
    - `test_two_tokens_cannot_share_a_digest`: `IntegrityError`.
    - `test_a_tokens_repositories_go_with_it`: deleting the token deletes its rows.
    - `test_the_migrations_match_the_models` already exists and must pass.
    - `tests/test_audit.py`'s test that the audit log stays append-only must still pass after `0009`.
  - `tests/test_web_admin.py`: the test that lists every kind and its label gains the two new kinds.

- [ ] **Step 2: Run them**

Run: `uv run pytest tests/test_token_value.py tests/test_runs_models.py tests/test_web_admin.py tests/test_audit.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'footfall.token_value'` and no `AgentToken`.

- [ ] **Step 3: Write the module and the models, and make the migration**

Run: `FOOTFALL_DATABASE=$(mktemp) uv run django-admin makemigrations runs --name agent_tokens --settings footfall.settings`
Expected: `0009_agent_tokens.py` with two `CreateModel` operations and an `AlterField` of `auditevent.action`. Give it a one-line docstring, as the others have. The `AlterField` changes only choices, as `0007_run_stopped` did. SQLite then does not rebuild the audit table, and its triggers stay.

- [ ] **Step 4: Run them again**

Run: `uv run pytest tests/test_token_value.py tests/test_runs_models.py tests/test_web_admin.py tests/test_audit.py -q && uv run mypy`
Expected: all pass.

- [ ] **Step 5: Commit**: "Add the tables for agent tokens and the audit's entries for them"

---

### Task 2: The orchestrator's operations

**Files:**
- Create: `footfall/agent_tokens.py`
- Modify: `footfall/orchestrator/server.py` (`_OPS`, `WEB_OPERATIONS`, `answer`, the module's docstring, a `_DIGEST` field check, a `_REPOSITORIES` field check)
- Modify: `footfall/orchestrator/client.py`, `footfall/web/orchestrator.py`, `tests/web_fakes.py`
- Modify: `docs/architecture.md`. It gains a section, "Agent tokens", after "Settings", with the four operations in a table like that of Settings. The count and list of `WEB_OPERATIONS` under "The commands" go from eighteen to twenty-two.
- Test: `tests/test_agent_tokens.py`, `tests/test_orchestrator_protocol.py`, `tests/test_orchestrator_client_parsing.py`

**Interfaces:**
- Consumes: Task 1's models and `DIGEST_PATTERN`.
- Produces, in `footfall.agent_tokens`. Each function is synchronous and runs in the caller's transaction. A refusal raises `TokenRefused(message)`, which the server turns into its own `Refused`, as it does with `SettingsRefused`.
  - `DEFAULT_ALLOWANCE: Final = Decimal("5.00")`, `NAME_PATTERN`, `SCOPES: Final = ("runs", "read")`, and `EXPIRIES: Final = {"30": 30, "90": 90, "365": 365, "never": None}`.
  - `listing(person: Person, now: datetime) -> list[dict[str, object]]`. It gives the person's unexpired tokens, newest first. Each has `id`, `name`, `scope`, `repositories` (sorted), `allowance_usd` (text with two decimals, or `None`), `expires_at`, and `last_used_at` (ISO 8601 or `None`).
  - `make(person: Person, *, name: str, scope: str, repositories: list[str], expires: str, allowance: str, digest: str, cap: Decimal, now: datetime) -> int`. It returns the new token's id and records `token_made` with the detail `<name>, start and read runs` or `<name>, read runs`.
  - `revoke(person: Person, token_id: int, now: datetime) -> None`. It deletes the person's token and records `token_revoked` with the token's name.
  - `revoke_all(person_id: int, login: str, now: datetime) -> int` deletes every token the person holds. It records one `token_revoked` for each, with the detail `<name>, when access ended`, and returns how many.
  - `look_up(digest: str, now: datetime) -> dict[str, object]`. It gives `person`, `login`, `scope`, `limited`, `repositories`, and `allowance_usd`. It records the use when `last_used_at` is empty or over a minute old.
  - `holds_token(person_id: int, now: datetime) -> bool`.
  - `drop_expired(now: datetime) -> int`.
- Produces four operations. The first three refuse anyone who is not allowed, through `_viewer(by)`. All four are in `WEB_OPERATIONS`.
  - `tokens {by}` answers `{"tokens": [...], "allowance_most": "<cap>", "allowance_default": "<default>"}`.
  - `make_token {by, name, scope, repositories, expires, allowance, digest}` answers `{"id": n}`. `repositories` is a list of `owner/name`. The cap is the run ceiling that `load(self._base)` gives.
  - `revoke_token {by, token}` answers `{}`.
  - `agent_token {digest}` answers what `look_up` gives.
- Produces, in `footfall.orchestrator.client`:
  - `TokenRow(id: int, name: str, scope: str, repositories: tuple[str, ...], allowance_usd: str | None, expires_at: str | None, last_used_at: str | None)`, frozen. It has another name from the model `AgentToken`.
  - `TokensView(tokens: tuple[TokenRow, ...], allowance_most: str, allowance_default: str)`, frozen.
  - `TokenHolder(person: int, login: str, scope: str, limited: bool, repositories: tuple[str, ...], allowance_usd: str | None)`, frozen.
  - `parse_tokens(data: object) -> TokensView` and `parse_token_holder(data: object) -> TokenHolder`.
  - Methods:
    - `tokens(by: int) -> TokensView`
    - `make_token(by: int, *, name: str, scope: str, repositories: list[str], expires: str, allowance: str, digest: str) -> int`
    - `revoke_token(by: int, token: int) -> None`
    - `agent_token(digest: str) -> TokenHolder`
  - The web process's `Orchestrator` protocol and `FakeOrchestrator` gain the four. The fake keeps tokens in a dict and records each call in `calls`. It gains `allowance_most: str = "12.00"` and `allowance_default: str = "5.00"` for the answer to `tokens`.
- The refusals, word for word:
  - `A token's name must be 1 to 64 letters, digits, dots, hyphens, and underscores.`
  - `You already have a token called <name>.`
  - `Choose what the token can do.`
  - `Choose when the token expires.`
  - `You cannot read <owner/name> on GitHub.`
  - `The allowance must be dollars from 0 to <cap>, with at most two decimal places, not '<text>'.`
  - `There is no such token.`
  - `That token is not valid.`

- [ ] **Step 1: Write the failing tests**
  - `tests/test_agent_tokens.py`, on the `database` fixture, with `NOW = datetime(2026, 12, 10, 9, 30, tzinfo=UTC)`, `CAP = Decimal("12.00")`, and a person who reads `acme/shop` and `acme/blog`:
    - `test_a_token_keeps_what_the_form_said`: `make(..., name="ci-checks", scope="runs", repositories=["acme/shop"], expires="30", allowance="7.50", ...)` then `listing` gives one entry. It has `allowance_usd == "7.50"`, `expires_at` 30 days after `NOW`, `repositories == ["acme/shop"]`, and `last_used_at is None`.
    - `test_a_blank_allowance_is_the_default_or_the_cap` gives `"5.00"` with a cap of 12, and `"3.00"` with a cap of 3.
    - `test_the_allowance_is_from_0_to_the_cap`. These are accepted: `"0"`, `"0.00"`, and `"12"`. These are refused with the allowance's message: `"12.01"`, `"-1"`, `"1.005"`, `"five"`, `"nan"`, and `"1e3"`.
    - `test_a_read_only_token_keeps_no_allowance`: `scope="read"` with `allowance="9"` gives `allowance_usd is None`.
    - `test_a_name_is_checked`. These are refused: `""`, 65 characters, `"ci checks"`, and `"ci/checks"`. A second `ci-checks` gives `You already have a token called ci-checks.`
    - `test_a_forged_form_makes_no_token`. Each of these is refused and leaves no row: a scope of `admin`, an expiry of `7`, a repository of `acme/secret`, and a repository of `not a repository`.
    - `test_making_and_revoking_go_in_the_audit_log`: `token_made` with `ci-checks, start and read runs`, then `token_revoked` with `ci-checks`.
    - `test_another_persons_token_cannot_be_revoked`: `revoke(other, id, NOW)` gives `There is no such token.` and the token stays.
    - `test_a_lookup_finds_the_person_scope_repositories_and_allowance`: `limited` false and `repositories == ["acme/blog", "acme/shop"]` for an unlimited token.
    - `test_a_limited_token_reaches_what_its_owner_still_reads`: with `acme/shop` gone from the person's `Readable`, a token limited to `acme/shop` gives `limited` true and `repositories == []`.
    - `test_a_lookup_refuses_alike`: an unknown digest, a token past its expiry, and a token of a person with `allowed=False` each give `That token is not valid.`
    - `test_a_lookup_records_use_once_a_minute`: two lookups 30 seconds apart give `last_used_at` of the first. A third, 61 seconds after the first, moves it.
    - `test_expired_tokens_are_dropped_and_hidden`: `listing` leaves out a token past its expiry, and `drop_expired` deletes it.
    - `test_revoking_all_records_each_token`: two tokens give two `token_revoked` entries, each `<name>, when access ended`.
  - `tests/test_orchestrator_protocol.py`:
    - The literal sets of operations and web operations gain `tokens`, `make_token`, `revoke_token`, and `agent_token`.
    - `test_token_operations_refuse_someone_not_allowed`: ids 3 and 4 of `an_admin_and_others()` get `NO_ACCESS` from the first three.
    - `test_a_token_round_trips_through_the_client`, with `callers={os.getuid(): WEB_OPERATIONS}`, calls `make_token`, `tokens`, `agent_token`, `revoke_token`, and `tokens` again, in that order.
    - `test_a_digest_must_be_64_hex_characters`: `make_token` and `agent_token` with `"ABC"` are refused by the field check.
  - `tests/test_orchestrator_client_parsing.py`: `parse_tokens` and `parse_token_holder` raise `OrchestratorError` for a missing field, a wrong type, and a list of repositories with a number in it.

- [ ] **Step 2: Run them**

Run: `uv run pytest tests/test_agent_tokens.py tests/test_orchestrator_protocol.py tests/test_orchestrator_client_parsing.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'footfall.agent_tokens'` and the four operations unknown.

- [ ] **Step 3: Write the module and the operations.**
  - The allowance is parsed with the pattern `_DOLLARS` of `footfall/orchestrator/settings.py` and `Decimal`. The cents are checked with `amount == amount.quantize(Decimal("0.01"))`. `math.isfinite` is not needed once the pattern has matched.
  - The server's methods follow `_set_person_ceiling`. Each runs `_viewer` and the work in one `transaction.atomic()`, through `sync_to_async`, with `self._clock()` for the time.
  - The `_REPOSITORIES` check accepts a list of up to 100 strings, each of which passes `_is_repository`.
  - `docs/architecture.md` describes the four operations, the digest, and the once-a-minute record of use.

- [ ] **Step 4: Run them again**

Run: `uv run pytest tests/test_agent_tokens.py tests/test_orchestrator_protocol.py tests/test_orchestrator_client_parsing.py tests/test_web.py -q && uv run mypy`
Expected: all pass.

- [ ] **Step 5: Commit**: "Make, list, revoke, and look up agent tokens in the orchestrator"

---

### Task 3: The access check covers token holders

**Files:**
- Modify: `footfall/accounts.py` (`_open_sessions`, which becomes `_to_check`, `_save_check`, `_save_sign_in`, `_revoke`, `_end_access`, and the docstring of `check_open_sessions`)
- Modify: `footfall/orchestrator/server.py` (`_sweep_once`)
- Modify: `docs/architecture.md` (the sections "Signing in" and "Changes on GitHub")
- Test: `tests/test_accounts.py`, `tests/test_orchestrator_protocol.py` (`_sweep_once`)

**Interfaces:**
- Consumes: `revoke_all`, `holds_token`, and `drop_expired` from Task 2.
- Produces:
  - `_holders(now: datetime) -> QuerySet[Person]` gives everyone with `session_until > now` or an unexpired token. It finds the tokens with `Exists(AgentToken.objects.filter(person=OuterRef("pk")).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now)))` and never with a join.
  - `_to_check(now: datetime) -> list[tuple[int, str]]` replaces `_open_sessions`. It gives the ids and logins of `_holders(now)` in the order `_open_sessions` used.
  - `_end_access` loops over `_holders(now)` in place of the people with an open session.

- [ ] **Step 1: Write the failing tests** in `tests/test_accounts.py`, with `github_fake()` and `installed(...)` as the check's tests use them now:
  - `test_the_check_asks_about_a_token_holder_without_a_session`: the check asks GitHub about a person with `session_until=None` and a token that never expires. Their `Readable` rows change to GitHub's answer.
  - `test_the_check_skips_people_with_neither`: the check asks GitHub about neither a person with no session and no tokens nor a person whose only token has expired. `github_fake()` records no call for either.
  - `test_a_refusal_revokes_the_holders_tokens`: GitHub's answer refuses the person. Their tokens are gone, and the audit log has `access_lost` and then one `token_revoked` for each.
  - `test_a_refused_sign_in_revokes_tokens`, `test_revoking_the_apps_authorisation_revokes_tokens`, and `test_the_apps_removal_revokes_every_token` each end with no `AgentToken` rows for the people concerned.
  - `test_a_check_cannot_restore_a_token_holder_revoked_after_it_read_the_list`: `test_a_check_cannot_restore_someone_revoked_after_it_read_the_list` repeated for a token holder without a session. That test and its neighbour near line 880 monkeypatch `accounts_module._open_sessions`. Each patch moves to `_to_check`.
  - `test_the_sweep_drops_expired_tokens`: one `_sweep_once` deletes a token past its expiry and keeps an unexpired one.

- [ ] **Step 2: Run them**

Run: `uv run pytest tests/test_accounts.py tests/test_orchestrator_protocol.py -q -k "token or neither or holder or sweep_drops"`
Expected: FAIL. The check skips a holder without a session.

- [ ] **Step 3: Change the check.**
  - `_save_check` keeps its test of `session_until is None`. It returns early when that is true and `holds_token(person_id, started)` is false.
  - Wherever `allowed` becomes false, `revoke_all` runs in the same transaction. It runs after `access_lost` is recorded, or after `sign_in_refused` in `_save_sign_in`.
  - `_sweep_once` gains a third step, `drop_expired`. It logs a `DatabaseError` by its class, as the other two steps do.
  - The docstrings and `docs/architecture.md` say "an open session or an unexpired agent token" where they now say "an open session".

- [ ] **Step 4: Run them again**

Run: `uv run pytest tests/test_accounts.py tests/test_orchestrator_protocol.py -q && uv run mypy`
Expected: all pass.

- [ ] **Step 5: Commit**: "Check the access of everyone who holds an agent token"

---

### Task 4: The Tokens page

**Files:**
- Create: `footfall/web/tokens.py`, `footfall/web/templates/footfall/tokens.html`
- Modify: `footfall/web/urls.py`, `footfall/web/chrome.py` (`_TABS`), `footfall/web/templates/footfall/base.html` (the tabs)
- Modify: `footfall/web/static/footfall.css`, only for what the mockups use that it lacks
- Test: `tests/test_web_tokens.py`, `tests/test_web_chrome.py`. A person who is not an admin is made after `sign_in` with `dataclasses.replace(orchestrator.people[OCTOCAT], admin=False)`, as `tests/test_web.py` does near line 1316.

**Interfaces:**
- Consumes: Task 1's `new_value` and `digest`. Task 2's `tokens`, `make_token`, and `revoke_token` through `orchestrator.connect()`. `current_person(request).repositories` for the checkboxes.
- Produces:
  - `tokens_page(request)` for `GET` and `POST` at `/tokens`;
  - `revoke(request, token: int)` for `POST` at `/tokens/<int:token>/revoke`;
  - the tab `tokens`, between Runs and Settings, for everyone signed in.

- [ ] **Step 1: Write the failing tests** in `tests/test_web_tokens.py`. Use `client`, `orchestrator`, and `sign_in` from `tests/test_web.py`, with a person who is not an admin as well as `OCTOCAT`.
  - `test_the_tokens_tab_is_for_everyone`: a person who is not an admin sees the tabs Runs and Tokens. An admin sees Runs, Tokens, Settings, and Audit log, in that order. `aria-current="page"` sits on Tokens at `/tokens`.
  - `test_the_page_lists_each_token_as_the_mockup_does`. The row for an unlimited `runs` token reads its name, `Start and read runs`, `Every repository you can read`, `$5.00`, its expiry as `9 Jan 2027`, and `Never` for last used. A `read` token shows `Read runs` and `None`. A form posts to `/tokens/<id>/revoke`.
  - `test_the_form_offers_the_persons_repositories`: one checkbox named `repositories` for each of `READABLE`, none ticked. The hint says `None ticked means every repository you can read.` The allowance's hint ends `At most $12.00.`
  - `test_making_a_token_shows_its_value_once`. The answer to the form is 200 with `Cache-Control: no-store`. It holds `Your new token,` with the name, one value of 52 characters that starts `footfall_`, and `Copy it now. Footfall keeps only a digest and cannot show it again.` The fake's `make_token` call carries `hashlib.sha256(value.encode()).hexdigest()` and no value. The table under it lists the new token, because the view calls `tokens` again after `make_token`. A `GET` of `/tokens` afterwards does not hold the value.
  - `test_a_refused_token_shows_why_and_keeps_what_was_typed`: the fake refuses with `You already have a token called ci-checks.` The answer is 400 with that message, the name, the ticked boxes, and the allowance as they were typed.
  - `test_revoking_takes_one_click`: a `POST` to `/tokens/7/revoke` calls `revoke_token(by, 7)` and redirects to `/tokens`. `GET` there gives 405.
  - `test_the_forms_need_the_csrf_token`: with `enforce_csrf_checks=True`, both forms without the token give 403.
  - `test_signed_out_people_go_to_sign_in`: `/tokens` redirects to `/signin`.
  - `test_no_value_or_digest_reaches_the_log`: with `caplog` at `DEBUG`, making a token logs neither the value nor its digest.

- [ ] **Step 2: Run them**

Run: `uv run pytest tests/test_web_tokens.py tests/test_web_chrome.py -q`
Expected: FAIL, with `/tokens` not found.

- [ ] **Step 3: Build the page from the mockups.**
  - The markup of `docs/design/mockups/tokens.html` and `tokens-made.html` gives the page, less the section "Approved clients".
  - The view follows `runs_page`'s pattern:
    - `current_person`, or a redirect to `/signin`;
    - `async_to_sync(orchestrator.connect().tokens)(person.id)`;
    - `page(request, "footfall/tokens.html", context, status)`.
  - The value is made only after the form passes the web process's own check that its fields are present. Its digest goes to `make_token`.
  - Dates show as `%-d %b %Y`, and the last use as `%-d %b %H:%M` in UTC, as the mockups show them.

- [ ] **Step 4: Run them again**

Run: `uv run pytest tests/test_web_tokens.py tests/test_web_chrome.py tests/test_web.py -q && uv run mypy`
Expected: all pass.

- [ ] **Step 5: Look at it.** Write the page's HTML from the test client to a scratch folder, once with a token listed and once just after one is made. Put `footfall.css` beside it. Open both in the browser pane, in light and dark, at a desktop's width and at a phone's. They should match the mockups' images in `docs/images/mockups/`.

- [ ] **Step 6: Commit**: "Add the Tokens page for making and revoking agent tokens"

---

### Task 5: The documents

**Files:**
- Modify: `CHANGELOG.md`, `docs/using-footfall.md`, `docs/security.md`, and `AGENTS.md`'s layout table

- [ ] **Step 1: Write them.**
  - The changelog's line under "Added": "A Tokens page where each person makes and revokes agent tokens. The orchestrator keeps only a digest of each."
  - `docs/using-footfall.md` says what a token is for, what each field does, that the page shows the value once, and that revoking takes one click. It has no screenshot yet. The screenshots are made again before release.
  - `docs/using-footfall.md` has the section "Tokens" after "A run's page".
  - `docs/security.md`, under "What Footfall keeps", says that Footfall keeps only the SHA-256 digest of each agent token and when it was last used. It also says that losing access revokes every token.
  - The row for `footfall/` in `AGENTS.md`'s layout table names the agent tokens (`agent_tokens.py`, `token_value.py`). This is a factual fix, made in the pull request that makes the line wrong.

- [ ] **Step 2: Check the writing**

Run: `python3 -I "$V" --register docs docs/using-footfall.md`, and the same for `docs/security.md`, `docs/architecture.md`, and `CHANGELOG.md` with `--register release`. `$V` is the writing-voice skill's `scripts/voice_audit.py`. Also run `python3 -I "$V" --register ui` on the template's text.
Expected: no errors. Read each warning back and fix each that is real.

- [ ] **Step 3: Run the whole check**

Run: `uv run pre-commit run --all-files`
Expected: all pass.

- [ ] **Step 4: Commit**: "Describe agent tokens in the guide and the security notes"
