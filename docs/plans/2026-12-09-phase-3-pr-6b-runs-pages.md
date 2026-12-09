# Runs from GitHub, the pages: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A signed-in person starts a run of a repository on GitHub from the Runs page, sees the runs of the repositories they can read, and follows a run on its own page, which the person who started it or an admin can stop.

**Architecture:** The web process cannot open the run database or a run's results folder, so every page reads through new person-scoped operations on the orchestrator's socket: `runs_for`, `run_page`, `stop`, and `screenshot`. Each checks that the person may see the run before it answers. The person-less `runs`, `status`, `results`, and `cancel` leave the web process's operations. The pages are server-rendered Django views and templates with no JavaScript. Before a run from GitHub downloads its files, the orchestrator checks that the workspaces' disk has room for the run's disk budget and a reserve.

**Tech stack:** Python 3.12, Django views, templates, and migrations, asyncio. No new dependency.

**Spec:** `docs/specs/2026-12-07-phase-3-droplet-design.md`, sections "Running a repository from GitHub" and "A run's page", and item 6 of "The pull requests" (this is the second of its pull requests). The hosts each run reached come in a third pull request; this one's run page has no hosts section.

## Global constraints

- Only the orchestrator opens the run database and a run's results folder. Run folders stay mode 0700 and their files 0600. The web process gets everything through the socket.
- Every new operation takes `by`, the signed-in person's GitHub id. A person may see a run when they are allowed and either are an admin or can read the run's repository (a `Readable` row). Only admins see runs started from a local folder. A run a person may not see answers exactly as a run that does not exist.
- Only the person who started a run, or an admin, can stop it.
- Tester text is shown as text, never as HTML, and the findings carry the `OBSERVATIONS` label from `footfall/tester/report.py`.
- The pages have no JavaScript. Every POST form has `{% csrf_token %}`. Views use `page`, `redirect`, and `plain` from `footfall/web/pages.py`.
- No new dependency. Footfall has six runtime dependencies.
- Interface text and documents use British English and sentence case, with no em or en dashes. Every refusal, label, and line below is exact copy.
- Test first, with inputs that cannot coincide with a default. Run only focused test files: `uv run pytest -q -p no:cacheprovider <files>`. Always `uv run`.
- Commit messages are imperative with a first line under 72 characters, and end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.

### The copy

| Name | Text |
|---|---|
| `SHORT_OF_DISK` | `The server has too little disk space free for this run's files. Try again when other runs have finished.` |
| `NO_ACCESS` | `You no longer have access to Footfall. Sign in again.` |
| `NO_SUCH_RUN` | `There is no run {run_id}.` |
| `NOT_YOURS` | `Only the person who started this run, or an admin, can stop it.` |
| `NO_SUCH_SCREENSHOT` | `Run {run_id} has no such screenshot.` |

## Review focus

1. A person who can read one repository asks for the page, a screenshot, or a stop of a run of another repository, or of a local run, by its id. Each answers `NO_SUCH_RUN`, as for an id that does not exist. Tasks 2, 3, and 4.
2. A screenshot path with `..`, an absolute path, a path that is not one of the run's findings' screenshots, or a symlink in the run's folder is refused with `NO_SUCH_SCREENSHOT`. Task 4.
3. A finding whose title, steps, or results hold `<script>` or `<img onerror=...>` shows that text on the page, escaped. Task 6.
4. A person who lost access since the page loaded presses Start or Stop. The orchestrator refuses with `NO_ACCESS`, nothing starts or stops, and the page shows the message. Tasks 2 and 5.
5. A queued run, a quick run with no testers, a run whose merge was skipped (findings with no group), and a run of a persona since removed from `personas.toml` each render a page without an error. Tasks 3 and 6.

---

### Task 1: Check the workspaces' disk before a download

**Files:**
- Modify: `footfall/orchestrator/server.py` (`Orchestrator.__init__`, `_fetch`)
- Modify: `footfall/orchestrator/from_github.py` (add `SHORT_OF_DISK`)
- Modify: `tests/orchestrator_fakes.py` (`serving` passes `disk_free` through)
- Test: `tests/test_orchestrator_protocol.py`

**Interfaces:**
- Produces: `Orchestrator(..., disk_free: Callable[[Path], int] = _free_bytes)` where `_free_bytes(path) -> int` returns `shutil.disk_usage(path).free`. `DISK_RESERVE: Final = 2 * 1024**3` in `server.py`.

The check runs inside `async with self._downloads`, before the installation token is fetched. It counts the downloads under way, this one included, as `n`. It fails the run with `FetchFailed(SHORT_OF_DISK)` when `disk_free(self._workspaces) < n * self._disk_budget + DISK_RESERVE`. Call `disk_free` with `asyncio.to_thread`. Decrement the count in a `finally`.

- [ ] **Step 1: Write the failing tests**, using the `downloading` kit and `test_files_over_the_disk_budget_fail_the_run` as models, with `disk_budget=3 * 1024**2`:
  - `test_a_download_with_too_little_disk_free_fails_the_run`: `disk_free` returns `3 * 1024**2 + DISK_RESERVE - 1`. The run fails with `SHORT_OF_DISK`, the fake GitHub saw no tarball request and issued no installation token for it, and no workspace is left.
  - `test_a_download_with_just_enough_disk_free_goes_ahead`: `disk_free` returns `3 * 1024**2 + DISK_RESERVE`. The run's files arrive.
  - `test_two_downloads_at_once_each_need_room_for_both`: hold the first download open part-way (`drip_size` or a held read, as the cancel tests do). With `disk_free` returning `2 * 3 * 1024**2 + DISK_RESERVE - 1`, the second run fails with `SHORT_OF_DISK`. Release the first and it completes.
  - `test_the_disk_is_checked_where_the_workspaces_are`: the `disk_free` fake records its argument, which equals the orchestrator's workspaces folder.
- [ ] **Step 2: Run them and see them fail** for the missing parameter, not an import error.
- [ ] **Step 3: Implement** as above. `run_service` keeps the default.
- [ ] **Step 4: Run** `uv run pytest -q -p no:cacheprovider tests/test_orchestrator_protocol.py tests/test_orchestrator_run.py` and expect them to pass.
- [ ] **Step 5: Commit** "Check the workspaces' disk has room before a download".

### Task 2: List and stop runs for a person

**Files:**
- Modify: `footfall/orchestrator/server.py` (validators, `_OPS`, `WEB_OPERATIONS`, `answer`, new methods, module docstring)
- Modify: `footfall/orchestrator/client.py` (`RunListing`, `runs_for`, `stop`)
- Modify: `footfall/runs/models.py` (`AuditEvent.Action.RUN_STOPPED = "run_stopped"`)
- Create: `footfall/runs/migrations/0007_run_stopped.py`
- Modify: `footfall/web/admin.py` (`_ACTIONS` gains `"run_started": "Run started"` and `"run_stopped": "Run stopped"`)
- Create: `footfall/orchestrator/visible.py`
- Test: `tests/test_orchestrator_protocol.py`, `tests/test_web_admin.py`

**Interfaces:**
- Produces, in `footfall/orchestrator/visible.py`, all synchronous for `sync_to_async`:
  - `class NotAllowed(Exception)`.
  - `viewer(by: int) -> Person`, which raises `NotAllowed` unless a `Person` with that id has `allowed=True`.
  - `visible_runs(person: Person) -> QuerySet[Run]`: every run for an admin; otherwise the runs whose `repository` is one of the person's `Readable` rows (a local run's `repository` is `""`, which no `Readable` holds).
  - `visible_run(person: Person, run_id: str) -> Run`, which raises `Run.DoesNotExist` for a run the person may not see.
  - `may_stop(person: Person, run: Run) -> bool`: the person is an admin, or `run.started_by == person.github_id`.
- Produces on the socket:
  - `runs_for {by}` returns the 50 newest visible runs, newest first, each `{id, state, mode, app_name, repository, ref, commit, started_by_login, created_at, finished_at}`. `started_by_login` is the starter's `Person.login`, or `""` for a run with no starter or an unknown one.
  - `stop {by, run_id}` stops a run the person may see and may stop, through the existing `Orchestrator.cancel`. It returns `{run_id, state}`. It records `AuditEvent` `RUN_STOPPED` with `by`, `repository`, and detail `"{repository} at {sha7}"`, or the app's name for a local run, only when the run was queued or under way.
  - `NotAllowed` answers `NO_ACCESS`. A run the person may not see, or one that does not exist, answers `NO_SUCH_RUN`. A person who may see but not stop answers `NOT_YOURS`. All three are `Refused` with the copy above.
  - `WEB_OPERATIONS` gains `runs_for` and `stop`, and loses `runs`, `status`, `results`, and `cancel`. The command line keeps those four through `OPERATIONS`.
- Produces in the client: `@dataclass(frozen=True) class RunListing` with the ten fields above, and `async def runs_for(self, by: int) -> list[RunListing]` and `async def stop(self, by: int, run_id: str) -> str`, which returns the state.

- [ ] **Step 1: Write the failing tests.** Make the people and runs with `acreate`: an admin, a non-admin `WALKER` who reads `SHOP`, a run of `SHOP` started by `WALKER`, a run of `SHOP` started by another person, a run of `Negroni-Venture-Studios/other`, and a local run.
  - `test_runs_for_lists_only_the_runs_of_repositories_the_person_reads`: `WALKER` sees both `SHOP` runs, newest first, with `started_by_login`. The admin sees all four.
  - `test_a_local_run_is_listed_for_admins_only`.
  - `test_runs_for_a_person_without_access_is_refused`: `allowed=False` and an unknown id both answer `NO_ACCESS`.
  - `test_the_starter_can_stop_their_run_and_it_is_audited`: the queued run is cancelled, and one `RUN_STOPPED` event carries `by` and the repository.
  - `test_an_admin_can_stop_anyone_s_run`.
  - `test_a_reader_who_did_not_start_the_run_cannot_stop_it`: `NOT_YOURS`, the run is still queued, and there is no audit event.
  - `test_a_run_the_person_cannot_see_is_no_such_run`: the other repository's run, the local run, and `r_` followed by 26 `a`s all answer `NO_SUCH_RUN` for `WALKER`'s `stop`, with no audit event.
  - `test_stopping_a_run_that_is_over_changes_nothing_and_is_not_audited`.
  - Update `test_the_default_callers_are_the_orchestrators_own_user_and_the_web_process` for the new sets. `test_the_web_user_may_not_cancel_or_read_runs_without_a_person`: the web user's `cancel`, `status`, `results`, and `runs` are refused as operations it may not call.
  - In `tests/test_web_admin.py`: the audit page labels `run_started` and `run_stopped` events "Run started" and "Run stopped".
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement**, with `makemigrations` for 0007. Update the module docstring's list of operations.
- [ ] **Step 4: Run** `uv run pytest -q -p no:cacheprovider tests/test_orchestrator_protocol.py tests/test_web_admin.py tests/test_runs_models.py tests/test_audit.py` and `uv run mypy`.
- [ ] **Step 5: Commit** "List and stop runs for the person who asks".

### Task 3: A run's page from the orchestrator

**Files:**
- Create: `footfall/orchestrator/run_page.py`
- Modify: `footfall/orchestrator/server.py` (`run_page` op, `WEB_OPERATIONS`)
- Modify: `footfall/orchestrator/client.py` (dataclasses and `run_page`)
- Test: `tests/test_run_page.py`, `tests/test_orchestrator_protocol.py`

**Interfaces:**
- Consumes: Task 2's `viewer`, `visible_run`, `may_stop`, and `NotAllowed`.
- Produces, in `footfall/orchestrator/run_page.py`:
  - `LANGUAGES: Final[Mapping[str, str]]` gives a name for every locale in `footfall/data/personas.toml`: `ar-EG` Arabic, `de-DE` German, `en-GB` British English, `en-US` American English, `es-ES` Spanish, `fr-FR` French, `ja-JP` Japanese, `ru-RU` Russian, `sv-SE` Swedish, `tr-TR` Turkish.
  - `describe(persona: Persona) -> str` gives the device's name, the language (or the locale tag when `LANGUAGES` has none), `"{percent}% text"` only when `text_scale` is not 1.0, and `"dark"` or `"light"`, joined by `", "`. For example: `"iPhone SE, French, 200% text, dark"` and `"Laptop (Chrome), Arabic, light"`.
  - `page_of(run: Run, *, place: int | None, may_stop: bool) -> dict[str, object]` is synchronous and builds the reply below. A persona id that `load_personas` no longer has is described by its id. The finding's `tester` is `describe` of its source persona, or `"Scripted checks"` for `"scripted"`.
- Produces on the socket: `run_page {by, run_id}` answers as Task 2's `stop` does for `NO_ACCESS` and `NO_SUCH_RUN`. `place` comes from the queue while the run is queued. Otherwise it is `None`. The reply:
  - `run`: `{id, state, reason, mode, app_name, repository, ref, commit, started_by_login, created_at, started_at, finished_at, place, cost_usd, merge_status, may_stop}`. `cost_usd` is the sum of the run's charges, a float. `may_stop` is true only while the run is not over.
  - `testers`: `[{persona, description, status, step, findings}]` in the run's persona order. `step` is the highest `Step.number` saved for that persona, or 0. `findings` counts the run's findings with that `source`.
  - `done` is the number of testers whose status is finished, incomplete, or failed.
  - `groups`: `[{title, kind, severity, pages, findings}]`, most severe first in `Severity`'s order (blocker, major, minor, cosmetic), then by id. `pages` holds the findings' distinct pages in order. `findings` holds `[{tester, source, title, severity, page, steps, expected, actual, screenshots}]`.
  - `ungrouped`: the findings with no group, in the same shape and order.
  - `note`: `OBSERVATIONS`.
- Produces in the client: frozen dataclasses `RunSummary`, `PersonaLine`, `FindingView`, `GroupView`, and `RunPage(run, testers, done, groups, ungrouped, note)`, with `async def run_page(self, by: int, run_id: str) -> RunPage`.

- [ ] **Step 1: Write the failing tests.**
  - In `tests/test_run_page.py`: `test_every_persona_s_locale_has_a_language_name` loads every persona and asserts `describe` never contains its locale tag. `test_describe_leaves_out_ordinary_text_size` builds a laptop persona at 1.0 in `ar-EG`, light, and expects exactly `"Laptop (Chrome), Arabic, light"`. `test_describe_gives_a_larger_text_size` builds an iPhone SE persona at 2.0 in `fr-FR`, dark, and expects `"iPhone SE, French, 200% text, dark"`.
  - `test_groups_come_most_severe_first`: groups made in the order minor, blocker, cosmetic, major come back as blocker, major, minor, cosmetic.
  - `test_a_tester_s_step_and_findings_are_counted_while_it_runs`: a running `RunPersona` with steps numbered 1 to 14 and three findings gives `step == 14` and `findings == 3`.
  - `test_a_removed_persona_is_described_by_its_id`.
  - `test_findings_without_a_group_are_listed_apart`: a run with `merge_status="skipped"`.
  - `test_a_quick_run_has_no_testers`, and `test_a_queued_run_gives_its_place` through the socket.
  - Through the socket: `test_run_page_is_no_such_run_for_a_run_the_person_cannot_see`, and `test_may_stop_is_true_only_for_the_starter_or_an_admin_while_the_run_is_not_over`.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** Read the run's rows in one `sync_to_async` call.
- [ ] **Step 4: Run** `uv run pytest -q -p no:cacheprovider tests/test_run_page.py tests/test_orchestrator_protocol.py` and `uv run mypy`.
- [ ] **Step 5: Commit** "Give the web process a run's page".

### Task 4: Screenshots through the orchestrator

**Files:**
- Modify: `footfall/orchestrator/server.py` (`screenshot` op, its path validator, `WEB_OPERATIONS`)
- Modify: `footfall/orchestrator/run_page.py` (`screenshot_of`)
- Modify: `footfall/orchestrator/client.py` (`screenshot`)
- Test: `tests/test_run_page.py`, `tests/test_orchestrator_protocol.py`

**Interfaces:**
- Consumes: Task 2's `viewer` and `visible_run`.
- Produces:
  - `MOST_SCREENSHOT: Final = 4 * 1024**2`.
  - `screenshot_of(run: Run, path: str, results: Path) -> bytes` is synchronous and raises `NoSuchScreenshot` unless every one of these holds:
    - `path` is one of the run's findings' `screenshots`;
    - `results / run.id / path`, resolved, is inside `(results / run.id).resolve()`;
    - no component under the run's folder is a symlink;
    - it is a regular file of at most `MOST_SCREENSHOT` bytes.
  - The op `screenshot {by, run_id, path}` takes a `path` of at most 255 characters matching `[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*\.jpg`. It returns `{"jpeg": base64}`. `NoSuchScreenshot` answers `NO_SUCH_SCREENSHOT`. The results folder is the one the orchestrator already writes into.
  - In the client, `async def screenshot(self, by: int, run_id: str, path: str) -> bytes`.

- [ ] **Step 1: Write the failing tests.** Make a results folder in `tmp_path` holding `walker/screenshots/03.jpg` (bytes that cannot be a default, such as `b"\xff\xd8shop-03"`) and a finding that lists it.
  - `test_a_finding_s_screenshot_comes_back_whole`.
  - `test_a_path_no_finding_lists_is_refused`, even when the file exists.
  - `test_paths_that_leave_the_run_s_folder_are_refused`, parametrised over `../other/x.jpg`, `/etc/x.jpg`, and `walker/../../x.jpg`. Each is listed in a finding to prove the containment check, and not the list, refuses it.
  - `test_a_symlinked_screenshot_is_refused`, with `walker/screenshots/04.jpg` a symlink to a file outside, listed in a finding.
  - `test_a_screenshot_over_the_limit_is_refused`.
  - Through the socket: `test_a_screenshot_of_a_run_the_person_cannot_see_is_no_such_run`, and `test_a_path_that_is_not_a_jpg_fails_the_field_rule`.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q -p no:cacheprovider tests/test_run_page.py tests/test_orchestrator_protocol.py` and `uv run mypy`.
- [ ] **Step 5: Commit** "Send a finding's screenshot to the person who may see it".

### Task 5: The Runs page and its form

**Files:**
- Create: `footfall/web/runs.py`
- Create: `footfall/web/templates/footfall/runs.html`
- Modify: `footfall/web/urls.py`, `footfall/web/orchestrator.py` (the Protocol gains `runs_for`, `start_from_github`, `run_page`, `stop`, `screenshot`)
- Modify: `footfall/web/templates/footfall/home.html` (a link to `/runs`)
- Modify: `footfall/web/static/footfall.css` (`main.wide` at 60rem, and `select`, `textarea`, `details`, `img.thumb`)
- Modify: `tests/web_fakes.py` (`FakeOrchestrator` gains the five methods, with `runs`, `pages`, `screenshots`, and `started` fields)
- Test: `tests/test_web_runs.py`

**Interfaces:**
- Consumes: Task 2's `RunListing` and `runs_for`, and 6a's `start_from_github(by=, repository=, ref=, mode=, brief=, focus=)` returning `Started(run_id, place)`.
- Produces: the view `runs_page(request)` at `runs`. GET renders the list and the form. POST starts a run and redirects to `/runs/{run_id}`. On `OrchestratorRefused` it renders the form again with status 400, `message=str(refusal)`, and the typed values.

The page's copy:
- `<h1>Runs</h1>`.
- The form, under `<h2>Start a run</h2>`:
  - "Repository" is a `select` of `person.repositories`.
  - "Branch, tag, or commit" is a text field, with the hint "Leave it empty for the default branch."
  - "Mode" offers two radios. "Quick" is checked unless the person typed otherwise. "Full" is the other.
  - "Brief" is a text field holding `default`, with the hint "The name of a brief in the repository's briefs folder."
  - "Focus (optional)" is a text field.
  - The button says "Start the run".
  - An empty focus goes as `None`.
  - Check what quick and full do in `docs/design.md`, and give each radio a hint of one short sentence saying so.
- With no repositories, the page shows "Footfall's GitHub App cannot read any of your repositories yet." instead of the form.
- The list sits under `<h2>Recent runs</h2>`. It is a table with the columns "Run", "Repository", "State", "Started by", and "Started". Each row links to `/runs/{id}`. A run of GitHub shows `{repository} at {sha7}`. A local run shows `{app_name}, from a local folder`. Times show as `9 Dec 2026, 15:02 UTC`. With no runs the page shows "No runs yet."

- [ ] **Step 1: Write the failing tests**, with `test_web.py`'s fixtures and `sign_in`:
  - `test_the_runs_page_needs_sign_in`: a redirect to `/signin`.
  - `test_the_runs_page_lists_the_person_s_runs`: the fake's `runs_for` was called with `by=OCTOCAT`, and the page shows `Negroni-Venture-Studios/snug at 3f2a9c1` linked to `/runs/r_...`.
  - `test_starting_a_run_redirects_to_its_page`: POST with CSRF enforced, the repository, `ref="trunk"`, `mode="full"`, `brief="checkout"`, and `focus=""`. The fake recorded those values with `focus=None` and `by=OCTOCAT`, and the response redirects to `/runs/{run_id}`.
  - `test_a_refused_start_shows_why_and_keeps_what_was_typed`: the refusal `NO_SUCH_REF`'s text is shown with status 400, `trunk` and `checkout` are still in the fields, and `full` is checked.
  - `test_a_person_who_reads_no_repositories_sees_no_form`.
  - `test_the_runs_page_is_not_cached`.
  - `test_the_home_page_links_to_runs`.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q -p no:cacheprovider tests/test_web_runs.py tests/test_web.py tests/test_web_admin.py`.
- [ ] **Step 5: Commit** "Start a run and list runs on the Runs page".

### Task 6: A run's page, its stop button, and its screenshots

**Files:**
- Modify: `footfall/web/runs.py` (`run_view`, `stop_view`, `screenshot_view`)
- Create: `footfall/web/templates/footfall/run.html`, `footfall/web/templates/footfall/no_such_run.html`
- Modify: `footfall/web/urls.py`
- Modify: `docs/architecture.md`, `docs/security.md`, `docs/design.md` where it lists the pages or the web operations, `CHANGELOG.md`, `AGENTS.md` line 10, `README.md` line 33, and the spec's "The pull requests" item 6
- Test: `tests/test_web_runs.py`

**Interfaces:**
- Consumes: Task 3's `RunPage` and Task 4's `screenshot`.
- Produces these routes, each validating `run_id` against `r_[a-z2-7]{26}`, or whatever pattern `new_run_id` makes:
  - `runs/<run_id>` (GET);
  - `runs/<run_id>/stop` (POST only, which redirects to `/runs/<run_id>`);
  - `runs/<run_id>/screenshots/<path:path>` (GET). It answers `image/jpeg` with `Cache-Control: private, no-store` and `X-Content-Type-Options: nosniff`.
- `NO_SUCH_RUN` and `NO_SUCH_SCREENSHOT` render `no_such_run.html` with status 404. A stop refused with `NOT_YOURS` renders the run's page with the message and status 403.

The page's copy, following the spec's sketch:
- `<h1>`: `{repository} at {sha7} ({ref})`. A bare commit, whose `ref` is `""`, drops the brackets. A local run shows `{app_name}, from a local folder`.
- "Started by {login} at 15:02 UTC on 9 December 2026." A run with no starter gives "Started from the command line at …".
- One state sentence, then the spend:
  - queued: "Waiting in the queue, number {place}."
  - preparing: "Preparing."
  - checking: "Running the scripted checks."
  - running: "Running, {done} of {total} testers done."
  - merging: "Merging the findings."
  - finished: "Finished."
  - failed: "Failed: {reason}"
  - cancelled: "Stopped."
  - Then " ${cost:.2f} so far." while the run is not over, and " ${cost:.2f} spent." once it is.
- `<h2>Testers</h2>`, shown only when there are testers. Each tester is one line: `{description}: {status}`, then `, step {step}` while it runs, then `, {n} findings` (or `, 1 finding`) when there are any.
- `<h2>Findings, most severe first</h2>`, then the `note` in a `<p class="source">`. Each group shows:
  - its severity, capitalised;
  - its title;
  - its pages, joined by ", ";
  - "Seen by {n} testers" (or "Seen by 1 tester");
  - the screenshots as `<a href="…/screenshots/{path}"><img class="thumb" src="…/screenshots/{path}" alt="Screenshot from {tester}" loading="lazy" width="96"></a>`.

  Then a `details` whose summary is "What each tester saw". Inside, each finding gives the tester, "Steps" as an `ol`, then "Expected", and then "Actual".
- The ungrouped findings follow under `<h2>Findings not grouped</h2>` in the same shape.
- With none, the page shows "No findings yet."
- When `may_stop` is true, a POST form says "Stop the run".
- A link "All runs" goes to `/runs`.

- [ ] **Step 1: Write the failing tests:**
  - `test_a_run_s_page_shows_its_top_line_testers_and_findings`, using the fake's `pages` entry.
  - `test_tester_text_is_escaped`: the title `<script>alert(1)</script>` and an actual result `<img src=x onerror=alert(1)>` appear escaped, and no `<script>` tag is in the response.
  - `test_the_findings_carry_the_observations_label`.
  - `test_the_stop_button_shows_only_when_the_person_may_stop`.
  - `test_stopping_posts_to_the_orchestrator_and_comes_back`: CSRF enforced, the fake's `stop` got `by` and `run_id`, and the response redirects to the run.
  - `test_a_stop_refused_as_not_yours_shows_why`: status 403.
  - `test_no_such_run_is_a_404` for both the page and a screenshot.
  - `test_a_bad_run_id_is_a_404_without_asking_the_orchestrator`: `/runs/..%2f..` and `/runs/R_UPPER` make no call.
  - `test_a_screenshot_is_served_as_a_jpeg_and_not_cached`: the body is the fake's bytes.
  - `test_a_queued_run_a_quick_run_and_an_ungrouped_run_render`, parametrised.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement the views and template.**
- [ ] **Step 4: Update the docs.**
  - `docs/security.md` and `docs/architecture.md`: the web process's operations (now `start_from_github`, `runs_for`, `run_page`, `stop`, `screenshot`, and the account and Settings ones, with the count corrected), the rule on who sees and stops a run, screenshots through the orchestrator while run folders stay 0700, and the disk check.
  - CHANGELOG `[Unreleased]`: one line each for the Runs page, a run's page with its stop button, and the disk check.
  - AGENTS.md line 10 and README.md line 33 say where phase 3 stands.
  - The spec's item 6 becomes "in three pull requests". The second adds the start form, the runs list, and the run's page. The third adds the hosts each run reached. "Phase 3 lands in ten pull requests." The trial sentence becomes "The first two for runs from GitHub are tried together after the second."
- [ ] **Step 5: Run** `uv run pytest -q -p no:cacheprovider tests/test_web_runs.py tests/test_web.py tests/test_doc_links.py`, `uv run mypy`, and `uv run ruff check .`.
- [ ] **Step 6: Commit** "Show a run's page with its findings and a stop button".
