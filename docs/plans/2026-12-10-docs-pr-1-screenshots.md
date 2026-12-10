# Screenshots of Footfall's pages: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Draw six of Footfall's pages in light and dark, each inside a drawn 16 by 11 browser window, from a real run, with one command.

**Architecture:** The real web process serves on `127.0.0.1` with the web tests' fake orchestrator, filled from the orchestrator's own replies exported from the droplet. Playwright shoots each page and loads the shot into an HTML window. It then shoots the window with a transparent background. Two tests in the default suite check the images and the fixture.

**Tech stack:** Python 3.12, Django, Uvicorn, Playwright's async API, pytest with pytest-asyncio.

**Spec:** [docs/specs/2026-12-10-documentation-design.md](../specs/2026-12-10-documentation-design.md), the section "The first pull request: screenshots".

## Global constraints

- No new dependency of either kind.
- Each committed file under 500 KB.
- The window is 1280 by 880 CSS pixels, toolbar included, drawn at 2 device pixels for each CSS pixel. Each image is the window with the same margin on every side for its shadow.
- The address bar says `footfall.example.com`.
- Six names: `run`, `runs`, `settings`, `audit`, `signin`, `setup`. Each in `docs/images/screenshots/<name>-light.png` and `<name>-dark.png`.
- The fixture shows the repository as `Negroni-Venture-Studios/tiny-tasks` and the person as `octocat`. The fixture holds no email address, no `aallan`, and no `footfall-trial`.
- The recorded run is `r_av3t2krecs74yrh32fugudf6a3`: full, six testers, finished on 10 December 2026, $0.25.
- No test reaches the internet. Playwright aborts every request that leaves `localhost`.
- Never run `compose up`, `down`, `restart`, or `rm` on the droplet. The export only reads.
- Commit trailer: `Co-Authored-By: Claude <noreply@anthropic.invalid>`.
- British English, sentence case, no em or en dashes in anything committed.

## Review focus

1. **The session cookie is not sent.** The `__Host-` cookies are Secure. Chromium sends them over plain HTTP only to `localhost`. A page drawn signed out shows the sign-in page in place of Runs. Task 4's test checks each page's heading before it shoots.
2. **Both copies come out in one theme.** Task 3's image test checks that each light copy differs from its dark copy.
3. **A screenshot the run's page links is missing from the fixture.** The page then shows a broken image. Task 2's fixture test checks every linked path.
4. **Private data in the fixture.** Task 2's fixture test checks for email addresses, `aallan`, `footfall-trial`, and any key's last four characters other than `wxyz`.
5. **An image over 500 KB.** Task 3's image test checks the size of each.

---

### Task 1: The client's parsing as functions

**Files:**
- Modify: `footfall/orchestrator/client.py` (the bodies of `runs_for`, `kept_days`, `run_page`, `settings`, and `audit_log`)
- Test: `tests/test_orchestrator_client_parsing.py` (new)

**Interfaces:**
- Produces, all module-level in `footfall/orchestrator/client.py`: `parse_runs(data: object) -> list[RunListing]`, `parse_run_page(data: object) -> RunPage`, `parse_settings(data: object) -> SettingsView`, and `parse_audit_page(data: object) -> AuditPage`. Each takes the reply's JSON as Python objects and raises `OrchestratorError` on a garbled reply, as the methods do now. The methods call them and change nothing else.

- [ ] **Step 1: Write the failing tests.** One reply of each kind, written as a dict, parsed and compared with the dataclass built by hand. Use values that no default could produce: a run id of `r_` and 26 `q`s, a cost of `0.37`, a login of `mona`.

```python
def test_a_run_page_reply_parses_without_a_socket() -> None:
    assert parse_run_page(RUN_PAGE_REPLY) == RUN_PAGE

def test_a_garbled_run_page_reply_is_refused() -> None:
    with pytest.raises(OrchestratorError):
        parse_run_page({"run": "not an object"})
```

Add the same pair for `parse_runs`, `parse_settings`, and `parse_audit_page`.

- [ ] **Step 2: Run them and watch them fail.**
Run: `uv run pytest tests/test_orchestrator_client_parsing.py -q`
Expected: an ImportError naming `parse_run_page`.

- [ ] **Step 3: Move each method's parsing into its function.** The method `run_page`, for one, becomes one line: `return parse_run_page(await self._call("run_page", by=by, run_id=run_id))`.

- [ ] **Step 4: Run the new tests and the client's existing tests.**
Run: `uv run pytest tests/test_orchestrator_client_parsing.py tests/test_orchestrator_protocol.py tests/test_web_runs.py tests/test_web_admin.py -q`
Expected: all pass.

- [ ] **Step 5: Commit** with the message `Let the client's parsing run without a socket`.

### Task 2: The recorded run as a fixture

**Files:**
- Create: `tests/fixtures/screenshots/runs.json`, `run.json`, `audit.json`, `settings.json`, and `shots/<path>` for each kept screenshot
- Test: `tests/test_screenshot_fixture.py` (new)

**Interfaces:**
- Consumes: Task 1's four parse functions.
- Produces: `tests/screenshot_fixture.py` with `FIXTURE: Path`, `RUN_ID = "r_av3t2krecs74yrh32fugudf6a3"`, and `load() -> Recorded`, where `Recorded` is a frozen dataclass of `runs: list[RunListing]`, `page: RunPage`, `settings: SettingsView`, `audit: AuditPage`, and `shots: dict[str, bytes]` keyed by the path the page links.

- [ ] **Step 1: Write the failing tests.**

```python
def test_footfall_reads_the_fixture_as_it_reads_a_reply() -> None:
    recorded = load()
    assert recorded.page.run.id == RUN_ID
    assert recorded.page.run.mode == "full"
    assert recorded.page.run.repository == "Negroni-Venture-Studios/tiny-tasks"
    assert recorded.page.run.started_by_login == "octocat"
    assert {line.started_by_login for line in recorded.runs} == {"octocat"}
    assert {entry.login for entry in recorded.audit.entries} == {"octocat"}

def test_every_screenshot_the_run_page_links_is_in_the_fixture() -> None: ...
    # every path in every FindingView.screenshots, grouped or not, is a key of recorded.shots

def test_the_fixture_holds_nothing_private() -> None: ...
    # over every file's text: no match for r"[\w.+-]+@[\w-]+\.[\w.]+", no "aallan",
    # no "footfall-trial"; the settings key's last4 is "wxyz"

def test_settings_shows_footfalls_defaults() -> None: ...
    # no value's source is "settings", and each such value's `set` is empty

def test_the_fixture_is_small() -> None: ...
    # every file under 500 KB, all of them together under 2 MB
```

- [ ] **Step 2: Run them and watch them fail.**
Run: `uv run pytest tests/test_screenshot_fixture.py -q`
Expected: an ImportError naming `tests.screenshot_fixture`.

- [ ] **Step 3: Export the replies, read-only.** Find the person id with `gh api users/aallan --jq .id`. The web container holds the client and the orchestrator's socket. Pipe a short script to it:

```bash
ssh footfall 'docker compose --project-name footfall --project-directory /opt/footfall exec -T web python -' < export.py > export.json
```

`export.py` calls the client's `_call` with `by` set to the person id. It asks for the raw replies to `runs_for`, `run_page`, `settings`, and `audit_log`. It asks for `screenshot` with each path the run's page links. It prints one JSON object. Keep `export.py` and `export.json` in the scratchpad and out of the repository.

- [ ] **Step 4: Write the fixture from the export.** Replace the repository with `Negroni-Venture-Studios/tiny-tasks` and every login with `octocat`. Set the key's last four characters to `wxyz`. Reset each setting whose source is `settings` to what a fresh instance shows: `set` empty, `source` `default`, and `value` the default from `footfall/orchestrator/instance_settings.py`. Set the person's day ceiling back to `25.00`. Keep the run's id, times, findings, testers, and cost. If the screenshots come to more than 2 MB, drop the last findings' screenshots from the fixture and their paths from `run.json`.

- [ ] **Step 5: Write `tests/screenshot_fixture.py`** with `load()` reading each JSON file through Task 1's functions.

- [ ] **Step 6: Run the tests.**
Run: `uv run pytest tests/test_screenshot_fixture.py -q`
Expected: 5 passed.

- [ ] **Step 7: Commit** with the message `Record a run of Tiny Tasks for the screenshots`.

### Task 3: The browser window

**Files:**
- Create: `tests/browser_window.py`
- Test: `tests/test_screenshot_images.py` (new; its tests run in the default suite)

**Interfaces:**
- Produces: in `tests/browser_window.py`, the constants `WIDTH = 1280`, `HEIGHT = 880`, `TOOLBAR = 52`, `MARGIN = 40`, `SCALE = 2`, `ADDRESS = "footfall.example.com"`, `NAMES = ("run", "runs", "settings", "audit", "signin", "setup")`, `SHOTS: Path` (the folder `docs/images/screenshots`), and `window_html(shot: bytes, theme: str) -> str`. The page's viewport is `WIDTH` by `HEIGHT - TOOLBAR`.

- [ ] **Step 1: Write the failing tests.** Read each PNG's size from its header with `struct`, with no Pillow:

```python
def test_each_page_has_a_light_and_a_dark_image() -> None:
    assert sorted(p.name for p in SHOTS.glob("*.png")) == sorted(
        f"{name}-{theme}.png" for name in NAMES for theme in ("light", "dark"))

def test_each_image_is_a_16_by_11_window_in_its_margin() -> None:
    for path in SHOTS.glob("*.png"):
        width, height = png_size(path)
        assert (width - 2 * MARGIN * SCALE, height - 2 * MARGIN * SCALE) == (2560, 1760)

def test_each_light_image_differs_from_its_dark_one() -> None: ...
def test_each_image_is_under_500_kb() -> None: ...

def test_the_window_shows_the_address_and_loads_nothing() -> None:
    html = window_html(b"\x89PNG", "light")
    assert ADDRESS in html and 'data-theme="light"' in html
    assert "http://" not in html and "https://" not in html
```

- [ ] **Step 2: Run them and watch them fail.**
Run: `uv run pytest tests/test_screenshot_images.py -q`
Expected: an ImportError naming `tests.browser_window`.

- [ ] **Step 3: Write `window_html`.** One HTML document. It sets `data-theme` on `<html>` and links `footfall/web/static/footfall.css` by its path on disk, so the toolbar takes `--surface`, `--border`, `--field`, `--text-2`, and `--text-3` in the page's theme. The window has three traffic lights, back and forward buttons, the address bar, rounded corners, and a soft shadow inside the margin. The shot is an `<img>` with a `data:image/png;base64,` source, sized to the viewport. Draw the arrows with CSS or inline SVG, with nothing from a real browser.

- [ ] **Step 4: Run the window's test.**
Run: `uv run pytest tests/test_screenshot_images.py::test_the_window_shows_the_address_and_loads_nothing -q`
Expected: 1 passed. The four image tests still fail because no image exists. Task 4 makes them pass.

- [ ] **Step 5: Commit** with the message `Draw a browser window for the documentation's screenshots`.

### Task 4: Taking the screenshots

**Files:**
- Create: `tests/test_screenshots.py`
- Modify: `tests/conftest.py` (gains the web process's server fixture), `tests/test_web.py` (loses it)
- Create: `docs/images/screenshots/*.png` (12 images, written by the test)

**Interfaces:**
- Consumes: `load()` from Task 2, `window_html` and the constants from Task 3, and `sign_in` from `tests/test_web.py`.
- Produces: the fixture `web_serving(web_database: Path) -> AsyncIterator[int]` in `tests/conftest.py`. It is `serving` from `tests/test_web.py`, moved and renamed. `tests/orchestrator_fakes.py` already has a `serving`.

- [ ] **Step 1: Move `serving` to `tests/conftest.py` as `web_serving`** and update `tests/test_web.py` to match.
Run: `uv run pytest tests/test_web.py -q`
Expected: all pass, the same count as before.

- [ ] **Step 2: Write `tests/test_screenshots.py`.** The module is skipped unless `FOOTFALL_SCREENSHOTS` is set. Write its docstring the way Snug's `tests/e2e/test_screenshots.py` does: the command, what it writes, and why it is skipped. One async test:
  - Override `DOMAIN` and `ALLOWED_HOSTS` to `localhost`. Chromium then sends the `__Host-` cookies over plain HTTP.
  - Build a `FakeOrchestrator` from `load()`: `runs`, `pages[RUN_ID]`, `screenshots`, `settings_view`, `audit_pages[None]`, and `kept` from the settings' retention value. Patch `footfall.web.orchestrator.connect` to return it.
  - Sign `octocat` in with `sign_in` through a Django test `Client` with `HTTP_HOST="localhost"`.
  - Open Playwright with a 1280 by 828 viewport at a scale of 2. Send `X-Forwarded-Proto: https`. Abort every request that leaves `localhost`. Add the session cookie and the theme cookie `__Host-footfall-theme`.
  - For each name and theme go to its address and check its `<h1>`: `/runs/<RUN_ID>` shows the app's name, `/runs` shows `Runs`, `/settings` shows `Settings`, and `/audit` shows the audit log's heading. Then shoot the viewport. Set the window's HTML as the page's content at a viewport of 1360 by 960. Shoot that with `omit_background=True` to `docs/images/screenshots/<name>-<theme>.png`.
  - The `signin` page needs a context with no session cookie. The `setup` page needs the fake's `app` set back to `NO_APP` first.

- [ ] **Step 3: Draw the screenshots.**
Run: `FOOTFALL_SCREENSHOTS=1 uv run pytest tests/test_screenshots.py -q`
Expected: 1 passed. `docs/images/screenshots/` holds 12 PNG files.

- [ ] **Step 4: Look at all twelve.** Read each image. Each must show the right page, signed in where it should be, in its theme, with the window's toolbar matching. Fix and draw them again until they do.

- [ ] **Step 5: Run the image tests and the whole suite.**
Run: `uv run pytest tests/test_screenshot_images.py -q && uv run pytest -q`
Expected: 5 passed. The whole suite then passes with the screenshot test skipped.

- [ ] **Step 6: Commit** with the message `Draw six of Footfall's pages for the documentation`.

### Task 5: Instructions and the pull request

**Files:**
- Modify: `CLAUDE.md`, `AGENTS.md`

- [ ] **Step 1: CLAUDE.md** gains a line after the one for mockups: "After changing a page, draw the screenshots again with `FOOTFALL_SCREENSHOTS=1 uv run pytest tests/test_screenshots.py`. Do not edit the images in `docs/images/screenshots/` by hand."
- [ ] **Step 2: AGENTS.md's layout table** says that `tests/test_screenshots.py` draws `docs/images/screenshots/` from the recorded run in `tests/fixtures/screenshots/`.
- [ ] **Step 3: Run the checks.**
Run: `uv run pre-commit run --all-files`
Expected: every hook passes.
- [ ] **Step 4: Commit** the two files, this plan, and the spec, with the message `Say how to draw the screenshots again`.
- [ ] **Step 5: Push and open the pull request.** The PR body is in the writing voice, checked with `voice_audit.py --register github`. It shows two of the images. It ends with the Claude Code line. Turn on Auto-fix for it.
