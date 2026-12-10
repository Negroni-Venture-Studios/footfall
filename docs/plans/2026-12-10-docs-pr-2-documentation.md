# The documentation after 0.3.0: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Footfall's documentation reads as one story, from putting Footfall on a server to working on its code, with an index in `docs/`, the screenshots from #107 in place, and charts drawn from measured runs.

**Architecture:** Markdown only, plus three hand-drawn SVG sources built by `docs/diagrams/build.py`. New tests in `tests/test_docs_story.py` pin the structure: the index, the screenshots, the measured runs, and the labels the documents quote. Each document is checked against the code at `main` by reading it beside the code.

**Tech stack:** Markdown, SVG, pytest. No new dependency.

**Spec:** [docs/specs/2026-12-10-documentation-design.md](../specs/2026-12-10-documentation-design.md), the section "The second pull request: the documentation".

The branch is `docs-story`, cut from `origin/main` once #107 has merged, in the worktree `.claude/worktrees/docs-pass`. This plan is its first commit. `tests/test_docs_story.py` imports `itertools`, `pathlib`, `re`, and `pytest`.

## Global constraints

- British English, sentence case, and no em or en dashes in any document. Ranges use "to".
- Every new or rewritten passage goes through the writing-voice skill's read-back and `voice_audit.py --register docs`. The README and `docs/README.md` also get a fresh reader.
- Each committed file stays under 500 KB.
- No new dependency of either kind.
- A diagram or chart is a source in `docs/diagrams/`, built into a light and a dark copy by `python3 docs/diagrams/build.py`, with its data in its `<title>` and `<desc>`. A diagram whose information appears nowhere else in the text gets a text version beside it.
- Charts use measured data only. Every figure comes from a phase report, the recorded run in `tests/fixtures/screenshots/`, or `demo-app/BUGS.md`.
- Every picture is a `<picture>` with the dark copy in a `<source media="(prefers-color-scheme: dark)" srcset=...>` and the light copy in the `<img src=...>`, with alt text. A caption in italics says what the picture is.
- The plans and specs stay as written. The one exception is a link to a file this plan moves.
- Edits to AGENTS.md and CLAUDE.md are the ones the spec describes, which approving it approved.
- No document names a private repository, an email address, or a secret.

## Review focus

1. **A figure copied wrongly.** A number in `measured-runs.md` or a chart that differs from the phase report, the fixture, or `BUGS.md` it came from. Task 2's test checks each chart against `measured-runs.md`. Nothing checks `measured-runs.md` against its sources, so the reviewer compares them.
2. **A label no page shows.** A button or heading quoted in `using-footfall.md` that the pages call something else. Task 4 adds a test like the deployment guide's.
3. **A light copy where the dark one belongs.** A `<picture>` with the copies swapped, or a screenshot that no document shows. Task 4's test checks each pair.
4. **Steps that no longer work.** The development stack's commands, moved from the README to CONTRIBUTING.md, or the release steps, failing for someone who follows them. Task 7 checks each command against `deploy/dev/compose.yaml` and `.github/workflows/release.yml`.
5. **A finding matched to the wrong planted bug.** The 10 December run's findings are matched against `BUGS.md` by hand. The reviewer reads the matches against `tests/fixtures/screenshots/run.json`.

---

### Task 1: What runs find and cost

**Files:**
- Create: `docs/measured-runs.md`, `tests/test_docs_story.py`
- Delete: `docs/phase-1-run.md`, `docs/phase-2-run.md`
- Modify: `README.md`, `docs/architecture.md` (each link to the old reports), `docs/plans/2026-11-24-phase-1-sandbox-and-tester.md` and `docs/plans/2026-11-27-phase-2-runs.md` (the status line's link only)

**Interfaces:**
- Produces: `tests/test_docs_story.py` with `ROOT`, `DOCS = ROOT / "docs"`, and `read(path: str) -> str`, which later tasks' tests use. `docs/measured-runs.md` with the sections `## What the runs found`, `## What they cost`, `## Memory`, and `## Time`, which Task 2's charts sit in.

- [ ] **Step 1: Write the failing tests** in `tests/test_docs_story.py`:

```python
def test_no_document_is_named_after_a_phase() -> None:
    assert not list(DOCS.glob("phase-*.md"))


def test_measured_runs_dates_each_run_and_names_the_recorded_one() -> None:
    text = read("docs/measured-runs.md")
    for day in ("27 November 2026", "2 December 2026", "10 December 2026"):
        assert day in text
    assert "r_av3t2krecs74yrh32fugudf6a3" in text
    headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
    assert headings[:4] == ["What the runs found", "What they cost", "Memory", "Time"]
```

- [ ] **Step 2: Run them.** `uv run pytest tests/test_docs_story.py -q`. Expected: both fail, on the phase files and on the missing document.

- [ ] **Step 3: Count the recorded run's findings against `demo-app/BUGS.md`.** Read each group and finding in `tests/fixtures/screenshots/run.json`. For each of the twelve bugs, write down which personas found it, or none. List the real problems no bug describes, such as due dates clipped at 200% text. Keep the working in the scratchpad.

- [ ] **Step 4: Write `docs/measured-runs.md`.** It opens with one paragraph on what the page holds: every full run measured on a droplet, three dates, four full runs. One table lists the runs: date, Footfall's commit or release, run id where there is one, personas, model, findings, planted bugs found of those planted at the time, cost, and time. Then the four sections, each across all runs:
  - **What the runs found.** The planted bugs, one row per bug and one column per run. The problems nobody planted. What the runs found in Footfall itself, from both reports.
  - **What they cost.** Each run's cost, the ceiling in force, and phase 2's notes on cost.
  - **Memory.** Phase 1's and phase 2's tables, joined by role. The 10 December run measured none.
  - **Time.** Each run's times as its report gave them. The 10 December run's time is from `created_at` to `finished_at` in the fixture, 1 min 52 s.
  Then one short section for each report's setup and its notes that do not fit a measure, such as phase 2's "Why the testers took few actions". Every figure stays as the reports gave it.

- [ ] **Step 5: Move the links.** `git rm` the two reports. Point the README's and `architecture.md`'s links at `measured-runs.md`. In the two plans, change only the link on the status line.

- [ ] **Step 6: Run the tests and the link check.** `uv run pytest tests/test_docs_story.py tests/test_doc_links.py -q`. Expected: all pass.

- [ ] **Step 7: Commit** as `Gather the measured runs into one document`.

### Task 2: Charts of what the runs found and cost

**Files:**
- Create: `docs/diagrams/cost.svg`, `docs/diagrams/bugs-found.svg`, their built copies in `docs/images/diagrams/`
- Modify: `docs/diagrams/memory.svg` and its built copies, `docs/measured-runs.md`, `tests/test_docs_story.py`

**Interfaces:**
- Consumes: Task 1's `docs/measured-runs.md`.

- [ ] **Step 1: Write the failing test.**

```python
def desc(chart: str) -> str:
    found = re.search(r"<desc[^>]*>(.*?)</desc>", read(f"docs/diagrams/{chart}.svg"), re.DOTALL)
    assert found
    return found[1]


@pytest.mark.parametrize("chart", ("cost", "bugs-found", "memory"))
def test_measured_runs_shows_each_chart(chart: str) -> None:
    text = read("docs/measured-runs.md")
    assert f"images/diagrams/{chart}-light.svg" in text
    assert f"images/diagrams/{chart}-dark.svg" in text


@pytest.mark.parametrize("chart", ("cost", "bugs-found"))
def test_every_figure_a_new_chart_gives_is_in_measured_runs(chart: str) -> None:
    text = read("docs/measured-runs.md")
    for figure in re.findall(r"\$?\d[\d,]*(?:\.\d+)?", desc(chart)):
        assert figure in text, figure


def test_the_memory_chart_gives_phase_2s_peaks() -> None:
    for peak in ("2,098", "67", "392", "113", "110", "28"):
        assert peak in desc("memory"), peak
```

The memory chart's description also gives the droplet's size and the limits. `measured-runs.md` need not repeat those, so only the new charts are held to every figure. Phase 2's peaks are those in `phase-2-run.md`'s memory table: browsers 2,098, each app copy 67, orchestrator 392, runner 113, proxy 110, and seed 28 MiB.

- [ ] **Step 2: Run them.** Expected: the chart tests fail because `cost` and `bugs-found` do not exist and `measured-runs.md` shows no chart; the memory test fails on 2,098.

- [ ] **Step 3: Draw the charts** in the manner of `memory.svg`: the same classes, axes, and labels drawn by hand.
  There are four full runs. Phase 1 ran twice, and phase 2 and 10 December ran once each. The spec's "three full runs" counts the phases; every measured run gets its bar.
  - `cost.svg`: one bar for each full run with its cost in dollars, and the cost per persona under each bar. All four ran under a $12 ceiling. The description and the text give it, but the axis does not, because a $12 line would flatten bars of $0.25 to $0.61. The 10 December run used the six personas Tiny Tasks' manifest lists, and the others used all twelve. The chart's labels say so.
  - `bugs-found.svg`: one bar for each full run, planted bugs found against those planted at the time (11 in phase 1, 12 after).
  - `memory.svg`: phase 2's peak for each container beside phase 1's second run.
  Each `<desc>` gives every figure the chart shows. Run `python3 docs/diagrams/build.py`.

- [ ] **Step 4: Show them** in `measured-runs.md`, each in its section, with a caption. `architecture.md` and `deploy-digitalocean.md` keep showing `memory.svg`. Give both the same new alt text because `test_the_guide_shows_the_memory_chart_from_the_architecture` needs the two `<picture>` blocks identical.

- [ ] **Step 5: Run the tests.** `uv run pytest tests/test_docs_story.py tests/test_diagrams.py tests/test_deploy_guide.py tests/test_doc_links.py -q`. Expected: all pass.

- [ ] **Step 6: Commit** as `Chart what each run found, cost, and used`.

### Task 3: gVisor's differences in the security document

**Files:**
- Modify: `docs/security.md`, `tests/isolation/test_proxy_live.py`, `tests/isolation/test_app_container.py`, `tests/isolation/live.py` (comments and a docstring only), `tests/test_docs_story.py`
- Delete: `docs/notes/gvisor-differences.md`

- [ ] **Step 1: Write the failing test.**

```python
def test_security_says_where_gvisor_differs_and_no_note_is_left() -> None:
    section = read("docs/security.md").split("## Where gVisor differs from Linux")[1]
    section = section.split("\n## ")[0]
    for difference in ("name service", "fork bomb", "file://", "nodev"):
        assert difference in section
    assert not (DOCS / "notes").exists()
    for path in (ROOT / "tests").rglob("*.py"):
        assert "gvisor-differences" not in path.read_text(), path.name
```

- [ ] **Step 2: Run it.** Expected: fails on the note that is still there.

- [ ] **Step 3: Fold the note in.** Each of the note's four differences becomes a short subsection of `## Where gVisor differs from Linux`, with what Footfall does about it. "Facts found on the way" goes where a reader of `security.md` needs each fact, or nowhere if `architecture.md` already holds it. `git rm -r docs/notes`. Point the four comments in `tests/isolation/` at `docs/security.md`.

- [ ] **Step 4: Run the tests.** `uv run pytest tests/test_docs_story.py tests/test_doc_links.py -q`. Expected: all pass.

- [ ] **Step 5: Commit** as `Fold the gVisor notes into the security document`.

### Task 4: Using Footfall, with its screenshots

**Files:**
- Create: `docs/using-footfall.md`
- Modify: `docs/deploy-digitalocean.md` (the first-run page's screenshot), `tests/test_docs_story.py`

**Interfaces:**
- Consumes: the twelve images in `docs/images/screenshots/` from #107, named `<name>-<theme>.png` for `run`, `runs`, `settings`, `audit`, `signin`, and `setup`.

- [ ] **Step 1: Write the failing tests.**

```python
SHOTS = ("run", "runs", "settings", "audit", "signin", "setup")
PICTURE = re.compile(
    r'<source media="\(prefers-color-scheme: dark\)" srcset="([^"]+)">\s*<img alt="([^"]+)" src="([^"]+)">'
)


def test_every_screenshot_is_shown_with_its_dark_copy_and_alt_text() -> None:
    shown = {}
    for path in [ROOT / "README.md", *DOCS.glob("*.md")]:
        for dark, alt, light in PICTURE.findall(path.read_text()):
            if "/screenshots/" in light:
                assert dark == light.replace("-light.png", "-dark.png"), path.name
                assert len(alt) > 40, path.name
                shown[light.rsplit("/", 1)[1]] = path.name
    assert {f"{name}-light.png" for name in SHOTS} <= set(shown)


def test_every_label_using_footfall_quotes_is_on_a_page() -> None:
    pages = "\n".join(p.read_text() for p in (ROOT / "footfall" / "web" / "templates").rglob("*.html"))
    labels = re.findall(r"\*\*([^*]+)\*\*", read("docs/using-footfall.md"))
    assert labels
    for label in labels:
        # The whole text of an element, as test_deploy_guide.py checks the guide's labels.
        assert re.search(rf"(?:>|%\}}){re.escape(label)}(?:<|\{{%)", pages), label
```

- [ ] **Step 2: Run them.** Expected: the first fails with no screenshot shown; the second fails on the missing document.

- [ ] **Step 3: Write `docs/using-footfall.md`.** Its first sentence says whom it serves: someone signed in to a Footfall instance. Then one section for each page: signing in, the Runs page with starting a run, a run's page with stopping it, Settings, and the audit log. Each section shows its screenshot and says what the page does and what each part means. Quote buttons and headings in bold exactly as the pages show them, and only those. Who may see which page comes from `footfall/access.py` and the views. The run page's section says how findings are grouped and that the testers' text is observations.

- [ ] **Step 4: Show the setup page's screenshot** in `deploy-digitalocean.md` at the step that opens the first-run page.

- [ ] **Step 5: Run the tests.** `uv run pytest tests/test_docs_story.py tests/test_deploy_guide.py tests/test_doc_links.py -q`. Expected: all pass.

- [ ] **Step 6: Commit** as `Say how to use Footfall's pages, with their screenshots`.

### Task 5: The parts you set up, and the guides checked against the code

**Files:**
- Create: `docs/diagrams/setup.svg` and its built copies
- Modify: `docs/deploy-digitalocean.md`, `docs/configuration.md`, `tests/test_deploy_guide.py`

- [ ] **Step 1: Write the failing test** in `tests/test_deploy_guide.py`:

```python
def test_the_guide_shows_the_parts_you_set_up() -> None:
    assert "images/diagrams/setup-light.svg" in GUIDE
    assert "images/diagrams/setup-dark.svg" in GUIDE
```

- [ ] **Step 2: Run it.** Expected: fails.

- [ ] **Step 3: Draw `setup.svg`.** It shows what you set up and how the parts connect: the droplet running Footfall, its DNS name pointing at the droplet, the GitHub App on your account or organisation, the repositories that have it installed, and the Anthropic key in Settings. Its `<desc>` says the same in words. Build it and show it near the top of the guide.

- [ ] **Step 4: Check the guide and the configuration reference against the code.** Read every step, command, path, and setting beside `deploy/`, `footfall/settings.py`, `footfall/orchestrator/settings.py`, and `footfall/orchestrator/instance_settings.py`. Correct what is wrong. Record each correction in the ledger with the code that shows it.

- [ ] **Step 5: Run the tests.** `uv run pytest tests/test_deploy_guide.py tests/test_configuration_doc.py tests/test_diagrams.py tests/test_doc_links.py -q`. Expected: all pass.

- [ ] **Step 6: Commit** as `Draw the parts of a Footfall server and check the guides`.

### Task 6: The other documents checked against the code

**Files:**
- Modify, where the code shows them wrong: `docs/architecture.md`, `docs/manifest.md`, `docs/personas.md`, `docs/security.md`, `images/README.md`, `demo-app/README.md`, `demo-app/BUGS.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, `TRADEMARKS.md`, `THIRD_PARTY_LICENCES.md`, `.github/ISSUE_TEMPLATE/*.md`, `.github/PULL_REQUEST_TEMPLATE.md`, `docs/design.md` (only its sentence on how the screenshots are made)

- [ ] **Step 1: Find what is wrong.** Send read-only subagents, one for each group of documents, with the code each describes. Each returns a list: file and line, what the document says, what the code does, and the file and line that show it. Check each claim yourself in the code before changing anything.

- [ ] **Step 2: Correct each confirmed error.** Where a document describes a phase as future work that is now done, say what is true now. `design.md` says the screenshots come from a recorded run, not the demo app.

- [ ] **Step 3: Run the documentation tests.** `uv run pytest tests/test_doc_links.py tests/test_docs_story.py tests/test_diagrams.py tests/test_configuration_doc.py tests/test_deploy_guide.py tests/test_images.py -q`. Expected: all pass.

- [ ] **Step 4: Commit** as `Bring the documents in line with the code`, with the corrections listed in the message.

### Task 7: The README, its index in `docs/`, and CONTRIBUTING

**Files:**
- Create: `docs/README.md`
- Modify: `README.md`, `CONTRIBUTING.md`, `.github/workflows/release.yml` (one comment), `tests/test_docs_story.py`

- [ ] **Step 1: Write the failing tests.**

```python
INDEX = [
    ("Setting it up", ["deploy-digitalocean.md", "configuration.md"]),
    ("Using it", ["using-footfall.md"]),
    ("Testing your app", ["manifest.md", "personas.md"]),
    ("What runs find and what they cost", ["measured-runs.md"]),
    ("Keeping it safe", ["security.md"]),
    ("How it works", ["architecture.md"]),
    ("Working on Footfall", ["../CONTRIBUTING.md", "../AGENTS.md", "../images/README.md", "design.md", "plans/", "specs/"]),
]


def test_the_index_tells_the_story_in_order_and_links_every_document() -> None:
    text = read("docs/README.md")
    assert re.findall(r"^## (.+)$", text, re.MULTILINE) == [title for title, _ in INDEX]
    for title, links in INDEX:
        section = text.split(f"## {title}\n")[1].split("\n## ")[0]
        for link in links:
            assert f"]({link})" in section, (title, link)
    listed = {link for _, links in INDEX for link in links}
    assert {p.name for p in DOCS.glob("*.md")} - {"README.md"} <= listed


def test_the_readme_leads_with_a_run_and_the_server() -> None:
    text = read("README.md")
    headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
    assert headings[:4] == ["How it works", "Run it for your team", "Test your app", "Status"]
    assert text.index("screenshots/run-light.png") < text.index("## How it works")
    assert "](docs/deploy-digitalocean.md)" in text and "](docs/README.md)" in text
    assert "docker compose exec" not in text


def test_contributing_runs_the_development_stack_with_its_own_commands() -> None:
    text = read("CONTRIBUTING.md")
    assert "](deploy/dev/compose.yaml)" in text
    assert "FOOTFALL_RUNTIME=runc" in text
    header = itertools.takewhile(lambda line: line.startswith("#"), read("deploy/dev/compose.yaml").splitlines())
    commands = [line[4:] for line in header if line.startswith("#   ")]
    assert len(commands) == 5
    for command in commands:
        assert command in text, command
```

The five commands are the indented lines in the compose file's opening comment, from `sudo install -d` to `footfall results`.

- [ ] **Step 2: Run them.** Expected: all three fail; the third on the commands CONTRIBUTING lacks.

- [ ] **Step 3: Write `docs/README.md`.** One paragraph on what Footfall is. Then the seven sections in `INDEX`'s order. Each opens with a sentence or two on who it is for and what they will find, then links onwards. Show `overview.svg` under "How it works".

- [ ] **Step 4: Rewrite the README** in the spec's order: the opening as it is, the run's page framed with a caption, how a run works with the overview diagram, **Run it for your team** (what you need, then the guide), **Test your app** (the manifest and briefs, with Tiny Tasks as the example), **Status** (what 0.3.0 does and what phase 4 adds, linking the design's build order), then contributing, security, and the licence as now. Link `docs/README.md` where the reader wants more. The development stack and the note on `FOOTFALL_RUNTIME` leave the README.

- [ ] **Step 5: Correct CONTRIBUTING.md.** "Setting up" gains the development stack from the README: building the images, starting `deploy/dev/compose.yaml`, running Tiny Tasks, `--quick`, and `FOOTFALL_RUNTIME=runc` on a Mac. Check each command against the compose file's header. In "Cutting a release" step 6 goes because the packages are public. The workflow takes about 3 minutes. Step 4 asks for notes that summarise the release. Correct the comment above `Anyone can pull each image` in `release.yml` to match. The step stays as a check.

- [ ] **Step 6: Read it as a newcomer.** Give the README and `docs/README.md`, without this conversation, to a fresh subagent with the writing-voice skill. Fix what it finds that the rules support.

- [ ] **Step 7: Run the tests.** `uv run pytest tests/test_docs_story.py tests/test_doc_links.py -q`. Expected: all pass.

- [ ] **Step 8: Commit** as `Tell the story from the README and an index in docs`.

### Task 8: AGENTS.md, the design's table of documents, and the changelog

**Files:**
- Modify: `AGENTS.md`, `CLAUDE.md` (only if wrong), `docs/design.md`, `CHANGELOG.md`, `tests/test_docs_story.py`

- [ ] **Step 1: Write the failing test.**

```python
def test_the_designs_table_lists_every_document_there_is() -> None:
    table = read("docs/design.md").split("### Documentation")[1].split("\n\n")[2]
    listed = set(re.findall(r"`docs/([\w-]+\.md)`", table))
    assert {p.name for p in DOCS.glob("*.md")} <= listed
    assert listed - {p.name for p in DOCS.glob("*.md")} == {"connecting-agents.md"}
```

- [ ] **Step 2: Run it.** Expected: fails, missing `README.md`, `measured-runs.md`, and `using-footfall.md` among those there.

- [ ] **Step 3: Update the design's table.** Add `docs/README.md` and `measured-runs.md`. Move `using-footfall.md` to phase 3.

- [ ] **Step 4: Update AGENTS.md.** Phase 3 is complete and release 0.3.0 is published. The layout table's `docs/` row lists `README.md` and `measured-runs.md`. Check the section on setting Footfall up with someone against `deploy-digitalocean.md` step by step, and correct what differs.

- [ ] **Step 5: Check CLAUDE.md** against the code: each command and path it names exists and does what it says. Change only what is wrong.

- [ ] **Step 6: Add the changelog line** under `[Unreleased]`: the documentation has an index in `docs/`, a guide to the pages with screenshots, and one document of measured runs.

- [ ] **Step 7: Run the checks.** `uv run pre-commit run --all-files`. Expected: every hook passes.

- [ ] **Step 8: Commit** as `Bring AGENTS.md, the design, and the changelog up to date`. Push and open the pull request in the writing voice, with Auto-fix on.
