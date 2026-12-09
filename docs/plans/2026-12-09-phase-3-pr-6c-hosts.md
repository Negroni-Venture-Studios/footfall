# Runs from GitHub, the hosts: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A run's page lists the hosts outside the server that the run's containers reached, and the hosts the egress proxy refused them.

**Architecture:** The egress proxy already keeps, per run, the allow-listed hosts it connected to. It now also keeps the names it refused, up to a cap, and a count of the refused requests past the cap. A new `hosts` operation replaces `reached` on the proxy's control socket. The runner gains a `hosts` operation that asks the proxy. When a run ends, finished, failed, or cancelled, the orchestrator asks the runner for the run's hosts after asking it to stop the run, and saves them on the run. The record survives the proxy's `revoke_run`, so the order is safe. The run's page reply carries them, and the page lists them.

**Tech stack:** Python 3.12, asyncio, Django models, migrations, and templates. No new dependency.

**Spec:** `docs/specs/2026-12-07-phase-3-droplet-design.md`, section "A run's page" (the "Hosts reached" sample and "The hosts come from the egress proxy's record of the hosts each container requested. The runner collects it when the run ends.") and item 6 of "The pull requests" (this is the third). `docs/design.md` says "Footfall lists every host a run's containers reached on the run's page."

## Global constraints

- The proxy decides and records. The runner alone talks to the proxy's control socket. The orchestrator alone talks to the runner. The web process gets the hosts through the `run_page` operation it already has. No new web operation.
- A refused host name is chosen by code under test. It is shown as text inside `<code>`, never as a link, and Footfall never looks it up or fetches it. Every name is saved through the run's redactor, as every other saved text is.
- Recording hosts never fails a run. A failed read leaves the run without hosts and is logged by the error's class only, as `_finish` logs a failed stop.
- Interface text and documents use British English and sentence case, with no em or en dashes. Every line of copy below is exact.
- Test first, with inputs that cannot coincide with a default. Run only focused test files: `uv run pytest -q -p no:cacheprovider <files>`. Always `uv run`.
- Commit messages are imperative with a first line under 72 characters, and end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.

### The numbers

| Name | Value | Where |
|---|---|---|
| `MOST_REFUSED` | 32 distinct refused names kept per run | `footfall/hosts.py` |
| `remembered_runs` | 1024 runs, as now; the refused names share its eviction | `footfall/proxy/policy.py` |

### The copy

| Where | Text |
|---|---|
| Section heading | `Hosts` |
| Run not ended | `The hosts appear here when the run ends.` |
| Ended, no record | `Footfall has no record of the hosts this run reached.` |
| Ended, none | `The egress proxy recorded no host for this run's containers.` |
| Column headings | `Host`, `What the proxy did` |
| Outcomes | `Reached`, `Refused` |
| More refused | `The proxy also refused 1 request for another host.` / `The proxy also refused {n} requests for other hosts.` |
| Note under a list with a refused host | `The code under test chose every name on this list. A refused name may be written to mislead.` |

## Review focus

1. Code in a run asks the proxy for thousands of distinct names not on its list. The proxy keeps 32 names and counts the rest. The runner's reply, the saved row, and the page stay small. Task 1 and Task 4.
2. The proxy has restarted, or the runner cannot be reached, when a run ends. The run ends as it would have and its page says Footfall has no record of its hosts, never that the run asked for none. Tasks 1 and 3.
3. A run is cancelled, fails at install, or is stopped by the runner for its lifetime or its disk. Its hosts are still collected. Task 3.
4. A refused name holds the run's throwaway password as a label, as in `s3cret.evil.example`. The saved name and the page show it redacted. Task 3.
5. A run that an orchestrator restart failed (`recover`) never reaches the end of `execute`. Its page says Footfall has no record of its hosts. Task 4.

---

### Task 1: The proxy keeps refused names and answers `hosts`

**Files:**
- Modify: `footfall/hosts.py` (the `Hosts` dataclass, shared by proxy, runner, and orchestrator)
- Modify: `footfall/proxy/policy.py`, `footfall/proxy/server.py`, `footfall/proxy/control.py`
- Test: `tests/test_proxy_policy.py`, `tests/test_proxy_server.py`, `tests/test_proxy_control.py`

**Interfaces:**
- Produces: `footfall.hosts.Hosts`, a frozen dataclass with `reached: list[str]`, `refused: list[str]`, and `more_refused: int`. Both lists are sorted and hold no repeats.
- Produces: `Policy.refuse(run_id: str, host: str) -> None` and `Policy.hosts(run_id: str) -> Hosts | None`. The run's record opens when the proxy starts listening for the run, so a run that reached nothing has an empty `Hosts`. `record` and `refuse` add only to an open record. `hosts` answers `None` when the policy holds no record of the run: the proxy never listened for it, it was evicted, or the proxy has restarted since. `Policy.record(run_id, host)` keeps its signature. `Policy.reached` goes; `hosts` replaces it.
- Produces: the control operation `{"op": "hosts", "run_id": "r_..."}` answering `{"ok": true, "result": {"reached": [...], "refused": [...], "more_refused": n}}`, or `{"ok": true, "result": null}` when the proxy holds no record, and `ProxyControlClient.hosts(run_id) -> Hosts | None`. The `reached` operation and `ProxyControlClient.reached` go.

- [ ] **Step 1: Write the failing tests.**
  - `test_proxy_policy.py`: `test_refused_names_are_kept_sorted_and_without_repeats`; `test_a_name_both_reached_and_refused_is_in_both_lists`; `test_past_32_refused_names_the_rest_are_counted` (40 distinct names, each refused twice: 32 names kept, the first 32 by arrival, and `more_refused` 16, one for each request to a name not kept); `test_hosts_survive_revoke_run`; `test_refused_names_share_the_bound_on_remembered_runs`; `test_hosts_of_a_run_with_no_record_is_empty`. Rewrite the existing `reached` tests against `hosts`.
  - `test_proxy_server.py`: a CONNECT and a plain HTTP request for a name not on the list both appear in `hosts(RUN).refused`; a listed name that resolves to a private address appears in `refused`; a request from an unknown client records nothing; an invalid name records nothing; `test_reached_recorded` asserts `hosts(RUN) == Hosts(reached=[...], refused=[...], more_refused=0)`.
  - `test_proxy_control.py`: the round trip through `ProxyControlClient.hosts`; the bad-input table refuses `hosts` with a short run id; a reply whose lists hold a non-string, or whose count is negative or not an integer, raises `ConnectionError`.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** In `Policy`, keep one record per run holding the reached set, the refused names in arrival order up to `MOST_REFUSED`, and the count. The record is evicted with its run under `remembered_runs` as now. In `ProxyServer._serve`, call `policy.refuse(decision.run_id, request.host)` when the policy refuses a request whose run is known, and when `_resolved` refuses a listed name. A port refusal records the name when the policy knows the client's run. An invalid name records nothing. Update the module docstrings of `policy.py` and `control.py`.
- [ ] **Step 4: Run** `uv run pytest -q -p no:cacheprovider tests/test_proxy_policy.py tests/test_proxy_server.py tests/test_proxy_control.py`, then `uv run mypy`.
- [ ] **Step 5: Commit** "Keep the names the proxy refused each run".

### Task 2: The runner answers `hosts`

**Files:**
- Modify: `footfall/runner/service.py`, `footfall/runner/server.py`, `footfall/runner/client.py`
- Test: `tests/test_runner_service.py`, `tests/test_runner_protocol.py`, `tests/runner_fakes.py`

**Interfaces:**
- Consumes: `Hosts` and `ProxyControlClient.hosts` from Task 1.
- Produces: `ProxyControl.hosts(run_id) -> Hosts | None` in place of `reached`. `RunnerService.hosts(run_id: str) -> Hosts | None`. The runner operation `{"op": "hosts", "run_id": "r_..."}`, in `_CONTROL_OPS` so it never waits behind a `prepare`, answering the three fields, or null when the proxy holds no record. `RunnerClient.hosts(run_id) -> Hosts | None`.

- [ ] **Step 1: Write the failing tests.**
  - `test_runner_service.py`: `test_hosts_come_from_the_proxy_after_the_run_stops` (the fake proxy holds hosts for the run; `stop` and then `hosts` return them); `test_hosts_of_a_run_the_runner_stopped_itself` (a lifetime stop); `test_a_proxy_that_cannot_be_reached_is_a_runner_error`; `test_hosts_refuses_a_bad_run_id`.
  - `test_runner_protocol.py`: the round trip through `RunnerClient.hosts`; `hosts` with no run id is refused; `test_hosts_does_not_queue_behind_prepare`, as for `stop` and `status`; a garbled reply raises `RunnerError`.
  - `runner_fakes.py`: `FakeProxy` holds a `Hosts` for each run, records the call, and can be told to fail.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** `RunnerService.hosts` checks the run id and asks the proxy; an `OSError` becomes a `RunnerError`, as other proxy failures do. It needs no run lock, because it reads the proxy's record only. The client checks the result's shape as `reached` was checked.
- [ ] **Step 4: Run** `uv run pytest -q -p no:cacheprovider tests/test_runner_service.py tests/test_runner_protocol.py tests/test_proxy_control.py`, then `uv run mypy`.
- [ ] **Step 5: Commit** "Ask the runner for the hosts a run reached".

### Task 3: The orchestrator saves a run's hosts when it ends

**Files:**
- Modify: `footfall/runs/models.py`; Create: `footfall/runs/migrations/0008_run_hosts.py`
- Modify: `footfall/orchestrator/run.py`
- Test: `tests/test_orchestrator_run.py`, `tests/orchestrator_fakes.py`, `tests/test_runs_models.py`

**Interfaces:**
- Consumes: `RunnerClient.hosts` from Task 2.
- Produces: `Run.hosts`, a nullable `JSONField` holding `{"reached": [...], "refused": [...], "more_refused": n}`. It is null until the run's hosts are collected and stays null when they could not be.
- Produces: `Runner.hosts(run_id) -> Hosts | None` in the orchestrator's `Runner` protocol. `None` leaves `Run.hosts` null.

- [ ] **Step 1: Write the failing tests.**
  - `test_orchestrator_run.py`: `test_a_finished_run_saves_its_hosts`; `test_a_failed_run_saves_its_hosts`; `test_a_cancelled_run_saves_its_hosts`; `test_hosts_are_read_after_the_runner_stops_the_run`; `test_hosts_are_read_even_when_the_stop_fails`; `test_a_failed_hosts_read_leaves_the_run_as_it_ended` (the run finishes, `hosts` stays null, and the log line names the error's class only); `test_a_name_holding_the_password_is_saved_redacted`. Update the existing assertions that `runner.ops()[-1] == "stop"` to the new order.
  - `orchestrator_fakes.py` and the fake runners in `test_orchestrator_run.py`: a `hosts` method that records the call and returns a set `Hosts`.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** In `execute`'s end block, after `_finish` and whether or not the stop succeeded, read the hosts in a `try` of their own, redact each name with the run's password when there is one, and save `hosts` with the run's state, reason, and `finished_at` in the one `asave`. `recover` in `footfall/orchestrator/queue.py` does not read hosts.
- [ ] **Step 4: Run** `uv run pytest -q -p no:cacheprovider tests/test_orchestrator_run.py tests/test_runs_models.py tests/test_orchestrator_protocol.py`, then `uv run mypy`.
- [ ] **Step 5: Commit** "Save the hosts a run reached when it ends".

### Task 4: The run's page lists the hosts

**Files:**
- Modify: `footfall/orchestrator/run_page.py`, `footfall/orchestrator/client.py`
- Modify: `footfall/web/runs.py`, `footfall/web/templates/footfall/run.html`
- Modify: `docs/architecture.md`, `docs/security.md`, `docs/design.md`, `docs/specs/2026-12-07-phase-3-droplet-design.md`, `CHANGELOG.md`, `AGENTS.md` (line 10), `README.md` (line 33)
- Test: `tests/test_run_page.py`, `tests/test_orchestrator_protocol.py`, `tests/test_web_runs.py`, `tests/web_fakes.py`

**Interfaces:**
- Consumes: `Run.hosts` from Task 3.
- Produces: the `run_page` reply's new top-level key `"hosts"`, either `null` or the saved object. The client's `HostsView` (frozen: `reached: list[str]`, `refused: list[str]`, `more_refused: int`) and `RunPage.hosts: HostsView | None`, given the default `None` and placed last so that existing constructors still work.

- [ ] **Step 1: Write the failing tests.**
  - `test_run_page.py`: `page_of` gives the saved hosts, and `None` for a run with none saved.
  - `test_orchestrator_protocol.py`: the client reads `hosts` into a `HostsView`, and a reply whose `hosts` is garbled raises the client's garbled-reply error.
  - `test_web_runs.py`: one test for each line of the copy table: a running run, an ended run with no record, an ended run that reached nothing, a run with reached and refused hosts (each in `<code>`, its outcome beside it, no `<a` in the section, and the note), one more refused request, and several. A refused name holding `<script>` from the fake shows escaped.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** The section sits after the findings and before the "All runs" link. Reached hosts come first, then refused ones, each list in its saved order. The note appears only when a refused name is listed.
- [ ] **Step 4: Docs.**
  - `docs/architecture.md`: the `run_page` row adds the hosts, the runner's and the proxy's operation lists gain `hosts` in place of `reached`, and the end of a run says the orchestrator reads the hosts after the stop.
  - `docs/security.md`: a refused name is chosen by code under test, is shown as text, and is never looked up.
  - `docs/design.md`: "Footfall lists every host a run's containers reached on the run's page" becomes "Footfall lists on the run's page every host a run's containers reached and up to 32 host names the proxy refused them".
  - The spec's line on where the hosts come from says the orchestrator asks the runner when the run ends.
  - `CHANGELOG.md` gets a line under `[Unreleased]`. `AGENTS.md` line 10 and `README.md` line 33 say where phase 3 stands.
- [ ] **Step 5: Run** `uv run pytest -q -p no:cacheprovider tests/test_run_page.py tests/test_orchestrator_protocol.py tests/test_web_runs.py tests/test_web.py tests/test_doc_links.py`, then `uv run mypy` and `uv run ruff check . && uv run ruff format --check .`.
- [ ] **Step 6: Commit** "List the hosts a run reached and the proxy refused".
