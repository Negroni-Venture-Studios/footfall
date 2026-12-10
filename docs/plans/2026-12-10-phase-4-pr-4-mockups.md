# Mockups of phase 4's pages: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** I approve mockups of every page that phase 4 adds or changes, in light and dark at 1440 and 390 pixels, before the pages are built.

**Architecture:** `docs/design/build_mockups.py` writes the mockups as static HTML on Footfall's own stylesheet, as it does for phase 3's pages. Every signed-in page gains a Tokens tab. Four new mockups show the Tokens page, a new token shown once, the consent page, and a run awaiting approval. Settings, the Runs list, and the run's page change in place. `docs/design/render.py` draws every image again. The pages themselves are built in pull requests 5, 7, and 8.

**Tech stack:** Python 3.12, HTML, Footfall's `footfall/web/static/footfall.css`, Playwright for the images, pytest.

**Spec:** [docs/specs/2026-12-10-phase-4-agents-design.md](../specs/2026-12-10-phase-4-agents-design.md), the sections "Pages", "Agent tokens", "Signing in with OAuth", "Confirming a costly run", and pull request 4. Every page follows [the design for the pages](../specs/2026-12-09-phase-3-ui-design.md).

## Global constraints

- The rules of the design for the pages hold: British English and sentence case with no em or en dashes; no JavaScript; no `style` attribute; every page works at 390 pixels wide; tables fill the frame; forms, prose, and notices are at most 40rem wide; a form's main button is Campari and the others are outlined; stopping or dropping a run is outlined in `--danger`; ids and anything a person may copy are in Geist Mono.
- Each mockup links `../../../footfall/web/static/footfall.css` and then `mockup.css`. A new style is a new class in `footfall.css`. No existing rule changes.
- Never edit an HTML file in `docs/design/mockups/` by hand. Change `build_mockups.py` and run `python3 docs/design/build_mockups.py`.
- Never edit an image in `docs/images/mockups/` by hand. Run `uv run python docs/design/render.py`.
- Each image is at most 500 KB.
- The mockups' people, repositories, and runs are those of phase 3's mockups: `aallan`, `morgan-r`, and `Negroni-Venture-Studios/snug`. `aallan` is signed in on every page. He owns the tokens and clients shown and started the run awaiting approval, because a person sees only their own tokens and only the person who started a run may approve it.
- An agent token's value is `footfall_` and 43 characters of base64url. The mockup's value repeats one word. The secret scan then does not take it for a real token.
- The allowance starts at the instance's default of $5. It cannot go above the cap. The cap is the run ceiling until an admin sets one. A persona's cost ceiling is $1.
- The consent page shows a loopback host as "this computer".
- A run nobody approves is cancelled after a day.
- Interface copy is written with the writing-voice skill and checked with `voice_audit.py --register ui`. Commit messages are checked with `--register github`.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.

## Decisions the spec leaves open

These are rulings made while planning. Each says what it costs if it is wrong.

1. **The Tokens tab comes second,** after Runs and before the admins' Settings and Audit log. Everyone's tabs then come before the admins'.
2. **The consent page is a card of 32rem** under a header with the person's name and Sign out and no tabs, like the first-run cards. The person sees which account is signed in. Nothing else competes with the decision. Wrong, the page needs the full header in pull request 8.
3. **A token's expiry is one of four choices:** 30 days, 90 days, a year, or never. Thirty days is chosen at first.
4. **The new settings are a section of their own, "Agents",** after Spending. It holds the default allowance, the highest allowance, and the allowed clients, one host to a line.
5. **The Runs list and a run's page show who started a run and how.** The spec says both say which token or client started each run. The Started by column keeps the person's name and adds the token or client below it. A run started on the page adds nothing.
6. **Drop is outlined in `--danger`,** like Stop the run. Both cancel the run.
7. **No changelog line.** Nothing a user or operator sees changes until the pages are built.
8. **Native execution.** The six tasks share one generator and change it in a line. One implementer with a fresh review of the branch at the end costs least.

## Review focus

1. **A table at 390 pixels.** The Tokens page has two tables of seven or eight columns. Each stacks its rows on a phone as phase 3's tables do. Task 1's test checks every page's width at 390.
2. **Long values.** A token named `nightly-regression-checks-for-the-release-branch` and a list of four repositories must wrap. Task 2 puts both in the mockups. Task 1's width test covers them.
3. **The token shown once is copyable without JavaScript.** It sits in a read-only text field in Geist Mono. A person can select the whole value there. Task 2 pins it.
4. **A token value that the secret scan flags.** CI's gitleaks job fails on a value with high entropy. Task 2's test checks the value's shape and that it repeats one word.
5. **An image over 500 KB.** A long page at 390 pixels in dark is the likeliest. The existing size test covers every image. If one is over, the page gets less sample data.

---

### Task 1: The Tokens tab, and the checks every mockup gets

**Files:**
- Modify: `docs/design/build_mockups.py` (`header`, `PAGES`)
- Modify: every page mockup in `docs/design/mockups/` and its images, drawn again
- Test: `tests/test_mockups.py`

**Interfaces:**
- Produces: `header(tab: str, admin: bool = True) -> str` lists Runs and Tokens. For an admin it then lists Settings and Audit log. Tokens links `tokens.html`.

A page mockup is any mockup outside `PHASE_5` in `tests/test_mockups.py`. The two phase 5 mockups have scripts and styles of their own and are drawn only at 1044.

- [ ] **Step 1: Write the failing tests**
  - `test_every_signed_in_mockup_has_the_tokens_tab`: every page mockup except `signin.html` and `consent.html` has `<a href="tokens.html"` in its `nav.tabs`, after Runs and before Settings.
  - `test_no_mockup_has_a_script_or_a_style_attribute`: no page mockup contains `<script` or ` style="`.
  - `test_no_page_mockup_scrolls_sideways_on_a_phone`: Playwright opens each page mockup at 390 by 800 and finds `document.documentElement.scrollWidth` at most 390. It is an `async` test, like the render tests.

- [ ] **Step 2: Run them**

Run: `uv run pytest tests/test_mockups.py -q -k "tokens_tab or script or sideways"`
Expected: the Tokens tab test fails. The other two pass on phase 3's pages and hold the new ones to the same rules.

- [ ] **Step 3: Add the tab.** `header` puts Tokens after Runs.

- [ ] **Step 4: Build and draw**

Run: `python3 docs/design/build_mockups.py && uv run python docs/design/render.py`
Expected: every page mockup and its images change, by the header alone.

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_mockups.py tests/test_logo.py -q`
Expected: all pass.

- [ ] **Step 6: Commit**: "Add the Tokens tab to the page mockups"

---

### Task 2: The Tokens page

**Files:**
- Modify: `docs/design/build_mockups.py` (`tokens_page(made: bool) -> str`, `PAGES`, `main`)
- Modify: `footfall/web/static/footfall.css`, only if a new class is needed
- Create: `docs/design/mockups/tokens.html`, `tokens-made.html` and their images
- Test: `tests/test_mockups.py`

**Interfaces:**
- Consumes: `header` from Task 1, and `section`, `text_field`, and `save` as they are.
- Produces: `tokens_page(made: bool) -> str`.

The page's title is Tokens. It has three sections, in this order:

- **Agent tokens.** The lede: "An agent token lets a coding agent start and read runs as you. Footfall shows a token once, when you make it." A stacked table: Name, Can, Repositories, Allowance, Expires, Last used, and a Revoke button on each row. Three tokens, one of them named `nightly-regression-checks-for-the-release-branch`, one read-only, one limited to four repositories. Can reads "Start and read runs" or "Read runs". Repositories reads "All you can read" or the list.
- **Approved clients.** The lede: "Agents you approved when they asked to sign in, such as Claude." A stacked table: Client, Returns to, Can, Repositories, Allowance, Approved, Last used, and Revoke. Two clients: Claude, returning to `claude.ai`, and Claude Code, returning to "this computer".
- **Make a token.** A form posting to `/tokens`: Name; Can, as two radio buttons with "Start and read runs" chosen; Repositories, as "Every repository you can read" or "Only these" with a checkbox for each; Expires, a choice of ruling 3; Allowance, in dollars, empty with the placeholder `5.00` and the line "Runs estimated above this wait until you approve them. At most $10.00." The button: "Make the token".

`tokens-made.html` is the page after making a token. Above the sections a notice says "Your new token, `ci-checks`". The value sits in a read-only `mono-input` field labelled "Token". The line below says "Copy it now. Footfall keeps only a digest and cannot show it again." The new token heads the table.

- [ ] **Step 1: Write the failing tests**
  - `test_the_tokens_page_lists_tokens_and_clients_and_makes_tokens`: `tokens.html` has the three section headings, a form posting to `/tokens` with fields named `name`, `scope`, `repositories`, `expires`, and `allowance`, and a Revoke button on each of the five rows.
  - `test_a_new_token_is_shown_once_in_a_field_a_person_can_copy`: `tokens-made.html` has one `input` that is `readonly`, of class `mono-input`, whose value matches `^footfall_[A-Za-z0-9_-]{43}$`, and the line about copying it now. The value is built from one repeated word.

- [ ] **Step 2: Run them**

Run: `uv run pytest tests/test_mockups.py -q -k "tokens_page or shown_once"`
Expected: FAIL, with no `tokens.html`.

- [ ] **Step 3: Write `tokens_page`.** Add both pages to `PAGES` and `main`. Build and draw as in Task 1.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_mockups.py -q`
Expected: all pass, the width test and the size test included.

- [ ] **Step 5: Check the copy.** Take the pages' text from the two files with `html.parser` and run `voice_audit.py --register ui` on it.

- [ ] **Step 6: Commit**: "Mock up the Tokens page"

---

### Task 3: The consent page

**Files:**
- Modify: `docs/design/build_mockups.py` (`consent_page() -> str`, `PAGES`, `main`)
- Create: `docs/design/mockups/consent.html` and its images
- Test: `tests/test_mockups.py`

**Interfaces:**
- Consumes: `TILE`, `toggle`, and `FOOTER` as `signin_page` uses them.
- Produces: `consent_page() -> str`.

The header has the brand, the person's name, the theme toggle, and Sign out, with no tabs. A card of 32rem holds:

- the heading "Connect Claude to Footfall";
- "Claude will start and read runs as aallan. It returns you to `claude.ai`.";
- What it can do: the two radio buttons of the Tokens form, with "Start and read runs" chosen;
- Repositories: the two choices of the Tokens form, with every repository chosen;
- Allowance, in dollars: `5.00`, with the line "Runs estimated above this wait until you approve them. At most $10.00.";
- the buttons Approve, in Campari, and Deny, outlined.

- [ ] **Step 1: Write the failing test**: `test_the_consent_page_names_the_client_and_where_it_returns`. `consent.html` names Claude and `claude.ai`, has no `nav.tabs`, has the fields `scope`, `repositories`, and `allowance` with `5.00` filled in. Approve is `btn-primary` and Deny is another button.

- [ ] **Step 2: Run it**

Run: `uv run pytest tests/test_mockups.py -q -k consent`
Expected: FAIL.

- [ ] **Step 3: Write `consent_page`.** Add it to `PAGES` and `main`. Build and draw.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_mockups.py -q`
Expected: all pass.

- [ ] **Step 5: Check the copy** as in Task 2.

- [ ] **Step 6: Commit**: "Mock up the consent page"

---

### Task 4: A run awaiting approval, and who started each run

**Files:**
- Modify: `docs/design/build_mockups.py` (`run_page`, `RUNS`, `runs_page`, `PAGES`, `main`)
- Create: `docs/design/mockups/run-awaiting.html` and its images
- Modify: `runs.html`, `run.html`, and `run-finished.html`, with their images, built and drawn again
- Test: `tests/test_mockups.py`

**Interfaces:**
- Produces: `run_page(state: Literal["running", "finished", "awaiting"]) -> str`, in place of `run_page(finished: bool)`.

The run awaiting approval is a full run of six testers on `Negroni-Venture-Studios/snug`. Its state label is "Awaiting approval", in the warning tint. The meta line: "Started by aallan with the token `ci-checks` at 15:02 UTC on 10 December 2026." A notice of at most 40rem says:

- "Its estimate of $6.00 is above the token's allowance of $5.00. It waits until you approve it."
- "You have spent $2.40 today."
- "Footfall cancels it at 15:02 UTC on 11 December if nobody approves it."

Below the notice are the buttons "Approve the run", in Campari, and "Drop the run", outlined in `--danger`. The testers are listed as queued. There are no findings yet.

On the Runs list the Started by column adds a line below the person's name: "with `ci-checks`" for a token and "through Claude" for a client. One run in the list is awaiting approval. The running and finished run's pages say the same in their meta lines.

- [ ] **Step 1: Write the failing tests**
  - `test_a_run_awaiting_approval_offers_approve_and_drop`: `run-awaiting.html` has the state label, the estimate, the allowance, the spend today, and the time it will be cancelled. Approve the run is `btn-primary` and Drop the run is `btn-danger`.
  - `test_the_runs_list_says_how_each_run_was_started`: `runs.html` has "with" and a token's name, "through Claude", and one "Awaiting approval" label.

- [ ] **Step 2: Run them**

Run: `uv run pytest tests/test_mockups.py -q -k "awaiting or how_each_run"`
Expected: FAIL.

- [ ] **Step 3: Change `run_page` and the Runs list.** Add `run-awaiting.html` to `PAGES` and `main`. Build and draw.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_mockups.py tests/test_logo.py -q`
Expected: all pass.

- [ ] **Step 5: Check the copy** as in Task 2.

- [ ] **Step 6: Commit**: "Mock up a run awaiting approval"

---

### Task 5: The new settings

**Files:**
- Modify: `docs/design/build_mockups.py` (`settings_page`)
- Modify: `docs/design/mockups/settings.html` and its images, built and drawn again
- Test: `tests/test_mockups.py`

**Interfaces:**
- Consumes: `section`, `text_field`, and `save` as they are.

The sample run ceiling in Spending becomes `10.00`, so that the cap of $10.00 in the other mockups matches it. The section "Agents" comes after Spending, with the lede "Limits for the runs that coding agents start." Its form has:

- "Default allowance, in dollars", empty with the placeholder `5.00`: "Runs estimated above a token's or a client's allowance wait for approval. The default.";
- "Highest allowance, in dollars", empty with the placeholder `10.00`: "The default is the ceiling for a run.";
- "Allowed clients", a text area with `claude.ai` on its one line: "One host on each line. When it lists hosts, Footfall accepts only clients from them and refuses clients that register themselves. Leave it empty to allow any client.";
- Save.

- [ ] **Step 1: Write the failing test**: `test_settings_has_the_agents_section`. `settings.html` has a section with the id `agents` after `spending`, with fields named `default_allowance_usd`, `allowance_cap_usd`, and `allowed_clients`, the last a `textarea`. The field `run_ceiling_usd` holds `10.00`.

- [ ] **Step 2: Run it**

Run: `uv run pytest tests/test_mockups.py -q -k agents_section`
Expected: FAIL.

- [ ] **Step 3: Add the section.** Build and draw.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_mockups.py -q`
Expected: all pass.

- [ ] **Step 5: Check the copy** as in Task 2.

- [ ] **Step 6: Commit**: "Mock up the agents' settings"

---

### Task 6: The spec's links, and my approval

**Files:**
- Modify: `docs/specs/2026-12-10-phase-4-agents-design.md` (the section "Pages")

- [ ] **Step 1: Link the mockups.** The section "Pages" gains one sentence linking the HTML of the four new mockups and the four changed ones in `docs/design/mockups/`.
- [ ] **Step 2: Run the quick pass.** `uv run pytest tests/test_mockups.py tests/test_doc_links.py -q && uv run ruff check . && uv run ruff format --check . && uv run mypy && SKIP=pytest uv run pre-commit run --all-files`.
- [ ] **Step 3: Commit**: "Link phase 4's mockups from its design"
- [ ] **Step 4: Show me the mockups.** The pull request's description shows the 1440 light image of each new or changed page and links the rest. It is not merged until I approve the look. Each correction is a further commit, built and drawn again.

After the last task a fresh reviewer on the most capable model reads the whole branch, with this plan's review focus, before I see it. The pull request lists the rulings above.
