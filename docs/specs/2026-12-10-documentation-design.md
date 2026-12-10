# Footfall's documentation after release 0.3.0

Status: approved, 10 December 2026.

## Summary

Footfall's documentation becomes one story that starts with putting Footfall on a server and ends with working on its code. The README leads with the droplet. A new `docs/README.md` takes the reader through the deeper documents in order. Pictures of Footfall's own pages, drawn inside a browser window, show what each page looks like. Two pull requests do the work. The first adds the screenshots and the code that takes them. The second rewrites the documentation around them.

## Why

Release 0.3.0 is the first release someone can install on their own server. The documentation grew one phase at a time and still reads that way. The README's "Trying it" section describes the development stack. To use it you build four images and run them on Linux with gVisor. `docs/` holds eleven documents with no index. `phase-1-run.md` and `phase-2-run.md` are named after phases a reader never saw. Their names make them look out of date. They hold the only measured figures Footfall has for memory, time, and cost. Nothing shows what Footfall's pages look like.

## Goals

- The README answers what Footfall is and why you'd want it, shows a run's page, and sends you to the deployment guide.
- `docs/README.md`, which GitHub shows when someone opens the folder, tells the story in seven sections and links each document where the story needs it.
- Every Markdown file in the repository is checked against the code at `main` and corrected.
- Screenshots of Footfall's pages in light and dark. Each sits inside a drawn browser window with the proportions of an empty Safari window.
- Charts and diagrams wherever they help the story, drawn from measured data only.

## Non-goals

- `docs/connecting-agents.md`. Phase 4 writes it with the MCP server.
- Pictures of the live device wall and the report. Phase 5 builds them.
- Changes to the pages. If a screenshot shows a fault, the fault becomes an issue.
- A documentation website. GitHub shows the Markdown.

## Anti-goals

- Invented results. A run's page in a screenshot shows a run that really happened. Every figure in a chart was measured.
- A screenshot that has to be retaken by hand. One command draws them all again.
- A document whose name says when it was written instead of what it holds.
- A link that breaks because a file moved.

## Constraints

- Each committed file stays under the repository's limit of 500 KB.
- Footfall gains no new dependency of either kind. Playwright already draws the mockups. It draws the screenshots and the window too.
- Diagrams and charts follow the rule in `docs/design.md`: a source in `docs/diagrams/`, built into a light and a dark copy by `python3 docs/diagrams/build.py`, with a text version beside any diagram whose information appears nowhere else.
- No test reaches the internet. The screenshots come from Footfall's own web process on `127.0.0.1`.
- No screenshot shows a secret, an email address, or the name of a private repository.
- Edits to AGENTS.md and CLAUDE.md need my approval. Approving this design approves the edits it describes to both.
- Writing follows the rules in AGENTS.md: British English, sentence case, and no em or en dashes.

## Approaches considered

1. **Two pull requests, screenshots first.** The first adds the screenshots and the code that takes them. The second rewrites the documentation and uses them. Each pull request stays focused. The documentation lands with its pictures in place. I chose this one.
2. **One pull request.** One review, but its diff mixes new code and its tests with a rewrite of nearly every document. A problem in either half holds up both.
3. **The documentation first, then the screenshots.** The new structure lands soonest. The README and `docs/using-footfall.md` would then ship without pictures and be rewritten a second time.

## The first pull request: screenshots

### What it draws

| Name | Page | Shown in |
|---|---|---|
| `run` | A finished run's page | The README, `docs/using-footfall.md` |
| `runs` | The Runs page, with that run in its list | `docs/using-footfall.md` |
| `settings` | Settings, signed in as an admin | `docs/using-footfall.md`, `docs/configuration.md` |
| `audit` | The audit log | `docs/using-footfall.md` |
| `signin` | The sign-in page | `docs/deploy-digitalocean.md` |
| `setup` | The first-run page, asking for the setup code | `docs/deploy-digitalocean.md` |

Each is drawn in light and dark as `docs/images/screenshots/<name>-light.png` and `<name>-dark.png`. The Markdown shows the one that matches the reader's theme with a `<picture>` element, as it does for the diagrams. Each image has alt text that says what the page shows.

### The browser window

The window is drawn around each screenshot. Its whole outline, toolbar included, is 16 wide by 11 high. That is the proportion of an empty Safari window. It has three traffic lights, back and forward buttons, and an address bar holding `footfall.example.com`. It has rounded corners and a soft shadow on a transparent background. GitHub's light and dark pages both show it cleanly. The toolbar takes Footfall's light or dark colours to match the page inside it. Nothing is copied from a real browser.

The window is 1280 CSS pixels wide and 880 high. The page inside it is 1280 wide and 880 high less the toolbar. Each screenshot is what that viewport shows, never the whole length of the page. Everything is drawn at two device pixels for each CSS pixel. Measured on the mockups, pages drawn that way take 128 to 365 KB.

Each image is the window with the same margin on every side for its shadow. The proportions of 16 by 11 are the window's, measured inside that margin.

The window is HTML and CSS. Playwright loads the page's screenshot into it and takes a second screenshot of the window, with the background left transparent. Snug draws its window with Pillow in `tests/browser_frame.py`. Footfall has no Pillow and draws the same parts in HTML.

### The run it shows

The run's page shows a real run of Tiny Tasks on the droplet. The droplet keeps only quick runs at the moment, which have no testers. One full run of Tiny Tasks from the Runs page records what the page needs. It costs about $0.61, as phase 2's full run did.

The orchestrator's replies for that run are exported once, read-only, over SSH. They are its answers to `run_page` and `runs_for` as JSON, with the testers' screenshots the page links. They become a fixture in `tests/fixtures/screenshots/`. The web process's client reads the fixture with its own parsing. That parsing moves out of `run_page` and `runs_for` in `footfall/orchestrator/client.py` into functions the client and the screenshot test both call. The fixture keeps every finding and every tester line as the run recorded them. It keeps only the testers' screenshots that the framed page shows. The fixture changes the repository to `Negroni-Venture-Studios/tiny-tasks` because the run came from a private repository. It changes the person who started the run to `octocat`. The run's id, times, and cost stay as recorded.

The other pages show this:

- **Runs** lists the full run and the quick runs the droplet keeps, from the same export.
- **Settings** shows Footfall's defaults, with `octocat` as the one admin. The key's last four characters are `wxyz`, as in the web tests.
- **The audit log** shows the droplet's own entries, exported the same way, with each login replaced by `octocat`.
- **Sign-in** shows no data.
- **The first-run page** is what the fake orchestrator shows by default, before an App exists.

### How it runs

A test module, `tests/test_screenshots.py`, takes the screenshots. Because it rewrites files in the repository it runs only when `FOOTFALL_SCREENSHOTS=1` is set:

```bash
FOOTFALL_SCREENSHOTS=1 uv run pytest tests/test_screenshots.py
```

It starts Footfall's web process on `127.0.0.1` with the web tests' fake orchestrator, filled from the fixture. It signs a person in as the web tests do and hands the session to Playwright. For each page and theme it takes the screenshot, draws the window, and writes the image.

Two tests run in the default suite. One checks every image in `docs/images/screenshots/`. Each must have the window's proportions inside its margin and a copy in the other theme. Each must also be under 500 KB. The other checks that the fixture holds no email address and no name of the private repository.

### Changes outside the code

- CLAUDE.md gains one line, beside the ones for diagrams and mockups: after changing a page, draw the screenshots again with the command above.
- AGENTS.md's table of the layout says where the screenshots and their fixture live.
- CHANGELOG.md gains nothing. Nobody running Footfall would notice the change.

## The second pull request: the documentation

### The README

1. The opening stays as it is.
2. The run's page, framed.
3. How a run works, with the overview diagram.
4. **Run it for your team.** What you need, then the deployment guide.
5. **Test your app.** The manifest and briefs, with Tiny Tasks as the example.
6. **Status.** What 0.3.0 does and what phase 4 adds.
7. Contributing, security, and the licence, as now.

The development stack moves from the README to CONTRIBUTING.md.

### The index in `docs/`

`docs/README.md` opens with a paragraph on what Footfall is. Seven sections follow, in the order a reader needs them. Each section starts with a sentence or two on who it is for and what they'll find, then links onwards.

| Section | Documents |
|---|---|
| Setting it up | `deploy-digitalocean.md`, `configuration.md` |
| Using it | `using-footfall.md` (new) |
| Testing your app | `manifest.md`, `personas.md` |
| What runs find and what they cost | `measured-runs.md` (new) |
| Keeping it safe | `security.md` |
| How it works | `architecture.md` |
| Working on Footfall | `../CONTRIBUTING.md`, `../AGENTS.md`, `../images/README.md`, `design.md`, then `plans/` and `specs/` |

### Documents that change

- **`docs/using-footfall.md`** is new. It covers signing in, the Runs page, starting and stopping a run, a run's page, Settings, and the audit log. Each has its screenshot. It replaces the phase 5 entry in the design's table of documents.
- **`docs/measured-runs.md`** replaces `phase-1-run.md` and `phase-2-run.md`. It is ordered by measure rather than by phase: what the runs found, what they cost, memory, and time. Each run is dated, with the commit it ran. The full run recorded for the screenshots joins it as a third run. Its findings are matched against `demo-app/BUGS.md` by hand.
- **`docs/security.md`** takes in `docs/notes/gvisor-differences.md`, which goes. `security.md` already has a section on where gVisor differs from Linux.
- **CONTRIBUTING.md** gains the development stack from the README. Its steps for a release are corrected. The four packages became public with the repository on the first release, so step 6 goes. The workflow took 3 minutes, not 20. Step 4 asks for notes that summarise the release instead of the changelog's whole section.
- **`.github/workflows/release.yml`** has its comment above `Anyone can pull each image` corrected the same way. The step stays as a check.
- **AGENTS.md** says phase 3 is complete and release 0.3.0 is published. Its layout table lists `docs/README.md`. The section on setting Footfall up with someone is checked against the guide.
- **`docs/design.md`** has its table of documents brought up to date. It gains `docs/README.md` and `measured-runs.md` and loses the phase reports and the note. `using-footfall.md` moves from phase 5 to phase 3.
- **CHANGELOG.md** gains one line under `[Unreleased]` saying the documentation has an index and screenshots.

Every other Markdown file is read against the code and corrected where it is wrong: `architecture.md`, `configuration.md`, `deploy-digitalocean.md`, `manifest.md`, `personas.md`, `images/README.md`, `demo-app/README.md`, `demo-app/BUGS.md`, SECURITY.md, CODE_OF_CONDUCT.md, TRADEMARKS.md, THIRD_PARTY_LICENCES.md, and the issue and pull request templates. The plans and specs are a dated record and stay as written.

### Figures

| Figure | Where | From |
|---|---|---|
| The parts you set up: the droplet, its DNS name, the GitHub App, and the Anthropic key | `deploy-digitalocean.md` | A new diagram |
| What each run cost against its ceiling | `measured-runs.md` | The three full runs |
| How many planted bugs each run found | `measured-runs.md` | The three full runs, counted against `demo-app/BUGS.md` |
| Peak memory of each container | `measured-runs.md` | The existing chart, with phase 2's figures beside phase 1's |
| The existing diagrams of a run, its network, signing in, and releases | Where the story needs each one | As they are |

Each new figure is a source in `docs/diagrams/`, built by `build.py`, with its data in its title and description. `memory.svg` is already a bar chart drawn by hand that way. The new charts follow it.

## Decided

- The README leads with the droplet. The development stack goes to CONTRIBUTING.md.
- The structure of `docs/README.md` and the fate of each document, as above.
- Two pull requests, screenshots first.
- The window's proportions of 16 by 11, from an empty Safari window.

## Calls made in this design

- The window is 1280 CSS pixels wide and drawn at two device pixels for each CSS pixel.
- The address bar says `footfall.example.com`.
- The screenshot of a run's page comes from a new full run, exported once into a fixture, with the repository and the person replaced.
- `tests/test_screenshots.py` takes the screenshots, as Snug's `tests/e2e/test_screenshots.py` does.
- `measured-runs.md` is ordered by measure, not by phase.
- `docs/notes/` goes once its one note is part of `security.md`.
- The fixture holds the orchestrator's own replies, read by the client's own parsing. The screenshots then show what Footfall shows.
- Settings and the audit log show `octocat` as the only person.

## Left to the builder

- How the window's parts are drawn, within the description above.
- How the test serves the web process and sets up a signed-in session.
- The exact list of corrections each document needs.
- The wording of every document. Each goes through the writing checks in AGENTS.md.
