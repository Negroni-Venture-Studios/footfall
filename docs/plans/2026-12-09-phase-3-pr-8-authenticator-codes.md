# Authenticator codes implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Footfall signs in to an app that asks for a code from an authenticator app after the password, by typing the code itself.

**Architecture:** The manifest's `[login]` section gains `code_label` and `code_submit`. For such an app the orchestrator makes a throwaway authenticator secret for each run and passes it to the seed step only, as `FOOTFALL_TOTP_SECRET`. A new module `footfall/totp.py` works out each code by RFC 6238. `browsers.sign_in` takes a function that gives it the current code. The browsers only ever see codes. The scripted checks sign in once on their copy and give every device's context that session. The demo app gains an optional code step so that the whole path is tested end to end.

**Tech stack:** Python 3.12, the standard library's `hmac`, `hashlib`, `base64`, and `secrets`, Playwright, pytest.

**Spec:** [docs/specs/2026-12-07-phase-3-droplet-design.md](../specs/2026-12-07-phase-3-droplet-design.md), section "Typing authenticator codes", and pull request 8 under "The pull requests".

## Global constraints

- Codes follow RFC 6238 with SHA-1, six digits, and 30 seconds.
- The secret is 20 random bytes in base32, with no padding: 32 characters.
- The seed step gets it in its environment as `FOOTFALL_TOTP_SECRET`. No other container gets it.
- With fewer than 5 seconds of a code's 30 left, Footfall waits for the next code.
- `login.code_label` is the label of the field for the code. `login.code_submit` is the text of the button that sends it. Footfall presses `login.submit` unless it is set.
- A persona whose brief starts signed out cannot work out a code. Footfall refuses such a run before it is queued.
- For an app with a code the scripted checks sign in once on their copy and give each device's browser context that session.
- As with the password, Footfall removes the secret from everything it keeps and prints.
- AGENTS.md's third and seventh rules take the spec's wording exactly.
- The codes need only the standard library. No dependency is added.
- Never log the secret, a code, or the password. No test reaches the internet.
- Run everything with `uv run`. Run only the focused tests locally; CI runs the full suite.
- Documentation, interface text, and commit messages are in British English, in sentence case, and free of em and en dashes. They are written with the writing-voice skill and checked with its `voice_audit.py`.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.

## Decisions the spec leaves open

These are rulings made while planning. Each says what it costs if it is wrong.

1. **The run keeps the secret beside the account.** `_App` and `_Run` gain `totp_secret: str | None`. The account stays `tuple[str, str] | None`. The tester and its tests are then untouched. Wrong, it costs a later refactor to one type.
2. **`code_submit` is resolved when the manifest is read.** `LoginSection.code_submit` is `login.submit` when only `code_label` is set. It is `None` when `code_label` is not. A `code_submit` without a `code_label` is refused. Wrong, a manifest author meets an error a silent default would have hidden.
3. **Only a brief that says `start: signed-out` is refused.** A brief with no `start` already starts signed in when the manifest has `[login]`.
4. **After the password Footfall waits for the code field, not for a new page.** An app that shows the field on the same page then works too. After the code the sign-in has failed if the page is still at the address where the code was typed. Wrong, an app that shows a fresh code form at the same address on success fails to sign in.
5. **One marker for both secrets.** The runner writes `[redacted]` and the orchestrator `[password]`, as now. Wrong, a reader of a redacted log sees `[password]` where the secret was.
6. **The tester still gets the username and password,** with one more line. It says that the app then asks for a code the tester cannot get. Once the tester signs out it cannot sign in again. Without it a tester that signs out reports a sign-in it could never finish.
7. **The scripted checks share a session only when the app asks for a code.** Apps without one keep a sign-in for each persona's checks. When the one sign-in fails, every persona's checks get the "Signing in failed" finding and load no pages.
8. **The demo app gains an optional code step.** It asks for a code only when its seed step got `FOOTFALL_TOTP_SECRET`. Its manifest keeps no `code_label`. Its behaviour and planted bugs stay as they are. Tests, and a trial repository, turn codes on by adding `code_label` and `code_submit`. It accepts the current code and the one before. It accepts each only once.
9. **Native execution.** The seven tasks share interfaces in a straight line. One implementer with a fresh review of the whole branch at the end costs least.

## Review focus

1. **A code form at the sign-in page's own address.** The sign-in must not be judged by whether the page left `login.page`. Task 4's in-place test pins it.
2. **A code typed in the last seconds of its 30.** The wait comes from the step number, never from a second clock reading. Task 1 pins it.
3. **Two devices' checks on the one copy.** The demo app refuses a code twice. A second sign-in on the checks' copy then fails. Task 6 pins it.
4. **A seed that prints the secret in lower case, or inside an `otpauth://` URI.** The orchestrator's redaction ignores case. Task 3 pins it.
5. **A wrong password on an app with codes.** The code field never appears. The error names the field and never the password. Task 4 pins it.

---

### Task 1: Working out codes

**Files:**
- Create: `footfall/totp.py`
- Test: `tests/test_totp.py`

**Interfaces:**
- Produces:
  - `PERIOD: Final = 30`, `DIGITS: Final = 6`, `SECRET_BYTES: Final = 20`, `MIN_LEFT: Final = 5`
  - `new_secret() -> str`: 20 bytes from `secrets.token_bytes`, base32, no padding.
  - `code(secret: str, at: float) -> str`: the code for Unix time `at`.
  - `async fresh_code(secret: str, *, clock: Callable[[], float] = time.time, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> str`: the current code, after waiting for the next one when fewer than `MIN_LEFT` seconds are left.

- [ ] **Step 1: Write the failing tests**

```python
RFC = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # base32 of RFC 6238's SHA-1 seed "12345678901234567890"

@pytest.mark.parametrize(("at", "expected"), [
    (59, "287082"), (1111111109, "081804"), (1111111111, "050471"),
    (1234567890, "005924"), (2000000000, "279037"), (20000000000, "353130"),
])
def test_codes_match_rfc_6238(at: int, expected: str) -> None:
    assert code(RFC, at) == expected

def test_a_new_secret_is_twenty_random_bytes_in_base32() -> None:
    first, second = new_secret(), new_secret()
    assert len(first) == 32 and "=" not in first
    assert len(base64.b32decode(first)) == 20
    assert first != second

async def test_a_code_with_five_seconds_left_is_typed_at_once() -> None:
    slept: list[float] = []
    assert await fresh_code(RFC, clock=lambda: 25.0, sleep=record(slept)) == code(RFC, 0)
    assert slept == []

async def test_a_code_with_under_five_seconds_left_waits_for_the_next() -> None:
    slept: list[float] = []
    assert await fresh_code(RFC, clock=lambda: 25.5, sleep=record(slept)) == "287082"
    assert slept == [pytest.approx(4.5)]

async def test_the_next_code_is_counted_from_the_step_not_from_the_clock() -> None:
    readings = iter([25.5, 29.999])  # a sleep that returns a moment early
    assert await fresh_code(RFC, clock=lambda: next(readings), sleep=record([])) == "287082"
```

`record(slept)` is a test helper: an async function that appends its argument to `slept`.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_totp.py -q`
Expected: FAIL at collection, `footfall.totp` does not exist.

- [ ] **Step 3: Write `footfall/totp.py`**

HOTP by RFC 4226: HMAC-SHA1 of the step as an 8-byte big-endian counter, dynamic truncation, modulo 10^6, padded to six digits. `fresh_code` reads the clock once, takes the step `int(at // PERIOD)`, and when `PERIOD - at % PERIOD < MIN_LEFT` sleeps for that remainder and uses the step plus one. The module docstring says that a code is never logged.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_totp.py -q`
Expected: 10 passed.

- [ ] **Step 5: Commit**: "Work out authenticator codes by RFC 6238"

---

### Task 2: The manifest's code fields

**Files:**
- Modify: `footfall/manifest.py` (`LoginSection`, `_login_section`, `parse_brief`)
- Modify: `docs/manifest.md` (the `[login]` section and the brief's `start` row)
- Test: `tests/test_manifest.py`

**Interfaces:**
- Produces: `LoginSection.code_label: str | None = None` and `LoginSection.code_submit: str | None = None`. `code_submit` is never `None` when `code_label` is set. Ruling 2 says why.

- [ ] **Step 1: Write the failing tests**, with the file's own helpers for writing a manifest and a brief:
  - `test_login_reads_the_code_field_and_its_button`: `code_label = "Authenticator code"`, `code_submit = "Verify"` give `login.code_label == "Authenticator code"` and `login.code_submit == "Verify"`.
  - `test_the_code_button_is_the_sign_in_button_unless_set`: `code_label` alone gives `login.code_submit == login.submit`.
  - `test_a_login_without_a_code_has_no_code_field`: both are `None`.
  - `test_a_code_button_without_a_code_field_is_refused`: `ManifestError`, and its message holds `code_submit` and `code_label`.
  - `test_a_code_label_longer_than_a_label_may_be_is_refused`: a label of `MAX_LABEL_LENGTH + 1` characters.
  - `test_a_brief_cannot_start_signed_out_when_the_app_asks_for_a_code`: `ManifestError` holding `'signed-out' cannot be used when footfall.toml sets login.code_label because a tester cannot work out the codes`.
  - `test_a_brief_starts_signed_in_by_default_when_the_app_asks_for_a_code`.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_manifest.py -q -k "code"`
Expected: FAIL, `LoginSection` has no `code_label`.

- [ ] **Step 3: Read the fields** in `_login_section` with `reader.text(..., limit=MAX_LABEL_LENGTH)`. Refuse `code_submit` without `code_label` through `reader.problem`. Refuse an explicit `signed-out` in `parse_brief` when `manifest.login.code_label` is set. `parse_brief` serves both the local path and the path from GitHub. Both then refuse the run before it is queued.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_manifest.py tests/test_from_github.py -q`
Expected: all pass.

- [ ] **Step 5: Document the fields** in `docs/manifest.md`. The two fields go in the `[login]` example and table. One new paragraph says what Footfall does with them. That paragraph covers the secret, `FOOTFALL_TOTP_SECRET`, the code typed after the password, and the wait near the end of a code's 30 seconds. The brief's table says that `signed-out` is refused for an app with `code_label`. Run `voice_audit.py --register docs` on the new lines.

- [ ] **Step 6: Commit**: "Read the code field and its button from the manifest"

---

### Task 3: The seed step's secret

**Files:**
- Modify: `footfall/orchestrator/run.py` (`_App`, `_load`, `_Run.__init__`, `prepare`)
- Modify: `footfall/runner/spec.py` (`_ALLOWED_ENV`)
- Modify: `footfall/runner/service.py` (`_SEED_ENV`, the `secrets` tuple in `prepare`)
- Modify: `AGENTS.md` (rules 3 and 7), `docs/security.md` (lines on the password: 19, 53, the table rows for the orchestrator, the seed, and the browsers, and the redaction paragraph)
- Modify: `tests/isolation/test_seed_password.py`, `tests/isolation/test_app_container.py`, `.github/workflows/isolation.yml`
- Test: `tests/test_runner_spec.py`, `tests/test_runner_service.py`, `tests/test_orchestrator_run.py`

**Interfaces:**
- Consumes: `totp.new_secret()` (Task 1), `LoginSection.code_label` (Task 2).
- Produces: `_App.totp_secret: str | None` and `_Run.totp_secret: str | None`; `_Run.redact` holds the secret beside the password. A helper `with_codes(folder: Path) -> Path` in `tests/test_orchestrator_run.py` adds `code_label = "Authenticator code"` and `code_submit = "Verify"` to a copied demo app's `[login]`.

- [ ] **Step 1: Write the failing tests**
  - `test_runner_spec.py`: add `FOOTFALL_TOTP_SECRET` to `test_env_allowed_keys_are_passed_through`'s keys.
  - `test_runner_service.py`: `test_a_seed_may_have_the_authenticator_secret`, beside `test_bad_seed_env_refused`. `test_a_seed_log_that_shows_the_authenticator_secret_has_it_redacted`, built like `test_logs_returns_the_copy_tail_with_the_password_redacted`.
  - `test_orchestrator_run.py`: `test_an_app_that_asks_for_a_code_gives_its_seed_a_secret`. With `with_codes` `local_runner.envs[0]["FOOTFALL_TOTP_SECRET"]` decodes from base32 to 20 bytes. Without it the key is absent. The secret is in neither `everything_written(out)`, `everything_written(results)`, nor stdout.
  - `test_the_authenticator_secret_is_never_in_the_database`, built like `test_the_password_is_never_in_the_database`.
  - `test_a_runner_error_never_shows_the_secret_in_any_case`, built like `test_a_runner_errors_message_never_rebuilds_the_password`. The message holds `otpauth://totp/x?secret=` and the secret in lower case. The saved reason holds `[password]` and not the secret.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_runner_spec.py tests/test_runner_service.py tests/test_orchestrator_run.py -q -k "secret or allowed_keys"`
Expected: FAIL on the env key and the missing secret.

- [ ] **Step 3: Make the secret and pass it to the seed.** `_load` calls `new_secret()` when `manifest.login` has a `code_label`. `prepare` adds `FOOTFALL_TOTP_SECRET` to the seed's env. Both allow-lists take the key. The runner's `secrets` tuple and the orchestrator's `redact` set take its value.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_runner_spec.py tests/test_runner_service.py tests/test_orchestrator_run.py -q`
Expected: all pass.

- [ ] **Step 5: Extend the isolation checks.** The leaky seed adds `code_label = "Authenticator code"` to the copied manifest and prints `FOOTFALL-TOTP:%s` with `$FOOTFALL_TOTP_SECRET` beside `FOOTFALL-PW:`. The test checks both labels show only a marker. The workflow's log check and its `sed` cover `FOOTFALL-(PW|TOTP):`. `test_the_environment_holds_no_secret` forbids `FOOTFALL_TOTP_SECRET` in an app container. These run only in the isolation workflow.

- [ ] **Step 6: Change the rules and the security doc.** AGENTS.md's rules 3 and 7 take the spec's wording exactly. `docs/security.md` says the seed step gets the secret too. It says that the browsers see only codes. It says that the secret is removed wherever the password is.

- [ ] **Step 7: Commit**: "Give the seed step an authenticator secret for the run"

---

### Task 4: Typing the code

**Files:**
- Modify: `footfall/browsers.py` (`sign_in`)
- Test: `tests/test_browsers.py`

**Interfaces:**
- Consumes: `LoginSection.code_label`, `LoginSection.code_submit` (Task 2).
- Produces: `async sign_in(page, login, username, password, app_origin, *, code: Callable[[], Awaitable[str]] | None = None) -> None`. Raises `ValueError` when `login.code_label` is set and `code` is `None`.

- [ ] **Step 1: Write the failing tests.** Use `CODE_LOGIN`, which is `LOGIN` with `code_label="Authenticator code"` and `code_submit="Verify"`, Add a `code_page(action)` helper with a GET form whose field `c` is labelled "Authenticator code" and whose button is "Verify". The fake `code` returns `"492039"` and counts its calls.
  - `test_sign_in_types_the_code_on_the_page_that_asks_for_it`: `/session` redirects to `/code`, `/verify` to `/home`. The page ends on `/home`. The `/verify` hit's query is `{"c": ["492039"]}`. `code` was called once.
  - `test_sign_in_types_the_code_when_the_field_appears_in_place`: `/login`'s button is `type="button"` and a script shows the code form on the same page. It still ends on `/home`.
  - `test_a_code_the_app_refuses_fails_the_sign_in`: `/verify` redirects to `/code`. `SignInError` holds `still asked for a code after pressing "Verify"`. It holds neither the password nor `492039`.
  - `test_a_wrong_password_fails_at_the_code_field`: `/session` redirects to `/login`. With `SIGN_IN_TIMEOUT` at 0.5 `SignInError` holds `could not find the field labelled "Authenticator code"` and not the password.
  - `test_a_code_page_off_the_app_is_never_given_a_code`: `/session` redirects to another origin. `SignInError` says the app was left. `code` was never called.
  - `test_sign_in_needs_a_code_when_the_app_asks_for_one`: `code=None` raises `ValueError`.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_browsers.py -q -k "code"`
Expected: FAIL, `sign_in` takes no `code`.

- [ ] **Step 3: Add the code step,** as ruling 4 says. When `login.code_label` is set, the password's button is pressed without waiting for a new page. The code field and the code button are then found with `_on_app`, as the other elements are. `code()` is awaited only once both are found and the page is still on the app. The field is filled. The button is pressed inside `expect_navigation`. The "still on `login.page`" check applies only when there is no code. With a code the sign-in fails if pressing the button left the app or left the page at the address where the code was typed. Each new step names itself in `step`. A Playwright error then says which step failed and nothing else.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_browsers.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**: "Type the authenticator code after the password"

---

### Task 5: An optional code step in the demo app

**Files:**
- Modify: `demo-app/serve.py`, `demo-app/seed.py`, `demo-app/README.md`
- Create: `demo-app/templates/code.html`
- Test: `tests/test_demo_app.py`

**Interfaces:**
- Consumes: nothing from Footfall at run time. The tests use `footfall.totp.code` to work out the codes the demo app must accept.
- Produces: with a secret seeded, `POST /login` with the right password leads to `/login/code`. That page has a field labelled "Authenticator code" and a button "Verify". Later tasks rely on these two names.

- [ ] **Step 1: Write the failing tests**
  - `test_the_seed_keeps_an_authenticator_secret_when_given_one` and `test_without_a_secret_the_seed_keeps_none`.
  - `test_with_a_secret_the_password_leads_to_the_code_page`: 303 to `/login/code`, with no session cookie yet.
  - `test_the_right_code_signs_in`: a POST of `code(secret, time.time())` to `/login/code` leads to `/`. `/` then lists the tasks.
  - `test_a_code_is_accepted_once`: the same code after a second password answers 401 on `/login/code`.
  - `test_a_wrong_code_is_refused_on_the_code_page`: 401, and the page shows the field again.
  - `test_the_code_page_without_a_password_first_leads_to_sign_in`.
  - The existing tests show that without a secret the demo app behaves as before.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_demo_app.py -q`
Expected: the new tests FAIL.

- [ ] **Step 3: Build the step,** as ruling 8 says. New tables are made with `create table if not exists`. An existing database then keeps working. `codes` holds a user's secret and the last step accepted. `pending` holds a hashed token, the user, and an expiry of 5 minutes. A right password for a user with a secret sets the cookie `tt_pending` and leads to `/login/code`. A right code there starts the session through a helper that `_login` uses too. The demo app works out codes with its own function by RFC 6238, using the standard library. It accepts the current step and the one before. It accepts each only once. The seed stores `FOOTFALL_TOTP_SECRET` when it is set and removes the user's row when it is not. The README gains one paragraph on how to switch the code step on with `code_label`. `BUGS.md` and the planted bugs stay as they are.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_demo_app.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**: "Let the demo app ask for an authenticator code"

---

### Task 6: Signing in with codes in a run

**Files:**
- Modify: `footfall/orchestrator/run.py` (`sign_in_to`, `open_guarded`, `checks`, `check`, the call to `run_persona`)
- Modify: `footfall/browsers.py` (`open_context` gains `storage_state`)
- Modify: `footfall/tester/loop.py` (`ACCOUNT_CODE`, `run_persona` and the tester take `asks_for_code`)
- Test: `tests/test_orchestrator_run.py`, `tests/test_loop.py`

**Interfaces:**
- Consumes: `fresh_code` (Task 1), `sign_in(..., code=...)` (Task 4), `_Run.totp_secret` and `with_codes` (Task 3), the demo app's code step (Task 5).
- Produces:
  - `open_context(browser, persona, device, descriptors, app_origin, proxy_url, *, storage_state: StorageState | None = None)`, with `StorageState` from `playwright.async_api`.
  - `run_persona(..., asks_for_code: bool = False)`.
  - `ACCOUNT_CODE: Final = "After the password the app asks for a code from an authenticator app. Footfall types it when it signs you in. You cannot get a code yourself, so once you sign out you cannot sign in again."`

- [ ] **Step 1: Write the failing tests**
  - `test_loop.py`: `test_the_tester_is_told_when_the_app_asks_for_a_code`. With `asks_for_code=True` the first message holds `ACCOUNT_CODE` after the account. Without it the line is absent.
  - `test_orchestrator_run.py`, all with `with_codes(demo_folder)`:
    - `test_a_persona_signs_in_with_a_code_when_the_app_asks_for_one`: built like `test_footfall_signs_the_persona_in_when_the_brief_starts_signed_in`, with the same assertions, and the secret on none of the outputs.
    - `test_the_scripted_checks_sign_in_once_when_the_app_asks_for_a_code`: a full run of `CHROMIUM_PERSONAS`. `run.sign_in` is wrapped to count its calls by origin, and `check_pages` is counted. The checks' copy is signed in to once. `check_pages` runs once for each persona. No finding is titled "Signing in failed". The demo app refuses a code twice. A second sign-in on that copy would have failed.
    - `test_a_shared_sign_in_that_fails_stops_every_persona_s_checks`: `run.sign_in` raises `SignInError(SIGN_IN_FAILED)` for the checks' copy only. Every persona's checks give the "Signing in failed" finding, `check_pages` never runs, the personas still finish, and the run finishes.
    - `test_an_app_without_a_code_still_signs_in_each_persona_s_checks`: the existing behaviour without `with_codes`. The checks' copy is signed in to once for each persona.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_loop.py tests/test_orchestrator_run.py -q -k "code or once or shared"`
Expected: FAIL.

- [ ] **Step 3: Connect the pieces.** `sign_in_to` passes `code=functools.partial(fresh_code, self.totp_secret)` when the run has a secret. When it does, `checks` signs in once in a guarded context on the first persona's device, within `checks_limit()` seconds. It then takes the context's `storage_state()` and closes the context. Each persona's `check` opens its context with that state and does not sign in. A `SignInError` there becomes each persona's `sign_in_failed` finding, as ruling 7 says. `run_persona` gets `asks_for_code=self.totp_secret is not None`. The storage state holds the app's session cookie. It is never logged or saved.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_loop.py tests/test_orchestrator_run.py tests/test_browsers.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**: "Sign in with codes, once for the scripted checks"

---

### Task 7: The docs and the changelog

**Files:**
- Modify: `docs/architecture.md` (the account paragraph near line 79, the scripted checks near lines 179 and 192)
- Modify: `README.md` and `AGENTS.md` (where phase 3 stands)
- Modify: `CHANGELOG.md` (`[Unreleased]`, Added)

- [ ] **Step 1: Write the lines.** `docs/architecture.md` says the orchestrator makes the secret, works out each code, and types it, and that the scripted checks sign in once for an app with codes. README and AGENTS.md say that Footfall types authenticator codes and that release 0.3.0 completes phase 3. AGENTS.md also says the UI pass is merged. The changelog gets one line: "Footfall signs in to an app that asks for a code from an authenticator app after the password. The manifest's `[login]` section takes `code_label` and `code_submit`."
- [ ] **Step 2: Check them.** Run `voice_audit.py --register docs` on the changed lines and `uv run pytest tests/test_doc_links.py -q`.
- [ ] **Step 3: Run the quick pass.** `uv run ruff check . && uv run ruff format --check . && uv run mypy && SKIP=pytest uv run pre-commit run --all-files`.
- [ ] **Step 4: Commit**: "Say how Footfall signs in with authenticator codes"

After the last task a fresh reviewer on the most capable model reads the whole branch, with this plan's review focus. The pull request names the rulings above. The droplet trial needs an app with codes. A copy of the demo app with `code_label` and `code_submit` in its manifest serves.
