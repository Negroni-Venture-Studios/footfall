# Costly runs implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A full run estimated above the allowance of the token that started it waits as `awaiting_approval` until the person who started it approves it on its page, and Settings holds the default allowance and its cap.

**Architecture:** A new module, `footfall/orchestrator/approval.py`, holds the estimate, the day a run may wait, and the reasons and refusals. The orchestrator makes a run over its allowance in the new state and hands it to the queue, which holds it aside, counts it towards the queue's limit, and decides every race between approving, dropping, stopping, and lapsing it. Two new operations, `approve` and `drop`, serve the run's page and the tools. The hourly sweep cancels a run nobody approved within a day, and so does any read of the run after that time. The web process shows the notice and the two buttons, tells agents where to approve a run, and builds the question for callers that may answer it, which pull request 8 brings.

**Tech stack:** Python 3.12, Django 6.0, `asgiref`, `stdmcp`, pytest.

**Spec:** [docs/specs/2026-12-10-phase-4-agents-design.md](../specs/2026-12-10-phase-4-agents-design.md), the sections "Costly runs", "Tasks", and "Pages", and pull request 7 under "The pull requests". [docs/design.md](../design.md) under "What agents see" and "Limits and spend". The approved mockups [run-awaiting.html](../design/mockups/run-awaiting.html), [runs.html](../design/mockups/runs.html), [settings.html](../design/mockups/settings.html), and [tokens.html](../design/mockups/tokens.html) fix the look and the copy.

## Global constraints

- A full run's estimate is the sum of its personas' cost ceilings, and each persona's is $1. Quick runs use no model and never wait.
- A run waits when its estimate is above the allowance of the token that started it. The new state is `awaiting_approval`. The orchestrator makes the run in that state and answers at once.
- Only the person who started the run approves it. A run started with an agent token is approved only on its page. Only an OAuth client can approve through the client, and OAuth comes in pull request 8.
- A run nobody approves within a day is cancelled with the reason that nobody approved it. A declined run is cancelled with the reason that it was declined.
- Runs awaiting approval count towards the queue's limit. The daily ceilings for each person and for the instance still apply when a run is approved. Every answer, and who gave it, goes in the audit log.
- The default allowance is $5. The allowance's cap is the instance's ceiling for a run until an admin sets one. A token's allowance never goes above the cap.
- A task for a run awaiting approval is `working` with the page's address for an agent token, and `input_required` with the question for a caller that may approve.
- The pages match the mockups. Approve and Drop are POST forms with Django's CSRF token. The Allowed clients field in settings.html is pull request 8's and stays out.
- No new dependency. Only the runner talks to Docker. No secret enters a container. Never log a token, its digest, or a sealed state.
- Run everything with `uv run`. Run the focused tests locally. CI runs the full suite.
- Interface text, documentation, the changelog, and commit messages are in British English, in sentence case, and free of em and en dashes. They are written with the writing-voice skill and checked with its `voice_audit.py`. On the laptop that is `V="/Users/aa/Library/Application Support/Claude/local-agent-mode-sessions/d0dfd490-3dba-4c54-b00a-b01802103e40/dafeee61-cf56-45c5-996b-e343dd24d30c/rpm/plugin_01VDnNEwZhrcKWYBYxNdJqzh/skills/writing-voice/scripts/voice_audit.py"`.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.
- Test values never coincide with a default: allowances such as $3.25, $4.00, and $9.00, a cap of $7.50, and a run ceiling of $9.40, never $5, $12, or $50.

## Decisions the spec leaves open

These are rulings made while planning. Each says what it costs if it is wrong.

1. **The estimate is a constant, not a setting.** `approval.PERSONA_ESTIMATE_USD = Decimal("1.00")`. `estimate("full", 7)` is $7.00 and any quick run is $0. A run waits only when its estimate is strictly above the allowance, so 4 personas under a $4.00 allowance start at once. The estimate is worked out from the run's personas when it is needed and never stored. Wrong, the constant changes in one place.
2. **The web process sends the allowance, and the orchestrator holds it to the cap.** `start_from_github` gains `allowance`, as the spec's table of tools says: null, or dollars as text from 0 to 1000 with at most two decimal places. The orchestrator judges a run against the lower of the allowance and the effective cap. A start that names a token and sends no allowance is judged against $0, so a fault in the web process makes runs wait rather than spend. A start with neither, from the Runs page or the command line, never waits. Each run a token starts keeps the allowance it was judged against in `Run.allowance_usd`, so its page can still say it after the token is revoked or the cap changes. Wrong, a run's page shows an allowance the token no longer has.
3. **The queue holds runs awaiting approval aside and decides the races.** `Queue.await_approval` holds a run with its slots. It never starts it, but counts it with the waiting runs towards `queued_runs`. Approving, dropping, stopping, and the lapse each take the run with one synchronous call, `take_awaiting` or `cancel`, before they change its row. Of several at once exactly one takes it. The others find it no longer waiting. Wrong, two answers to one run could both be recorded.
4. **An approved run joins the back of the queue.** The approval puts it behind every run already waiting, without checking the queue's limit again, because it was already counted. Wrong, a run approved after an hour waits behind runs made in that hour.
5. **A reached ceiling fails the run at its approval.** When the person's or the instance's daily ceiling is reached, the approval is still recorded and the run fails at once with that ceiling's `reason_before_start`, the reason `execute` would give it as it started. Leaving it awaiting would make a client that may approve ask again on every poll. Wrong, the person has to start the run again tomorrow.
6. **Only the person who started a run approves or drops it.** An admin who did not start it sees the panel without the buttons, and still sees **Stop the run**. The person who started it sees Approve and Drop and no Stop, as the mockup shows. `stop` still takes their stop, so an agent's `cancel_run` ends the run as stopped. Anyone else who can see the run sees the panel without the buttons and without the spend. This answers the spec's open question on what others see. Wrong, an admin cannot clear a colleague's run except by stopping it.
7. **A run lapses a day after it was made.** `approval.lapses_at(created_at)` is `created_at + timedelta(days=1)`. `Orchestrator.lapse(now)` cancels every run past that time with `UNAPPROVED`. The hourly sweep calls it, and so do `runs_for`, `run_page`, `approve`, and `drop` before they read the run. A page never offers to approve a run that is past its time. Each lapse writes a `run_lapsed` entry ("Run lapsed") with no person against it, so the audit log shows a run that ran out of time. Its detail is `_run_detail`.
8. **An answer's audit entry says where it was given.** The actions are `run_approved` ("Run approved") and `run_declined` ("Run declined"). Their detail is `_run_detail` with `", on its page"` or `", through <name>"` at the end. The start of a run that waits ends its `run_started` detail with `", awaiting approval"`. Drop and a client's no both decline, with the reason `DECLINED`. A stop of a run awaiting approval is a stop: cancelled with `CANCELLED` and recorded as `run_stopped`. Wrong, a reader of the log tells a drop from a stop only by its action.
9. **Settings gains two values and no `FOOTFALL_` setting.** `default_allowance_usd` is $5.00 by default. `allowance_cap_usd` defaults to the effective ceiling for a run, wherever that comes from, and its source is then the default. Both take dollars from 0 to 1000 with at most two decimal places. No rule ties them: a new token's default is the lower of the two. The section is the mockup's Agents section, with its copy as approved, including "a token's or a client's allowance". Phase 4 cuts no release, and pull request 8 makes the clause true. Wrong, Settings mentions clients for the days before pull request 8.
10. **A lowered cap holds existing tokens down without rewriting them.** A token keeps the allowance it was given. Runs are judged against the lower of it and the cap, and the Tokens page lists the lower. Raising the cap again restores it. Wrong, a person sees an allowance that differs from the one they typed.
11. **The question is built and tested now, and only callers that may approve reach it.** `Caller` gains `may_approve: bool = False`. `Caller.holding` leaves it false, so no agent token is ever asked. Pull request 8 sets it for OAuth clients. `start_run` becomes a tool that asks, and the App seals its state with `salted_hmac("footfall.web.endpoint.seal_key", "requestState", algorithm="sha256").digest()`, which every web worker derives alike from `SECRET_KEY`. The question is one boolean, keyed `approve`, titled "Start the run". Yes approves. No, or a declined form, drops. A form the person dismissed leaves the run awaiting and answers with its page. A task whose question was dismissed goes back to `working` with the page's address, remembered in the web process's memory. Wrong, after a restart of the web process the task asks once more.
12. **`start_run` answers with the run's state.** A queued run answers `{"run_id", "state": "queued", "place", "page"}`. A run awaiting approval answers `{"run_id", "state": "awaiting_approval", "page", "estimate_usd", "allowance_usd", "approve_by", "message"}`. A run awaiting approval has no `place`, because 0 would mislead, and a retried start of a run that has since ended answers its real state and its `reason`. The queued answer adds `state` to what pull request 6 answers and removes nothing. Wrong, an agent that read only `place` sees a missing key for a run that waits.
13. **A cancelled run gives its reason unless someone stopped it.** A run cancelled with a reason other than `CANCELLED` shows "Stopped: " and its reason, with a full stop, in a plain lede where a failed run shows its reason. The mockups have no such page, and this is a small addition to an approved one. Wrong, a declined run's page looks like any stopped run's.
14. **A second click on Approve or Drop comes back to the run.** `NOT_AWAITING` from either button redirects to the run's page, which then shows what happened. `NOT_YOURS_TO_APPROVE` shows the page with the refusal and status 403, as a refused stop does. Wrong, a person who approved twice sees no message.

## Review focus

The five inputs most likely to bite someone that no other test covers. Each has its test in the task that owns the code.

1. Approve and Drop clicked at the same moment, or an approval as the lapse runs. One answer wins and one audit entry is written. The other sees the run no longer waiting (Task 3).
2. The orchestrator restarts with runs awaiting approval. They are held again in the order they were made, still count towards the queue's limit, still never start, and still lapse a day after they were made (Task 2 and Task 3).
3. A token made with a $9.00 allowance before an admin lowers the cap to $4.00. Its runs are judged against $4.00 and the Tokens page lists $4.00 (Task 1 and Task 2).
4. An approval after the person's daily ceiling, or the instance's, has been reached. The run fails with that ceiling's reason and never enters the queue (Task 3).
5. A run whose estimate equals its allowance exactly, 4 personas under $4.00, starts at once, while 5 personas wait. A quick run under an allowance of $0 never waits (Task 2).

---

### Task 1: The default allowance and its cap in Settings

**Files:**
- Modify: `footfall/runs/models.py` (`InstanceSettings`), a new migration `footfall/runs/migrations/0011_allowance_settings.py`
- Modify: `footfall/spend.py`, `footfall/orchestrator/instance_settings.py`, `footfall/agent_tokens.py`, `footfall/orchestrator/server.py` (`_tokens`, `_make_token`)
- Modify: `footfall/web/admin.py`, `footfall/web/templates/footfall/settings.html`, `footfall/web/templates/footfall/settings_field.html`
- Test: `tests/test_spend.py`, `tests/test_instance_settings.py`, `tests/test_agent_tokens.py`, `tests/test_orchestrator_protocol.py`, `tests/test_web_admin.py`

**Interfaces:**
- Produces: `spend.allowance_of(text: str, most: Decimal) -> Decimal | None`, the amount in `text` to the cent when it is dollars from 0 to `most` with at most two decimal places, else None.
- Produces: `instance_settings.DEFAULT_ALLOWANCE_USD = Decimal("5.00")`. `NAMES` gains `"default_allowance_usd"` and `"allowance_cap_usd"` after `"day_ceiling_usd"`. `Effective` gains `default_allowance_usd: Decimal` and `allowance_cap_usd: Decimal`.
- Produces: `agent_tokens.make(..., cap: Decimal, default: Decimal, now)` and `agent_tokens.listing(person, now, cap: Decimal)`. `agent_tokens.DEFAULT_ALLOWANCE` goes; nothing else imports it.

- [ ] **Step 1: Write the failing tests**

In `tests/test_spend.py`:
- `test_allowance_of_reads_dollars_from_0_to_the_most`: with `most=Decimal("7.50")`, `"0"` is `Decimal("0.00")`, `"3.25"` is `Decimal("3.25")`, `"7.5"` is `Decimal("7.50")`. `"7.51"`, `"-1"`, `"1.234"`, `"1e3"`, `"abc"`, and `""` are None.

In `tests/test_instance_settings.py`:
- `test_the_allowances_resolve_from_settings_then_their_defaults`: with no row and a base run ceiling of `Decimal("9.40")`, `default_allowance_usd` is `Decimal("5.00")` and `allowance_cap_usd` is `Decimal("9.40")`, both with source `"default"`. A row with `default_allowance_usd=Decimal("3.25")` and `allowance_cap_usd=Decimal("7.50")` gives those, with source `"settings"`.
- `test_the_cap_follows_a_run_ceiling_set_in_settings`: a row with `run_ceiling_usd=Decimal("8.60")` and no cap gives a cap of `Decimal("8.60")` with source `"default"`.
- `test_an_allowance_setting_is_dollars_from_0_to_1000`, parametrised over both names: `"0"`, `"0.5"`, and `"1000"` parse. `"-1"`, `"1.234"`, `"1000.01"`, and `"1e3"` are refused with `"Default allowance must be dollars from 0 to 1000, with at most two decimal places, not '1.234'."` and the same for `"Highest allowance"`.
- `test_every_name_with_a_footfall_setting_is_listed` stays as it is: neither name has one.
- `test_a_changed_allowance_is_recorded_in_the_audit_log`: setting the default to `"3.25"` writes one `setting_changed` entry whose detail begins `"Default allowance: "` and holds `"$3.25"`.

In `tests/test_agent_tokens.py`:
- `test_a_blank_allowance_takes_the_default_it_is_given`: `make(..., allowance="", cap=Decimal("7.50"), default=Decimal("3.25"))` keeps `Decimal("3.25")`. With `cap=Decimal("2.10")` it keeps `Decimal("2.10")`.
- `test_the_listing_cuts_an_allowance_to_the_cap`: a token made at `"9.00"` is listed at `"9.00"` with `cap=Decimal("9.40")` and at `"4.00"` with `cap=Decimal("4.00")`. The stored value stays `Decimal("9.00")` (Review focus 3).

In `tests/test_orchestrator_protocol.py`:
- `test_tokens_offers_the_default_and_the_cap_from_settings`: with Settings' cap at 7.50 and default at 3.25, `tokens` answers `allowance_most == "7.50"` and `allowance_default == "3.25"`. With the cap at 2.10, `allowance_default == "2.10"`.
- `test_make_token_refuses_an_allowance_above_the_cap_from_settings`: with the cap at 7.50, `"7.51"` is refused with `"The allowance must be dollars from 0 to 7.50, with at most two decimal places, not '7.51'."` and `"7.50"` is kept.
- `test_settings_lists_the_two_allowances`: `settings` answers both names with their value, `set`, and source.

In `tests/test_web_admin.py`:
- `test_settings_has_the_agents_section`: the page holds `<h2 id="agents-h">Agents</h2>` between the Spending and People sections, the lede `Limits for the runs that coding agents start.`, the labels `Default allowance, in dollars` and `Highest allowance, in dollars`, and a hidden `section` of `agents`. With both from their defaults, a default of `"5.00"` and a cap of `"9.40"`, the placeholders are `5.00` and `9.40`, and the sources read `Runs estimated above a token's or a client's allowance wait for approval. The default.` and `The default is the ceiling for a run.` There is no `allowed_clients` field.
- `test_an_allowance_set_here_says_so`: both set give `Runs estimated above a token's or a client's allowance wait for approval. Set here.` and `Set here.`
- `test_saving_the_agents_section_sends_only_its_values`: a POST with `section=agents`, the two values `"3.25"` and `"7.50"`, and a stray `run_ceiling_usd` sends `change_settings` exactly `{"default_allowance_usd": "3.25", "allowance_cap_usd": "7.50"}` and returns to `#agents` with Saved.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_spend.py tests/test_instance_settings.py tests/test_agent_tokens.py tests/test_orchestrator_protocol.py tests/test_web_admin.py -q -k "allowance or agents or tokens_offers or settings_lists"`
Expected: the new tests fail on the missing names, fields, and section.

- [ ] **Step 3: Add the columns and the values**

`default_allowance_usd` and `allowance_cap_usd` on `InstanceSettings`, each `DecimalField(max_digits=10, decimal_places=2, null=True)`. Make the migration with `uv run python -m django makemigrations runs --name allowance_settings` under the test settings the suite uses. In `instance_settings.py`, `LABELS` gains `"Default allowance"` and `"Highest allowance"`, `_AMOUNTS` gains both names, and `parse` reads both with `spend.allowance_of(text, Decimal(MOST_DOLLARS))`, refusing as Step 1 words it. `resolve` gives the cap's default from the run ceiling it has already resolved. `agent_tokens._allowance` uses `spend.allowance_of` with the cap and takes the default it is given.

- [ ] **Step 4: Use them for tokens**

`_tokens` and `_make_token` read `allowance_cap_usd` and `min(default_allowance_usd, cap)` from `load(base)` in place of the run ceiling and `DEFAULT_ALLOWANCE`. `listing` shows `min(token.allowance_usd, cap)` for a token that starts runs.

- [ ] **Step 5: Add the Agents section**

`admin.py` gains `_AGENTS = (("default_allowance_usd", "decimal"), ("allowance_cap_usd", "decimal"))`, adds both to `_DOLLARS`, and adds `"agents"` to `_SECTIONS`. `_Field` gains `lead: str = ""`, which is `"Runs estimated above a token's or a client's allowance wait for approval."` for the default allowance. `_source` says `"The default is the ceiling for a run."` for the cap at its default. `settings_field.html` renders `{% if field.lead %}{{ field.lead }} {% endif %}` before the source. `settings.html` gains the section from settings.html's mockup, without the Allowed clients field, between Spending and People.

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_spend.py tests/test_instance_settings.py tests/test_agent_tokens.py tests/test_orchestrator_protocol.py tests/test_web_admin.py tests/test_web_tokens.py tests/test_audit.py -q`
Expected: pass.

- [ ] **Step 7: Check the page in the browser**

Draw Settings from the test client in the light and dark themes at 1440 and 390 pixels. Compare the Agents section with settings.html.

- [ ] **Step 8: Commit**

`git commit -m "Add the default allowance and its cap to Settings"`

### Task 2: A run over its allowance waits

**Files:**
- Create: `footfall/orchestrator/approval.py`, `tests/test_approval.py`
- Modify: `footfall/runs/models.py` (`Run.State`, `Run.state`, `Run.allowance_usd`, `AuditEvent.Action`), a new migration `footfall/runs/migrations/0012_run_awaiting_approval.py`
- Modify: `footfall/orchestrator/queue.py`, `footfall/orchestrator/server.py` (`_OPS["start_from_github"]`, `start_from_github`, `_held`, `_make`, `_run_detail`), `footfall/orchestrator/client.py`, `footfall/web/orchestrator.py`, `tests/web_fakes.py`
- Test: `tests/test_approval.py`, `tests/test_queue.py`, `tests/test_orchestrator_protocol.py`, `tests/test_orchestrator_client_parsing.py`

**Interfaces:**
- Consumes: `Effective.allowance_cap_usd` and `spend.allowance_of` from Task 1.
- Produces, in `approval.py`: `PERSONA_ESTIMATE_USD`, `WAITS = timedelta(days=1)`, `DECLINED = "the run was declined"`, `UNAPPROVED = "nobody approved the run within a day"`, `NOT_YOURS_TO_APPROVE = "Only the person who started this run can approve or drop it."`, `NOT_AWAITING = "This run is no longer waiting for approval."`, `estimate(mode: str, personas: int) -> Decimal`, `waits(mode: str, personas: int, allowance: Decimal | None) -> bool`, and `lapses_at(created_at: datetime) -> datetime`.
- Produces: `Run.State.AWAITING_APPROVAL = "awaiting_approval"`, not in `Run.OVER`. `Run.allowance_usd: Decimal | None`. `AuditEvent.Action.RUN_APPROVED = "run_approved"`, `RUN_DECLINED = "run_declined"`, and `RUN_LAPSED = "run_lapsed"`.
- Produces, on `Queue`: `await_approval(run_id: str, slots: int) -> None`, with `submit`'s checks and refusals; `take_awaiting(run_id: str) -> int | None`, the run's slots once and None after; `requeue(run_id: str, slots: int) -> int`, its place at the back, with no check of the limit. `cancel` also takes a run awaiting approval. `place` is None for one.
- Produces, on the client: `Awaiting(estimate_usd: str, allowance_usd: str, lapses_at: str)`. `Started` gains `state: str = "queued"` and `awaiting: Awaiting | None = None`. `start_from_github(..., allowance: str | None = None)`.
- `_run_detail(source, run_id, token="", how="")` puts `how` after the token's name and keeps the whole tail when it cuts the source.

- [ ] **Step 1: Write the failing tests**

In `tests/test_approval.py`:
- `test_the_estimate_is_a_dollar_for_each_persona_of_a_full_run`: `estimate("full", 7) == Decimal("7.00")` and `estimate("quick", 12) == Decimal("0")`.
- `test_a_run_waits_only_above_its_allowance`: `waits("full", 4, Decimal("4.00"))` is false, `waits("full", 5, Decimal("4.00"))` is true, `waits("full", 9, None)` is false, and `waits("quick", 12, Decimal("0"))` is false (Review focus 5).
- `test_a_run_lapses_a_day_after_it_was_made`.

In `tests/test_queue.py`:
- `test_a_run_awaiting_approval_never_starts`: with every slot free, `serve` starts the waiting run after it and never the one held.
- `test_a_run_awaiting_approval_counts_towards_the_limit`: with `queued_runs=2`, one waiting run and one held make a third `submit` and a third `await_approval` raise `QueueFull("the queue already holds 2 runs")`.
- `test_take_awaiting_gives_the_slots_once`: 3, then None.
- `test_requeue_puts_the_run_at_the_back_past_the_limit`: with `queued_runs=2` and two waiting, a taken run requeues at place 3.
- `test_cancel_takes_a_run_awaiting_approval`, and `test_a_run_awaiting_approval_has_no_place`.
- `test_recover_holds_runs_awaiting_approval_again_in_the_order_they_were_made`: rows queued, awaiting, queued, made in that order, are submitted, held, and submitted. A third row with `queued_runs=2` fails with the refusal as its reason (Review focus 2).

In `tests/test_orchestrator_protocol.py`, with a token `ci-checks`:
- `test_a_start_over_its_allowance_waits_for_approval`: 5 personas with `allowance="4.00"` answer `state == "awaiting_approval"`, `place == 0`, `estimate_usd == "5.00"`, `allowance_usd == "4.00"`, and `lapses_at` a day after the clock's `NOW`. The row's state is `awaiting_approval`, its `allowance_usd` is `Decimal("4.00")`, and the queue gives it no place. The `run_started` entry's detail ends `", with the token ci-checks, awaiting approval"`.
- `test_a_start_at_its_allowance_is_queued`: 4 personas with `"4.00"` answer `state == "queued"` (Review focus 5).
- `test_a_quick_start_never_waits`: `mode="quick"` with `allowance="0"` is queued.
- `test_a_start_with_no_token_never_waits`: 12 personas, no token, no allowance, are queued.
- `test_a_token_start_with_no_allowance_is_judged_against_nothing`: one persona with `token="ci-checks"` and `allowance=None` waits with `allowance_usd == "0.00"`.
- `test_an_allowance_above_the_cap_is_judged_at_the_cap`: with Settings' cap at 4.00, 5 personas with `allowance="9.00"` wait with `allowance_usd == "4.00"` (Review focus 3).
- `test_a_start_refuses_an_allowance_that_is_not_dollars`: `"-1"`, `"1.234"`, and `"1000.01"` are refused with the field's rule.
- `test_a_held_request_key_answers_a_run_awaiting_approval_as_its_start_did`.
- `test_a_start_that_would_wait_is_refused_when_the_queue_is_full`: with `queued_runs=1` and one run held, the next start over its allowance is refused, and its row is gone.
- `test_the_audit_actions_include_approval_decline_and_lapse`: `"run_approved"`, `"run_declined"`, and `"run_lapsed"` are in `AuditEvent.Action.values`.

In `tests/test_orchestrator_client_parsing.py`: an answer with `"state": "awaiting_approval"` and the three fields parses to `Started(..., state="awaiting_approval", awaiting=Awaiting("5.00", "4.00", ...))`; one without them parses as before.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_approval.py tests/test_queue.py tests/test_orchestrator_protocol.py tests/test_orchestrator_client_parsing.py -q -k "approval or awaiting or allowance or wait or requeue or recover or audit_actions"`
Expected: the new tests fail on the missing module, state, methods, and field.

- [ ] **Step 3: Add the state, the column, and the actions**

`Run.state` widens to `max_length=24`. `Run.allowance_usd = DecimalField(max_digits=10, decimal_places=2, null=True)`. Make the migration with `uv run python -m django makemigrations runs --name run_awaiting_approval`. The `AuditEvent` change is choices only, as 0009's was. `tests/test_audit.py` proves that the append-only triggers survive.

- [ ] **Step 4: Hold runs aside in the queue**

`Queue` keeps `_awaiting: dict[str, int]` beside `_waiting` and counts both against `queued_runs`. `_queued()` in `queue.py` returns the queued and awaiting rows in the order they were made, each with whether it awaits. `recover` holds or submits each in that order. `fail_queued` fails a row in either state.

- [ ] **Step 5: Make a run wait at its start**

`_OPS["start_from_github"]` gains `allowance`, checked by `spend.allowance_of(text, Decimal(MOST_DOLLARS))` with the rule `"must be dollars from 0 to 1000 with at most two decimal places, or null"`. After `_check`, the start works out `limit = min(allowance, found.allowance_cap_usd)` for a start with a token, $0 when the token came with no allowance, and None for one without a token. When `approval.waits(mode, len(personas), limit)`, `_make` makes the row in `awaiting_approval` and the queue holds it with `await_approval`. Every start with a token stores `limit` in `allowance_usd`. One helper, `_start_answer(run: Run, place: int) -> dict[str, Any]`, builds the answer for a new start and for `_held`: `run_id`, `state`, and `place`, with `estimate_usd`, `allowance_usd`, and `lapses_at` for a run that waits.

- [ ] **Step 6: Carry the answer to the web process**

The client parses `Started` as Step 1 says and sends `allowance`. The `Protocol` in `footfall/web/orchestrator.py` and the fake's `start_from_github` take `allowance` and record it.

- [ ] **Step 7: Run the tests**

Run: `uv run pytest tests/test_approval.py tests/test_queue.py tests/test_orchestrator_protocol.py tests/test_orchestrator_client_parsing.py tests/test_audit.py tests/test_web_tools.py -q`
Expected: pass.

- [ ] **Step 8: Commit**

`git commit -m "Hold runs estimated above their allowance for approval"`

### Task 3: Approve, drop, and the lapse

**Files:**
- Modify: `footfall/orchestrator/server.py` (`_OPS`, `WEB_OPERATIONS`, `Orchestrator.answer`, new `approve`, `drop`, `lapse`, `_reached`, `_cancel_queued`, `runs_for`, `run_page`, `_run_page`, `_sweep_once`, `_sweep_hourly`, `_sweep_guarded`, `run_service`), `footfall/orchestrator/run_page.py` (`page_of`), `footfall/orchestrator/client.py`, `footfall/web/orchestrator.py`, `tests/web_fakes.py`
- Test: `tests/test_orchestrator_protocol.py`, `tests/test_run_page.py`, `tests/test_orchestrator_client_parsing.py`

**Interfaces:**
- Consumes: Task 2's `approval` module, `Queue.take_awaiting`, `Queue.requeue`, and `Awaiting`.
- Produces two operations on the socket, each with fields `by`, `run_id`, `within`, and `through` (null for the run's page, else the name of the client that answered, 1 to 64 characters). `approve` answers `{"run_id", "state", "place"}`, where the state is `queued` or `failed`. `drop` answers `{"run_id", "state": "cancelled"}`. Both are in `WEB_OPERATIONS`, which then holds 27.
- Produces, on the client: `approve(by: int, run_id: str, *, within: Sequence[str] | None, through: str | None = None) -> str` and `drop(...)` with the same arguments, each returning the run's state.
- Produces: `Orchestrator.lapse(now: datetime) -> int`, the runs it cancelled.
- Produces: `RunSummary` gains `awaiting: Awaiting | None = None`, `may_approve: bool = False`, and `spent_today_usd: str | None = None`. `may_approve` is true only for the person who started a run awaiting approval. `spent_today_usd` is that person's spend today, given only to them. `may_stop` is false for them while the run awaits.

- [ ] **Step 1: Write the failing tests**

In `tests/test_orchestrator_protocol.py`, with a run that waits from Task 2:
- `test_the_person_who_started_a_run_approves_it`: `approve` answers `state == "queued"` and a place. The row is queued and the queue has it at the back. One `run_approved` entry holds that person and login, and its detail ends `", with the token ci-checks, on its page"`.
- `test_dropping_a_run_cancels_it_as_declined`: the row is cancelled with `reason == DECLINED`. One `run_declined` entry. The queue no longer counts it.
- `test_an_answer_through_a_client_names_it`: `through="desk"` makes the detail end `", through desk"`.
- `test_only_the_person_who_started_a_run_may_answer_it`: an admin and a reader who can see the run are each refused with `NOT_YOURS_TO_APPROVE`. The run still awaits and nothing is recorded.
- `test_an_answer_outside_within_is_refused_as_unknown`: `within=["octo/other"]` gives `NO_SUCH_RUN`.
- `test_a_run_not_awaiting_approval_cannot_be_answered`: a queued run gives `NOT_AWAITING` to both.
- `test_an_approval_after_the_persons_ceiling_fails_the_run`: with the person's ceiling at $3.25 and $3.25 charged today, `approve` answers `state == "failed"`. The row's reason is the person's `reason_before_start`. The approval is recorded. The queue never holds the run. `test_an_approval_after_the_days_ceiling_fails_the_run` does the same with the instance's (Review focus 4).
- `test_approve_and_drop_at_once_give_one_answer`: `asyncio.gather` of both, with `return_exceptions=True`, gives one success and one `NOT_AWAITING`, one audit entry of the winner's action, and a row in the winner's state (Review focus 1).
- `test_an_approval_and_the_lapse_at_once_give_one_answer`: `approve` gathered with `lapse(NOW + WAITS)` gives either a queued run with one `run_approved` entry, or a cancelled run with `UNAPPROVED` and one `run_lapsed` entry, never both (Review focus 1).
- `test_a_run_nobody_approves_lapses_a_day_after_it_was_made`: `lapse(NOW + WAITS - timedelta(seconds=1))` cancels nothing. `lapse(NOW + WAITS)` returns 1, cancels the run with `UNAPPROVED`, writes one `run_lapsed` entry with `person_id` None and an empty `login`, and frees its count in the queue.
- `test_a_run_held_again_after_a_restart_still_lapses`: after `recover`, the lapse at `NOW + WAITS` cancels it (Review focus 2).
- `test_an_approval_after_the_run_lapsed_is_refused`: with the clock at `NOW + WAITS` and no sweep yet, `approve` cancels the run with `UNAPPROVED` and answers `NOT_AWAITING`.
- `test_a_page_read_after_the_lapse_shows_the_run_cancelled`, and the same for `runs_for`.
- `test_the_sweep_lapses_runs`: `_sweep_once(limits, results, lapse=...)` calls the lapse with the time, and a `DatabaseError` from it is logged by class and stops no other step.
- `test_stopping_a_run_awaiting_approval_cancels_it`: an admin's `stop` cancels it with `CANCELLED` and records `run_stopped`.
- `test_a_run_awaiting_approval_shows_its_estimate_allowance_and_lapse`: `run_page` answers `awaiting` with `estimate_usd == "5.00"`, `allowance_usd == "4.00"`, and `lapses_at` a day after `NOW`. For the person who started it, `may_approve` is true, `may_stop` is false, and `spent_today_usd == "1.85"` after a charge of $1.85 today. For an admin who did not start it, `may_approve` is false, `may_stop` is true, and `spent_today_usd` is None.
- `test_the_default_callers_are_the_orchestrators_own_user_and_the_web_process` gains `approve` and `drop` for the web process.

In `tests/test_orchestrator_client_parsing.py`: a page with `awaiting`, `may_approve`, and `spent_today_usd` parses, and one without them parses with the defaults.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_orchestrator_protocol.py tests/test_run_page.py tests/test_orchestrator_client_parsing.py -q -k "approv or drop or lapse or declined or awaiting or default_callers or sweep"`
Expected: the new tests fail on the unknown operations and fields.

- [ ] **Step 3: Answer a run**

`approve` and `drop` each lapse overdue runs first, then read the run through `_visible` and refuse in this order: `NO_SUCH_RUN`, `NOT_YOURS_TO_APPROVE`, `NOT_AWAITING`. `approve` then asks `_reached(person_id: int) -> str | None` for a reached ceiling's reason. `_refuse_a_reached_ceiling` now raises that reason. Only then does either take the run with `queue.take_awaiting`, and None means `NOT_AWAITING`. Between the take and the requeue only the row's update is awaited. A stop in that moment finds the run off the queue and asks it to stop, so the run ends as stopped when it starts. `approve` updates the row from awaiting to queued only where it still awaits, and requeues it, or fails it with the reason from `_reached`. `drop` cancels it with `DECLINED` through `_cancel_queued(run_id, why)`, which now covers both states. Each then records its entry as ruling 8 says.

- [ ] **Step 4: Lapse what nobody answered**

`lapse(now)` reads the rows awaiting approval made at or before `now - WAITS`, takes each from the queue, and cancels those it took with `UNAPPROVED`. `runs_for` and `run_page` call it with the clock first. `_sweep_once`, `_sweep_hourly`, and `_sweep_guarded` take `lapse: Callable[[datetime], Awaitable[int]]`. The lapse runs first in each sweep and is guarded by `DatabaseError` as the other steps are. `run_service` passes the orchestrator's.

- [ ] **Step 5: Show it on the page**

`page_of` takes `may_approve: bool` and `spent_today: Decimal | None` and adds `awaiting`, `may_approve`, and `spent_today_usd`. `_run_page` works them out with the clock, the person's spend since the start of the day by `spent_by`, and `approval.lapses_at`. The client, the `Protocol`, and the fake gain `approve` and `drop`. The fake records each call and raises a refusal put in `refusals`.

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_orchestrator_protocol.py tests/test_run_page.py tests/test_orchestrator_client_parsing.py tests/test_queue.py tests/test_web_runs.py -q`
Expected: pass.

- [ ] **Step 7: Commit**

`git commit -m "Approve, drop, and lapse runs awaiting approval"`

### Task 4: The run's page and the Runs list

**Files:**
- Modify: `footfall/web/runs.py`, `footfall/web/urls.py`, `footfall/web/tools.py` (`said_until` only), `footfall/web/admin.py` (`_ACTIONS`), `footfall/web/templates/footfall/run.html`, `footfall/web/templates/footfall/runs.html`
- Test: `tests/test_web_runs.py`, `tests/test_web_admin.py`

**Interfaces:**
- Consumes: `RunSummary.awaiting`, `may_approve`, and `spent_today_usd`, and the client's `approve` and `drop`, from Task 3. `NOT_YOURS_TO_APPROVE`, `NOT_AWAITING`, `DECLINED`, and `UNAPPROVED` from `approval`, and `CANCELLED` from `footfall.orchestrator.run`.
- Produces: routes `runs/<run:run_id>/approve` named `"approve"` and `runs/<run:run_id>/drop` named `"drop"`, each POST only. `tools.said_until(at: str) -> str` in `footfall/web/tools.py` gives `"15:02 UTC on 11 December"` for `"2026-12-11T15:02:00+00:00"`. Task 5 uses it too.

- [ ] **Step 1: Write the failing tests**

In `tests/test_web_runs.py`, with a page whose `awaiting` is `Awaiting("7.00", "3.25", "2026-12-11T15:02:00+00:00")`, seven waiting testers, and the token `ci-checks`:
- `test_an_awaiting_run_shows_its_starter_the_notice`: with `may_approve=True` and `spent_today_usd="1.85"`, the page holds `<h2 id="approval-h">Waiting for your approval</h2>`, `The run's estimate of $7.00 is above the token's allowance of $3.25. It waits until you approve it.`, `You have spent $1.85 today.`, and `Footfall cancels it at 15:02 UTC on 11 December if nobody approves it.` The form posts to `/runs/<id>/approve` with a CSRF token, and its buttons are `Approve the run`, a `btn-primary`, then `Drop the run`, a `btn-danger` with `formaction="/runs/<id>/drop"`. There is no `Stop the run`.
- `test_an_awaiting_run_tells_others_who_must_approve_it`: with `may_approve=False`, the heading is `Waiting for approval`, the text is `It waits until octocat approves it.`, and the page has no spend and no form but Stop's. With `may_stop=True` it has `Stop the run`; with false it has none.
- `test_an_awaiting_run_has_its_estimate_and_does_not_refresh`: the first figure is `<span class="label label-warn">Awaiting approval</span>` captioned `State`, the third is `None` captioned `Findings`, and the fourth is `$7.00` captioned `Estimate`. The page has no `http-equiv="refresh"` and no `Refresh every`.
- `test_an_awaiting_runs_findings_appear_once_it_starts`: the Findings section holds `<p class="lede">Findings appear here once the run starts.</p>` and no observations note. Hosts holds `The hosts appear here when the run ends.`
- `test_approving_posts_to_the_orchestrator_and_comes_back`: without the CSRF token, 403 and no call. With it, one `approve` call with `by`, `run_id`, `within=None`, and `through=None`, then a 302 to the run with `Cache-Control: no-store`. `test_dropping_posts_to_the_orchestrator_and_comes_back` does the same for `drop`.
- `test_an_answer_refused_as_not_yours_shows_why`: `NOT_YOURS_TO_APPROVE` from either gives the run's page with 403 and the refusal in its alert.
- `test_a_second_click_on_approve_comes_back_to_the_run`: `NOT_AWAITING` gives a 302 to the run.
- `test_approve_and_drop_take_only_post`: GET gives 405.
- `test_the_runs_list_labels_an_awaiting_run`: the row holds `<span class="label label-warn">Awaiting approval</span>` and `None` under Findings.
- `test_a_declined_or_lapsed_run_says_why`: a cancelled run with `DECLINED` shows `Stopped: the run was declined.` and one with `UNAPPROVED` shows `Stopped: nobody approved the run within a day.`, each in a `lede`. A run cancelled with `CANCELLED` shows neither.

In `tests/test_web_admin.py`: `test_the_audit_log_names_approvals_declines_and_lapses`: entries `run_approved`, `run_declined`, and `run_lapsed` show `Run approved`, `Run declined`, and `Run lapsed`.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_web_runs.py tests/test_web_admin.py -q -k "awaiting or approv or drop or declined or second_click"`
Expected: the new tests fail on the missing routes, notice, and labels.

- [ ] **Step 3: Add the views and routes**

`approve_view` and `drop_view` follow `stop_view`, with the refusals of ruling 14.

- [ ] **Step 4: Show the run awaiting approval**

`_STATES` and `_KINDS` gain `awaiting_approval` as `Awaiting approval` and `warn`. `_findings` gives `None` for it. `_Figure` gains `kind: str = ""`, which the template draws as a label. `_figures` gives the run awaiting approval the label, `None`, and the estimate as the mockup has them. `_refreshes` and the refresh link leave it out. The view passes a `notice` with the copy of Step 1, built with `said_until` and the run's `started_by_login`. `run.html` draws it after the title row, as `<section class="section panel narrow notice" aria-labelledby="approval-h">` with the mockup's markup and `{% csrf_token %}`. The Findings section for it is the mockup's. `_reason` gives a cancelled run's lede of ruling 13 as `stopped_because`, drawn as `<p class="lede">`.

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_web_runs.py tests/test_web_admin.py tests/test_docs_story.py -q`
Expected: pass.

- [ ] **Step 6: Check the pages in the browser**

Draw a run awaiting approval, as the person who started it and as an admin who did not, and the Runs list with it, from the test client in the light and dark themes at 1440 and 390 pixels. Compare them with run-awaiting.html and runs.html.

- [ ] **Step 7: Commit**

`git commit -m "Show Approve and Drop on a run awaiting approval"`

### Task 5: What agents see

**Files:**
- Modify: `footfall/web/tools.py`, `footfall/web/run_tasks.py`, `footfall/web/endpoint.py`
- Test: `tests/test_web_tools.py`, `tests/test_web_run_tasks.py`, `tests/test_web_endpoint.py`

**Interfaces:**
- Consumes: `Started.state` and `Started.awaiting` from Task 2, `RunSummary.awaiting` and the client's `approve` and `drop` from Task 3, and `said_until` from Task 4.
- Produces, in `tools.py`: `Caller` gains `allowance_usd: str | None = None` and `may_approve: bool = False`, and `holding` copies the token's allowance. `awaiting_message(*, login: str, page: str, awaiting: Awaiting) -> str`, `question_of(page: RunPage) -> str`, `async approval_question(caller: Caller, run_id: str) -> str`, and `async answer_approval(caller: Caller, *, run_id: str, approved: bool | None) -> dict[str, object]`.
- Produces, in `run_tasks.py`: `APPROVE = "approve"`, `approval_in(answers: Mapping[str, Answer]) -> bool | None`, and `approval_asked(message: str) -> Question`, the one question with the schema `{"type": "object", "properties": {"approve": {"type": "boolean", "title": "Start the run"}}, "required": ["approve"]}`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_web_tools.py`:
- `test_start_run_sends_the_tokens_allowance`: a caller holding `"3.25"` sends `allowance="3.25"`.
- `test_start_run_answers_a_queued_run_with_its_state`: `state == "queued"`, with `place` and `page` as before.
- `test_start_run_answers_a_run_awaiting_approval_with_its_page`: the answer has `state == "awaiting_approval"`, `estimate_usd == "7.00"`, `allowance_usd == "3.25"`, `approve_by == "2026-12-11T15:02:00+00:00"`, `page`, and `message == "The run's estimate of $7.00 is above the token's allowance of $3.25. It waits until octocat approves it on its page, https://footfall.example/runs/<id>. Footfall cancels it at 15:02 UTC on 11 December if nobody approves it."`, and no `place`.
- `test_run_status_of_an_awaiting_run_gives_the_same_message`.
- `test_answer_approval_approves_drops_or_leaves_the_run`: for a caller that may approve, `approved=True` calls `approve` with `through` the caller's name and answers the run's status. False calls `drop`. None calls neither and answers as `start_run` does for a run that waits.
- `test_answer_approval_refuses_a_caller_that_may_not_approve`: a token's caller gets `ToolRefused("Only the run's page can approve a run started with this token: https://footfall.example/runs/<id>.")` and no call.
- `test_the_question_gives_the_app_the_commit_the_personas_the_estimate_and_todays_spend`: `question_of(page)` is `"Start a full run of octo/app at e52a1f9 with 7 personas: <ids in the run's order, the last after "and">? Its estimate of $7.00 is above the allowance of $3.25. You have spent $1.85 today."`

In `tests/test_web_run_tasks.py`:
- `test_an_awaiting_run_is_working_with_its_page_for_a_token`: `working`, with `awaiting_message` as its message.
- `test_an_awaiting_run_asks_a_caller_that_may_approve`: `input_required` with one question keyed `approve`, its message `question_of(page)`, and the schema above.
- `test_an_answer_of_yes_approves_and_no_drops`: `answer` returns true, and accept with `{"approve": True}` calls `approve`. Accept with false, and decline, call `drop`.
- `test_a_dismissed_question_leaves_the_task_working_with_the_page`: cancel calls neither, returns true, and the next `get` is `working` with the page's message.
- `test_a_token_cannot_answer_a_task`: `answer` returns false and calls nothing.
- `test_a_declined_or_lapsed_run_is_cancelled_with_its_reason`: the cancelled task's message is `The run was declined.` or `Nobody approved the run within a day.` A run stopped with `CANCELLED` has none, as now.

In `tests/test_web_endpoint.py`, each with `authorise` answering a caller with `may_approve=True` before `fresh_app` builds the App, unless it says otherwise:
- `test_the_app_seals_questions_with_a_key_from_the_secret_key`: the key is 32 bytes and differs under another `SECRET_KEY`.
- `test_start_run_asks_a_caller_that_may_approve_when_the_run_waits`: a 2026-07-28 call whose capabilities include forms gets `input_required` with the one question.
- `test_yes_to_the_question_queues_the_run` and `test_no_to_the_question_drops_it`: the call made again with the answers and the state calls `approve` or `drop` with the run's id from the state, and never `start_from_github` a second time.
- `test_a_dismissed_question_answers_with_the_page`.
- `test_an_agent_token_is_never_asked`: with `Caller.holding`, the same call answers with the page's message and no question.
- `test_a_task_asks_through_the_task`: with the Tasks extension declared, `start_run` answers with the task, and `tasks/get` answers `input_required`.

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_web_tools.py tests/test_web_run_tasks.py tests/test_web_endpoint.py -q -k "approv or awaiting or question or asks or allowance or seal or declined or dismissed"`
Expected: the new tests fail on the missing fields and functions.

- [ ] **Step 3: Answer with the state**

`start_run` sends `caller.allowance_usd` and answers as ruling 12 says. `status_of` adds the same fields and message for a run awaiting approval. `answer_approval` refuses a caller that may not approve, then calls `approve` or `drop` under `_refusals`. `NOT_AWAITING` there answers the run's status as it now stands.

- [ ] **Step 4: Ask through the task**

`_state(page, days, caller, dismissed)` gives a run awaiting approval `input_required` with `approval_asked(question_of(page))` for a caller that may approve and has not dismissed it, and `working` with `awaiting_message` otherwise. `RunTasks` keeps `_dismissed: set[tuple[Hashable, str]]`. `answer` reads `approval_in(answers)`, calls `answer_approval`, and returns true. It returns false for a caller that may not approve or cannot see the run. A cancelled run's message is its reason with a capital and a full stop when the reason is `DECLINED` or `UNAPPROVED`.

- [ ] **Step 5: Ask in the call**

`App` gains `seal_key` as ruling 11 says, and `start_run`'s `Tool` gains `asks=True`. `_start` answers a round after the first with `answer_approval(caller, run_id=call.kept["run_id"], approved=approval_in(call.answers))`. On the first round it starts the run. A task-capable call answers `Started` as now. Otherwise, a run that waits, for a caller that may approve, on a call that can ask, answers `Questions((approval_asked(message),), keep={"run_id": run_id})`, where `message` comes from `approval_question` through `ask`, as every orchestrator call from the synchronous side does. Anything else answers plainly.

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_web_tools.py tests/test_web_run_tasks.py tests/test_web_endpoint.py tests/test_web_endpoint_sdk.py -q`
Expected: pass.

- [ ] **Step 7: Commit**

`git commit -m "Tell agents a run awaits approval, and ask callers that may"`

### Task 6: The documents

**Files:**
- Modify: `docs/architecture.md`, `docs/security.md`, `docs/using-footfall.md`, `docs/configuration.md`, `CHANGELOG.md`, and `docs/design.md` and `AGENTS.md` only where a line has become wrong
- Test: `tests/test_docs_story.py` and the documentation tests that already run

- [ ] **Step 1: Write the changes**

- **architecture.md:** under "The queue", runs awaiting approval are held aside, never start, count towards the 20, and are held again after a restart. A new section, "Runs that wait for approval", gives the estimate, the allowance and its cap, the two operations, the races the queue decides, the lapse, and the audit entries. Under "Agent tokens", the cap is the highest allowance in Settings, which is the run ceiling until an admin sets one. The table of operations gains `approve` and `drop`. The paragraph on tasks gives a run awaiting approval its two statuses.
- **security.md:** under "Your API key and your spend", the allowance bounds what an agent token can spend without a person. Nobody but the person who started a run can approve it, and a token never can.
- **using-footfall.md:** under "A run's page", the notice, **Approve the run**, and **Drop the run**, and what others see. Under "Tokens", step 5 says the allowance runs from $0 to the highest allowance in Settings, and a blank one takes the default allowance or the highest when that is lower. Under "Settings", a bullet: **Agents** holds the default allowance for a new token and the highest allowance a token may have.
- **configuration.md:** the Settings table gains `Default allowance | $5, from $0 to $1,000 |` and `Highest allowance | The cost ceiling for a run, from $0 to $1,000 |`.
- **CHANGELOG.md, under Added:** `- A run estimated above its token's allowance waits until the person who started it approves it on its page. Footfall cancels it if nobody does within a day.` and `- Settings holds the default allowance for a new token and the highest allowance a token may have.`

- [ ] **Step 2: Check the voice**

Run `python3 -I "$V" --register docs` on each changed document, and `python3 -I "$V" --register ui` on the new interface text in `run.html`, `settings.html`, `runs.py`, `tools.py`, and `approval.py`. Expected: no errors. Read each changed sentence back against the skill.

- [ ] **Step 3: Run the documentation tests and the hooks**

Run: `uv run pytest tests/test_docs_story.py -q && SKIP=pytest uv run pre-commit run --all-files`
Expected: pass. `test_every_label_using_footfall_quotes_is_on_a_page` finds **Approve the run**, **Drop the run**, and **Agents** on the pages.

- [ ] **Step 4: Commit**

`git commit -m "Describe runs that wait for approval in the documents"`
