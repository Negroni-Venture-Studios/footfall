# Phase 3, pull request 5: Settings

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An admin sets the instance's Anthropic key, model, limits, ceilings, team, retention, default personas, and action ceiling on a Settings page, and reads the audit log on a page of its own. Each person has a daily ceiling of $25 unless an admin sets another.

**Architecture:** The run database gains one row of Settings, each person's ceiling, and the person who started a run. The orchestrator resolves each value from that row, then its `FOOTFALL_` setting, then its default, as each run starts. The Anthropic key lives in a key file on the orchestrator's volume, beside the GitHub App's keys. The web process reaches all of it through five new socket operations, each of which names the admin asking, and the orchestrator checks that person before it answers.

**Tech Stack:** Python 3.12+, Django 6.1 (synchronous views, hand-written forms, the strict CSP), asyncio, `decimal`, `footfall/keyfiles.py`, pytest with the fake orchestrator in `tests/web_fakes.py`.

**Spec:** [docs/specs/2026-12-07-phase-3-droplet-design.md](../specs/2026-12-07-phase-3-droplet-design.md), sections "Settings and the audit log", step 5 of "Setting up an instance", pull request 5 under "The pull requests", and "Calls made in this design".

### Smaller calls in this plan

- Each person's spend needs runs that know who started them. This pull request adds `Run.started_by`, a GitHub id or null for the command line, and enforces each person's ceiling for runs that have one. Pull request 6 sets it from the start form.
- The audit entries for runs started and stopped come in pull request 6, with the runs that people start.
- The default personas and the action ceiling have no `FOOTFALL_` setting. They come from Settings or their defaults: every persona, and 30 actions.
- The command line sends no model, no cost ceiling, and no personas unless the command or the manifest names them. The orchestrator then uses the instance's values. The orchestrator, not the command, now reads `FOOTFALL_RUN_COST_CEILING_USD`.
- An admin is a person whose row says `allowed` and `admin`. The web process checks that before showing a page, and the orchestrator checks it again on every operation.
- A blank field clears that value from Settings, so it falls back to its `FOOTFALL_` setting or its default. The page says where each value comes from.
- The key is 20 to 256 characters of `A` to `Z`, `a` to `z`, `0` to `9`, `-`, and `_`, after surrounding white space is stripped. Nothing removes it once set. An admin replaces it.

## Global Constraints

- Run everything with `uv run`. mypy is strict over `footfall`, `tests`, and `scripts`. pytest treats warnings as errors. The coverage floor is 90%.
- Write each test first and see it fail for the reason you expect (AGENTS.md, "Test first").
- The laptop is shared. Run each task's own test files while you build. The controller runs the whole suite and `pre-commit` once, after Task 8, having announced it to the other sessions 15 minutes ahead.
- AGENTS.md rule 7: never log the Anthropic key. It never appears in a log line, an audit entry, an exception message, a socket reply, or a page, except its last four characters.
- AGENTS.md rule 3: the key never enters a container. It goes from the key file to `anthropic.AsyncAnthropic(api_key=...)` in the orchestrator's process.
- AGENTS.md rule 9: no new dependency.
- The key file is `anthropic-key`, mode 0600, beside `github-app.pem`, written and read only through `footfall/keyfiles.py`.
- Each person's daily ceiling is $25 unless an admin sets another. Days are UTC days, as the instance's daily ceiling is.
- Settings values override `FOOTFALL_` settings. The runner's run lifetime and the disk budget stay in the environment, as now.
- Every new socket operation is a web operation and takes `by`, the GitHub id of the person asking.
- Interface and documentation text: British English, sentence case, no em or en dashes, ranges with "to".
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`. Work on the branch `phase-3-settings`, never on `main`.

## Review Focus

1. **An admin lowers the limits while runs are going.** A run already running carries on. The queue starts nothing new until the new limits allow it. Test: Task 2 `test_lowering_personas_at_once_stops_no_running_run`.
2. **A pasted key with a newline or spaces around it.** The orchestrator strips surrounding white space, then checks the key. Test: Task 4 `test_a_key_pasted_with_white_space_around_it_is_kept_without_it`.
3. **Someone who is not an admin posts the form directly, or an admin loses the role between loading the page and posting it.** The web process refuses with 403. The orchestrator refuses too, and nothing changes. Tests: Task 5 `test_a_person_who_is_not_an_admin_is_refused_every_operation`; Task 6 `test_a_person_who_is_not_an_admin_gets_403_from_every_settings_address`.
4. **Two values that cannot hold together, such as personas in a run above personas running at once.** The change is refused with a message that names both, and nothing is saved. Test: Task 1 `test_a_change_that_breaks_a_rule_between_values_saves_nothing`.
5. **The key leaks.** It appears nowhere but the key file, except its last four characters. Test: Task 5 `test_the_key_appears_in_no_log_reply_or_audit_entry`.

---

## Files

| File | What changes |
|---|---|
| `footfall/runs/models.py` and a new migration | `InstanceSettings` (one row), `Person.day_ceiling_usd`, `Run.started_by`, two audit actions |
| `footfall/orchestrator/instance_settings.py` (new) | The names, the rules, how a value resolves, and the change with its audit entries |
| `footfall/orchestrator/settings.py` | `Limits` gains the run's cost ceiling and which values the environment set |
| `footfall/orchestrator/server.py`, `queue.py`, `run.py`, `client.py` | Values read as each run starts; the five operations |
| `footfall/spend.py` | Each person's daily ceiling, and each person's spend |
| `footfall/anthropic_key.py` (new), `footfall/tester/model.py` | The key file, and the client made with it |
| `footfall/__main__.py`, `footfall/commands.py` | The command line leaves the model, the ceiling, and the personas to the instance |
| `footfall/web/admin.py` (new), `footfall/web/urls.py`, `footfall/web/orchestrator.py`, templates | The Settings page and the audit log's page |
| `tests/test_instance_settings.py` (new), `tests/test_web_admin.py` (new) | Their tests, and the changes to the existing test files each task names |
| Docs | `docs/architecture.md`, `docs/security.md`, `CHANGELOG.md` |

---

### Task 1: What Settings holds and how each value resolves

**Files:**
- Modify: `footfall/runs/models.py`, `footfall/orchestrator/settings.py`
- Create: `footfall/runs/migrations/00NN_settings.py` (the next number), `footfall/orchestrator/instance_settings.py`
- Test: `tests/test_instance_settings.py`, `tests/test_orchestrator_settings.py` (or the file that tests `load_limits` today)

**Interfaces:**
- Produces:
  - `InstanceSettings` model: `id` SmallInt pk default 1 with a `CheckConstraint` `id=1` (as `Instance` has), and nullable `model` (CharField 100), `personas_per_run`, `personas_at_once`, `queued_runs`, `retention_days`, `max_actions` (PositiveIntegerField), `run_ceiling_usd`, `day_ceiling_usd` (DecimalField 10,2), `default_personas` (JSONField, a list of persona ids). Null means not set in Settings. The team stays in `Instance.team`.
  - `Person.day_ceiling_usd` (DecimalField 10,2, null). `Run.started_by` (BigIntegerField, null, indexed): the GitHub id of the person who started it, null for the command line. `Run.max_actions` (PositiveSmallIntegerField, default 30): the action ceiling the run's testers get.
  - `AuditEvent.Action.SETTING_CHANGED = "setting_changed"`, `AuditEvent.Action.KEY_CHANGED = "key_changed"`.
  - `Limits` gains `run_ceiling_usd: Decimal` (from `FOOTFALL_RUN_COST_CEILING_USD`, default 12, the rule `is_cost_ceiling` applies today) and `from_environment: frozenset[str]`, the names below that the environment set.
  - In `instance_settings.py`:
    - `NAMES: Final = ("model", "personas_per_run", "personas_at_once", "queued_runs", "run_ceiling_usd", "day_ceiling_usd", "team", "retention_days", "default_personas", "max_actions")`.
    - `ENVIRONMENT: Final[Mapping[str, str]]`, the `FOOTFALL_` name of each value that has one.
    - `PERSON_DAY_CEILING_USD: Final = Decimal("25")`, `DEFAULT_ACTIONS: Final = 30`, `MOST_ACTIONS: Final = 200`.
    - `type Source = Literal["settings", "environment", "default"]`.
    - `@dataclass(frozen=True) class Effective` with one field per name (`model: str`, `personas_per_run: int`, `personas_at_once: int`, `queued_runs: int`, `run_ceiling_usd: Decimal`, `day_ceiling_usd: Decimal`, `team: str`, `retention_days: int`, `default_personas: tuple[str, ...]`, `max_actions: int`) and `sources: Mapping[str, Source]`, plus `def limits(self) -> Limits`.
    - `def resolve(row: InstanceSettings | None, team: str, base: Limits) -> Effective`, pure.
    - `class SettingsRefused(Exception)`, whose message is for the admin on the page.
    - `def parse(name: str, text: str, *, persona_ids: Collection[str], organisation: bool) -> object | None`: the value from the form's text, `None` for blank text, or `SettingsRefused`.
    - `def load(base: Limits) -> Effective` and `def change(by: int, login: str, texts: Mapping[str, str], base: Limits, *, now: datetime) -> list[str]`, both synchronous, for `sync_to_async`.

- [ ] **Step 1: Write the failing tests.** In `tests/test_instance_settings.py`:
  - `test_a_value_resolves_from_settings_then_the_environment_then_its_default`: with no row and an empty environment `resolve` gives the defaults (`personas_per_run` 12, `run_ceiling_usd` `Decimal("12")`, `max_actions` 30, `model` `DEFAULT_MODEL`, every persona id) with source `"default"`; `FOOTFALL_MAX_QUEUED_RUNS=7` gives 7 with `"environment"`; a row with `queued_runs=3` gives 3 with `"settings"`.
  - `test_each_value_is_parsed_by_its_rule`, parametrised over every name with one good text and one bad text each. Exact rules: personas, queued runs, and retention take the rule `load_limits` applies to their `FOOTFALL_` setting; `personas_per_run` is also at most 32; the run's ceiling takes `is_cost_ceiling`; the day's ceiling takes the rule of `FOOTFALL_DAILY_SPEND_USD`; `max_actions` is a whole number from 1 to 200; `model` is an id that `model_from_spec` accepts and that does not start with `fake:`; `team` is a GitHub team slug of at most 100 characters, refused with "Only an organisation's instance has a team." on a personal instance; `default_personas` is a list of known persona ids without repeats.
  - `test_blank_text_clears_a_value`: `parse(name, "  ", ...)` is `None` for every name.
  - `test_a_change_that_breaks_a_rule_between_values_saves_nothing`: with `personas_at_once` 12 from the environment, `change(..., {"personas_per_run": "13", "queued_runs": "5"})` raises `SettingsRefused` whose message names personas in a run and personas running at once, and neither value is saved. So does `default_personas` with more personas than personas in a run.
  - `test_a_change_records_one_audit_entry_per_value_it_changes`: changing two values and resending a third unchanged writes two `setting_changed` entries, each with the admin's id and login and a detail such as `personas running at once: 12 to 8` (the old value is the effective one, cleared values read `back to 12 from FOOTFALL_MAX_PERSONAS_AT_ONCE` or `back to the default, 12`), and returns the two names.
  - In the `load_limits` tests: `test_the_run_ceiling_comes_from_the_environment` (`FOOTFALL_RUN_COST_CEILING_USD=7.5` gives `Decimal("7.50")`, a bad value raises `LimitsError`) and `test_limits_say_which_values_the_environment_set`.
- [ ] **Step 2: Run them and see them fail** with import errors for the new names.
- [ ] **Step 3: Implement.** The models and the migration; `Limits`' two fields; `instance_settings.py`. `change` runs in one transaction: it parses every text, builds the `Effective` that would result, checks personas in a run against personas running at once and the default personas against personas in a run, saves the row and `Instance.team`, and records the entries through `footfall.audit.record`.
- [ ] **Step 4: Run them and see them pass.** `uv run pytest tests/test_instance_settings.py tests/test_orchestrator_settings.py tests/test_audit.py -q`, then `uv run mypy`.
- [ ] **Step 5: Commit** "Store the instance's settings and resolve each value".

### Task 2: The orchestrator reads the values as each run starts

**Files:**
- Modify: `footfall/orchestrator/server.py`, `footfall/orchestrator/queue.py`, `footfall/orchestrator/run.py`, `footfall/orchestrator/client.py`, `footfall/__main__.py`, `footfall/commands.py`
- Test: `tests/test_orchestrator_protocol.py`, `tests/test_orchestrator_queue.py` (or where `Queue` is tested), `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 1's `load`, `Effective`, `Effective.limits()`.
- Produces: `start`'s `model` and `cost_ceiling_usd` accept null, and its `personas` may be empty: each means the instance's value. `Queue.limits` is a settable attribute that `submit` and the scheduler read each time.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_run_takes_the_instance_values_it_was_not_given`: a row with `model`, `run_ceiling_usd` 3, `default_personas` two ids, and `max_actions` 5; `start` with `model` null, `cost_ceiling_usd` null, and `personas` empty stores a run with that model, ceiling 3.00, and those two personas, and its testers get `Budget(max_actions=5)`.
  - `test_a_value_changed_in_settings_applies_to_the_next_run`: raising `queued_runs` from 1 to 2 between two submits lets the second run queue; the day's ceiling changed in Settings applies to the next run's check.
  - `test_lowering_personas_at_once_stops_no_running_run`: with one run of 4 personas running, lowering personas running at once to 2 leaves it running; a queued run of 2 starts only when it ends.
  - `test_the_sweep_keeps_runs_for_the_days_in_settings`: retention changed to 1 day, the next hourly sweep deletes a run finished 2 days ago.
  - In `tests/test_cli.py`: `test_the_command_leaves_unnamed_values_to_the_instance`: without `--model`, `--cost-ceiling`, and `--personas`, and with a manifest that names no personas, `start` is sent with `model` null, `cost_ceiling_usd` null, and `personas` `[]`. With them, it sends what they say.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** At each `start` the orchestrator loads `Effective` once, sets `queue.limits` and the day's ceiling from it, fills in what `start` left out, and stores the resolved model, ceiling, personas, and action ceiling on the run. `execute` builds its `Budget` from `run.max_actions`. The hourly sweep loads the retention each time. The command stops reading `FOOTFALL_RUN_COST_CEILING_USD`; `--model` has no default; a manifest without personas sends `[]`.
- [ ] **Step 4: Run them and see them pass,** with the existing tests of these files.
- [ ] **Step 5: Commit** "Read the instance's settings as each run starts".

### Task 3: Each person's daily ceiling

**Files:**
- Modify: `footfall/spend.py`, `footfall/orchestrator/run.py`, `footfall/orchestrator/server.py`
- Test: `tests/test_spend.py`, `tests/test_orchestrator_run.py` (or where `execute` is tested)

**Interfaces:**
- Consumes: `Run.started_by`, `Person.day_ceiling_usd`, `PERSON_DAY_CEILING_USD`.
- Produces: `RunSpend(..., person: DaySpend | None = None)`, whose `reached()` and `reason` cover the person's ceiling; `def spent_by(person_id: int, since: datetime) -> Decimal` (synchronous), the sum of `Charge.usd` for runs that person started, at or after `since`.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_person_stops_at_their_own_daily_ceiling`: a run started by person 7, whose ceiling is $2, with $1.50 already charged today to another of their runs: the run's testers stop once $0.50 more is spent, and the reason names "this person's daily ceiling of $2.00".
  - `test_a_person_without_a_ceiling_of_their_own_has_25_dollars`.
  - `test_a_run_from_the_command_line_has_no_person_ceiling`: `started_by` null, $30 charged that day to null runs, the run goes ahead.
  - `test_a_full_run_fails_at_once_when_its_person_has_reached_their_ceiling`, as it does for the day's ceiling.
  - `test_spent_by_counts_only_that_persons_runs_since_the_time_given`, with charges either side of midnight UTC and of the first of the month.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** The orchestrator keeps one `DaySpend` per person, made at their first run of the day from `spent_by(person, start of the UTC day)`, and sets its ceiling from the person's row or $25 as each of their runs starts.
- [ ] **Step 4: Run them and see them pass.**
- [ ] **Step 5: Commit** "Stop a person's runs at their own daily ceiling".

### Task 4: The Anthropic key on the orchestrator's volume

**Files:**
- Create: `footfall/anthropic_key.py`
- Modify: `footfall/tester/model.py`, `footfall/orchestrator/run.py`, `footfall/orchestrator/server.py`
- Test: `tests/test_anthropic_key.py` (new), and the tests of `make_client` and the #40 refusal

**Interfaces:**
- Produces:
  - `KEY_FILE: Final = "anthropic-key"`.
  - `class KeyRefused(Exception)` with the message "An Anthropic key is 20 to 256 letters, digits, hyphens, and underscores."
  - `def save(keys: Path, text: str) -> str`: strips surrounding white space, checks the shape, writes the file with `write_key`, and returns the last four characters.
  - `def read(keys: Path, environ: Mapping[str, str]) -> tuple[str, Source] | None`: the file's key with `"settings"`, else `ANTHROPIC_API_KEY` with `"environment"`, else `None`. A file that cannot be used logs an ERROR naming the file and why, never what it holds, and counts as none.
  - `make_client(api_key: str)` passes it to `anthropic.AsyncAnthropic(api_key=...)`.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_key_pasted_with_white_space_around_it_is_kept_without_it`: `save(keys, "  sk-ant-abc...wxyz\n")` writes the key without the white space, mode 0600, and returns `"wxyz"`.
  - `test_a_key_of_the_wrong_shape_is_refused_and_not_written`, for 19 characters, 257, a space inside, and a non-ASCII letter.
  - `test_the_file_wins_over_the_environment`, and `test_the_environment_serves_when_there_is_no_file` (the development stack).
  - `test_a_full_run_is_refused_without_a_key` keeps passing with neither; `test_a_run_uses_the_key_from_the_file`: the client is made with the file's key, read as the run starts, so a key replaced between two runs reaches the second.
  - `test_an_unusable_key_file_is_no_key_and_its_text_is_never_logged`.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** `has_key` becomes `read(...) is not None`. The run reads the key once as it starts and makes its testers' client and the merge's client with it.
- [ ] **Step 4: Run them and see them pass.**
- [ ] **Step 5: Commit** "Keep the Anthropic key in a file on the orchestrator's volume".

### Task 5: Five socket operations for admins

**Files:**
- Modify: `footfall/orchestrator/server.py`, `footfall/orchestrator/client.py`, `footfall/web/orchestrator.py`, `tests/web_fakes.py`
- Test: `tests/test_orchestrator_protocol.py`, `tests/test_orchestrator_client.py` (or where the client is tested)

**Interfaces:**
- Consumes: Tasks 1, 3, and 4.
- Produces, each a web operation taking `by` (a positive whole number):

| Operation | Fields | Answer |
|---|---|---|
| `settings` | `by` | `{"values": {name: {"value": str, "set": str, "source": Source}}, "key": {"last4": str, "source": Source} or null, "people": [{"id", "login", "ceiling_usd", "ceiling_set", "today_usd", "month_usd"}], "personas": [ids], "organisation": bool}` |
| `change_settings` | `by`, `values` (an object of `NAMES` to strings, each at most 2,000 characters) | `{"changed": [names]}` |
| `set_key` | `by`, `key` (a string of at most 300 characters) | `{"last4": str}` |
| `set_person_ceiling` | `by`, `person`, `usd` (a string, blank to clear) | `{}` |
| `audit_log` | `by`, `before` (a positive whole number or null) | `{"entries": [{"id", "at", "action", "login", "detail"}], "more": bool}`, 50 entries newest first, those with an id below `before` when it is given; `at` is ISO 8601 in UTC |

  `value` is the effective value as text and `set` the text held in Settings, empty when not set there. Amounts are text with two decimals. `people` lists every allowed person, by login. The client gains a typed method for each, returning frozen dataclasses (`SettingsView`, `PersonSpend`, `AuditEntry`, `AuditPage`). The web's `Orchestrator` protocol and `FakeOrchestrator` gain the same methods.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_person_who_is_not_an_admin_is_refused_every_operation`: for each of the five, `by` naming an allowed person who is not an admin, a refused one, and someone unknown gives `{"ok": false, "error": "Only an admin can do that."}` and changes nothing.
  - `test_an_admin_reads_where_each_value_comes_from` and `test_each_persons_spend_today_and_this_month`.
  - `test_change_settings_refuses_an_unknown_name_and_a_refused_value_with_its_message`.
  - `test_set_key_records_only_the_last_four_characters`: the audit entry is `key_changed` with detail `ends in wxyz`.
  - `test_the_key_appears_in_no_log_reply_or_audit_entry`: after `set_key` and a `settings` call, with logging at DEBUG, the key is in no log record, no reply, and no audit row.
  - `test_the_audit_log_pages_back_fifty_at_a_time`, with 120 entries.
  - `test_set_person_ceiling_records_the_change`: detail `ceiling for octocat: $25.00 to $10.00`.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** One helper checks `by` against `Person` (allowed and admin) in the same transaction as the work. `SettingsRefused` and `KeyRefused` come back as refusals with their messages.
- [ ] **Step 4: Run them and see them pass.** `WEB_OPERATIONS` now has sixteen.
- [ ] **Step 5: Commit** "Answer admins' requests for Settings and the audit log".

### Task 6: The Settings page

**Files:**
- Create: `footfall/web/admin.py`, `footfall/web/templates/footfall/settings.html`, `footfall/web/templates/footfall/admins_only.html`
- Modify: `footfall/web/urls.py`, `footfall/web/templates/footfall/home.html`, `footfall/web/static/footfall.css` if needed
- Test: `tests/test_web_admin.py`

**Interfaces:**
- Consumes: Task 5's methods through `web_orchestrator.connect()`, and `signin.current_person`.
- Produces: `def admin_or_refusal(request: HttpRequest) -> PersonAccess | HttpResponse` (no person: a redirect to `/signin`; not an admin: 403 with `admins_only.html`, "Only an admin can see this page."). Routes `GET`/`POST /settings`, `POST /settings/key`, and `POST /settings/people/<int:person>`.

The page, top to bottom, with this copy:

- "Settings" (heading). After a save, "Saved." in a `role="status"` paragraph. A refusal re-renders the page with status 400 and the orchestrator's message in a `role="alert"` paragraph, keeping what was typed.
- **Anthropic key.** "Ends in wxyz." or "None yet. Footfall refuses full runs until you add one." A `type="password"` input with `autocomplete="off"`, and the button "Replace the key" (or "Add the key").
- **Runs.** "Default model", "Personas in a run", "Personas running at once", "Runs waiting in the queue", "Actions for each persona", and "Default personas" as one checkbox per persona (none ticked means every persona).
- **Spending.** "Cost ceiling for a run, in dollars" and "Daily ceiling for this instance, in dollars".
- **Access and records.** "Team that may sign in" (only on an organisation's instance, with "Leave it empty to let every member sign in."), and "Days runs are kept".
- Each input holds the value set here, empty when there is none, with the effective value as its placeholder. Under it: "Set here.", "From FOOTFALL_X.", or "The default." One "Save" button sends every value. A blank field clears it.
- **People.** A table: "Person", "Spent today", "Spent this month", "Daily ceiling". Each row's ceiling is a small form of its own with a "Save" button; blank means the default of $25.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_person_who_is_not_an_admin_gets_403_from_every_settings_address` (GET and each POST), and `test_someone_signed_out_is_sent_to_sign_in`.
  - `test_the_page_shows_each_value_and_where_it_comes_from`, `test_the_page_shows_only_the_keys_last_four_characters`, `test_a_personal_instance_has_no_team_field`.
  - `test_saving_sends_every_value_and_redirects_with_saved`, `test_a_refused_change_shows_the_message_with_status_400`.
  - `test_replacing_the_key_sends_it_and_never_renders_it`: the response after `POST /settings/key` contains neither the key nor any part of it but the last four.
  - `test_each_form_needs_the_csrf_token` with `enforce_csrf_checks=True`.
  - `test_the_home_page_links_an_admin_to_settings_and_the_audit_log` and shows neither link to anyone else.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement** with hand-written forms, as `setup.py` does. Every response is `no-store`. No script and no inline style.
- [ ] **Step 4: Run them and see them pass,** with `tests/test_web.py`.
- [ ] **Step 5: Commit** "Add the Settings page for admins".

### Task 7: The audit log's page

**Files:**
- Modify: `footfall/web/admin.py`, `footfall/web/urls.py`
- Create: `footfall/web/templates/footfall/audit.html`
- Test: `tests/test_web_admin.py`

**Interfaces:**
- Consumes: `audit_log`, `admin_or_refusal`.
- Produces: `GET /audit`, with `?before=<id>` for older entries.

The page is "Audit log", a table with the columns "When (UTC)" (as `2026-12-08 14:03`), "Who", "What", and "Detail", newest first, 50 rows, and an "Older entries" link when `more` is true. "What" reads, by action: "Setup code used", "Wrong setup code", "App created", "App installed", "App uninstalled", "Signed in", "Sign-in refused", "Access lost", "Role changed", "Setting changed", "Anthropic key replaced". An empty log reads "Nothing yet.".

- [ ] **Step 1: Write the failing tests.** `test_the_audit_log_is_for_admins_only`, `test_the_audit_log_shows_entries_newest_first_with_readable_actions`, `test_older_entries_follow_the_before_link`, `test_a_bad_before_value_gets_400` (`?before=0`, `?before=x`).
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them and see them pass.**
- [ ] **Step 5: Commit** "Add the audit log's page for admins".

### Task 8: The documents

**Files:** `docs/architecture.md`, `docs/security.md`, `CHANGELOG.md`, and `docs/design.md` only where it now disagrees with the code.

- [ ] **Step 1:** `docs/architecture.md`: the "Settings" section opens with the page and who may use it, then says how a value resolves (Settings, then its `FOOTFALL_` setting, then its default), read as each run starts. The table of `FOOTFALL_` settings stays as the fallbacks, gains a column saying which values Settings can change, and drops the sentence saying the commands read the run's cost ceiling. The spend section gains each person's daily ceiling. The socket section lists the five operations. The audit log's paragraph gains its page and the two new actions.
- [ ] **Step 2:** `docs/security.md`: the key's file, its mode, its last four characters, and that only admins reach Settings and the audit log, checked by both processes.
- [ ] **Step 3:** `CHANGELOG.md` under `[Unreleased]`: one line each for the Settings page, the key on the orchestrator's volume, each person's daily ceiling, the audit log's page, and the command line leaving unnamed values to the instance.
- [ ] **Step 4:** Run the voice checker on each changed Markdown file (`--register docs`, `--register release` for the changelog) and `uv run pytest tests/test_doc_links.py -q`.
- [ ] **Step 5: Commit** "Document Settings and the audit log's page".

## After the tasks

1. The controller announces the full run to the other sessions, then runs `uv run pytest --cov -q` and `uv run pre-commit run --all-files`.
2. Push the branch and open the pull request in my voice, written with the writing-voice skill. Turn on Auto-fix. Merge with a merge commit once every required check passes and the state is clean.
3. Try it on the droplet once CI passes: sign in as the admin, add the key, change a limit, and read both entries in the audit log.
