# Footfall's pages: the UI pass in phase 3

Status: approved, 9 December 2026.

## Summary

Footfall's web pages get a header with tabs and the look of [Snug](https://github.com/Negroni-Venture-Studios/snug), Negroni Venture Studios' data room. They run up to 1440 pixels wide. Footfall gets a logo and a favicon of its own. The pass lands in three pull requests before authenticator codes. The pages still to come are then built on the new layout.

## Why

I tried runs from GitHub on the droplet on 9 December and found the pages hard to use. Each page sits in a column 32rem wide, about 512 pixels. Runs and a run's page get 60rem. The orange bar across the top has no links. Only the home page links to Settings and the audit log. Settings has one Save button for three sections and another on each person's row. In the trial I set my own daily ceiling when I meant to set the ceiling for a run.

Each page built on the current layout would have to be built again later. Authenticator codes come next in phase 3. Phase 4 adds pages for agent tokens and for approving a costly run. The web tests check each page's HTML. A page restyled later has its tests rewritten as well. Release 0.3.0 at the end of phase 3 is the first that other people install.

## Goals

- A header on every page with Footfall's logo and name, the tabs, the person signed in, a theme toggle, and Sign out.
- Pages up to 1440 pixels wide. Tables use the whole width. Forms and prose stay narrow enough to read easily.
- Each page laid out so that what it is for comes first. Each Save button saves only the fields beside it.
- Snug's look: its palette, Geist type, Phosphor icons, chrome, and header. The two products then read as one family.
- A logo and a favicon for Footfall, in the family of Snug's.
- Light, dark, and system themes, dark by default.

## Non-goals

- The live device wall and the report. They stay in phase 5. Their two mockups keep their neutral styling until then.
- New features. The pages do what they do now, with two exceptions: the list of runs shows each run's number of findings, as [docs/design.md](../design.md) describes, and the home page goes.
- A stylesheet shared with Snug. Footfall copies what it takes.

## Anti-goals

- JavaScript on any page before the device wall. Footfall's pages show text that the code under test chose: the testers' observations and the names of hosts. A policy that allows no script is the last defence if one of them ever gets past the templates' escaping.
- A font, icon, or stylesheet loaded from another origin.
- Snug's door, or a look so close to Snug's that the two could be taken for one product.
- Colour that competes with the screenshots of the app under test.

## Constraints

- The content security policy keeps `default-src 'none'` and gains `font-src 'self'` for the fonts. It has no `script-src`. No page uses a `style` attribute.
- Snug's repository vendors Geist and Geist Mono v1.8.2 and Phosphor's core icons v2.0.8. Geist is under the SIL Open Font Licence 1.1. Phosphor is under MIT. Footfall copies them from Snug. Their licence texts ship beside the files. THIRD_PARTY_LICENCES.md lists both.
- WCAG 2.2 AA. `tests/test_web.py` measures each pair of text and background colours in both themes, as it does now, and fails below 4.5:1, or below 3:1 for the borders of fields.
- Interface copy is in British English and sentence case. It has no em or en dashes.
- Every page works at 390 pixels wide, the width of a phone.

## Approaches considered

1. **Adapt Snug's look.** Footfall copies Snug's tokens, type scale, chrome, header, tabs, buttons, and icon tag. It keeps its own logo, a wider page, and its own parts: the run tables, the findings, and the hosts. Snug's colours come with contrast figures that Snug's own test already measures. I chose this one.
2. **Footfall's own look.** A look drawn from the Negroni brand would take only the fonts and palette from Snug. Footfall would drift from Snug and repeat decisions Snug has already tested.
3. **A shared stylesheet.** One stylesheet could serve both repositories. Neither has a build step. A change would still be copied by hand. I dropped it.

## The design

### The look

Footfall takes the admin look from [section 3 of Snug's design](https://github.com/Negroni-Venture-Studios/snug/blob/main/docs/design.md#3-front-end).

- **Colours.** Snug's admin palette, with the same token names and values: `--bg`, `--surface`, `--tint`, `--border`, `--text`, `--text-2`, `--text-3`, `--link`, `--action` with `--on-action`, `--ok`, `--warn`, and `--danger`. Each is written once with `light-dark()`. They replace Footfall's current tokens.
- **Chrome.** A 4px Campari 300 bar over a 2px Citrus 300 bar runs across the top of every page. It replaces the orange bar.
- **Type.** Geist and Geist Mono, self-hosted as variable WOFF2 files, with the system fonts behind them. Page titles are Geist Light (300) at 2.1rem. Section headings are Medium (500) at 1.1rem. Body text is Regular at 15px. Labels are Medium at 0.875rem. Geist Mono sets run ids, commits, host names, paths, and anything a person may copy. Figures in tables are tabular.
- **Shape and motion.** Buttons, fields, and panels have an 8px radius, and labels 4px. Nothing has a shadow. Hover changes a colour. A pressed button moves down 1px. Motion is off under `prefers-reduced-motion`.
- **Buttons.** A form's main button is Campari 300 with Vermouth 500 text. Other buttons are outlined. Stop the run is outlined in `--danger`.
- **Labels for states.** A run's state and a finding's severity are tinted text. A finished run is in `--ok` and a failed one in `--danger`. A blocker is in `--danger` and a major in `--warn`. Every other state and severity is in `--text-2`. Campari stays the colour of what to press.
- **Icons.** Phosphor's Regular weight, as SVG files that an `{% icon %}` template tag puts inline, as Snug's tag does. They take `currentColor`. Footfall keeps only the icons its pages use. The sign-in button has GitHub's own mark, used as [GitHub's logo guidelines](https://github.com/logos) allow.

### The page

- **Width.** The header, the page, and the footer share a frame up to 1440 pixels wide, centred, with 2rem at each side and 1rem below 640 pixels. Tables fill the frame. Forms, prose, and notices are at most 40rem wide. A table wider than a phone scrolls sideways inside its own box.
- **Header.** First a link to skip to the content, then the chrome. Then a row with the lockup at the left: the 40-pixel tile with "Footfall" beside it in Geist SemiBold, which links to Runs. At the right are the person's GitHub login, the theme toggle, and Sign out. Below them are the tabs. Everyone has Runs. Admins also have Settings and Audit log. The current tab has `aria-current="page"` and a Campari underline.
- **Footer.** The release Footfall is running and a link to Footfall on GitHub.
- **Signed out.** The header has the lockup and the theme toggle only. Sign-in and the first-run pages put their content in a card in the middle of the page.
- **Where a person lands.** `/` sends a signed-in person to Runs, as it sends others to sign-in and an instance without its App to the first-run page. The home page goes. Its list of repositories is already in the Runs form.

### The theme toggle

- The toggle is a round button in the header. It shows Phosphor's moon for dark, sun for light, and half circle for system. Its accessible name says the current theme.
- The button sends a form to `/theme`, which moves the theme to the next of dark, light, and system. The form carries the CSRF token and `next`, the path of the current page. `/theme` sets the cookie and sends the browser back to `next`, or to `/` when `next` is not a path on Footfall.
- The cookie is `__Host-footfall-theme`, with the value `dark`, `light`, or `system`. It lasts a year and is Secure, HttpOnly, and SameSite Lax. Without it the theme is dark.
- The server writes the theme on `<html>` as `data-theme`. The stylesheet sets `color-scheme: dark` by default, `light` for the light theme, and `light dark` for system. System follows the operating system's setting.
- The toggle works signed out. It needs no session. The audit log does not record it.

### The logo

- **The glyph** is two footprints walking up the tile from left to right, with the four-pointed Negroni sparkle at the top left. I chose it from the mockups on 9 December 2026. It sits on a 200 by 200 grid. Each footprint is a sole and a heel, drawn as filled ellipses. The glyph takes `currentColor` and works on any background.
- **Colourways.** The primary is a Campari tile with a cream (Vermouth 100) glyph. Vermouth 500 with a Campari glyph is for dark backgrounds. Citrus 300 with a Vermouth glyph is for bright backgrounds. The tile is square, as Snug's is.
- **The favicon** is the two footprints on the Campari tile without the sparkle, drawn larger so that they read at 16 and 32 pixels. It is SVG, served at `/favicon.svg`, and linked from every page.
- **Files.** `docs/design/logo/` holds the glyph (`footfall-glyph.svg`), the three tiles (`footfall-icon-campari.svg`, `footfall-icon-vermouth.svg`, and `footfall-icon-citrus.svg`), and `favicon.svg`. Its `index.html` shows each colourway at 32 and 16 pixels and in the header's lockup. The README shows the Campari icon beside its title.
- **TRADEMARKS.md** asks a fork to take another name and another icon, as Snug's does. The code stays MIT-licensed.

### The pages

**Runs.** The title is followed by two columns from 1100 pixels wide. The recent runs are on the left. A panel 24rem wide on the right holds the form to start a run, with its fields as they are now. Below 1100 pixels the panel comes first. The table has a row for each run: the repository at its commit and ref, as the link to the run; the state; the number of findings; who started it; and when, in UTC. The orchestrator's list of runs gains each run's number of findings for that column.

**A run's page.**
- The title is the repository at its commit and ref, as now. Under it are who started the run and when. The run's id follows in Geist Mono. Stop the run sits at the right of the title.
- A row of four figures follows, as on Snug's document page: the state, the testers done as "7 of 12", the findings, and the spend.
- Testers is a grid of tiles, four across at 1440 pixels and one across on a phone. Each tile has the persona, its status, its device, language, text size and theme, a bar for the steps taken out of the run's actions, and its findings.
- Findings, most severe first, start with the note that labels them as the testers' observations. Each problem is a panel with its severity, title, pages in Geist Mono, who saw it, and one line on what went wrong. Its thumbnails sit at the right of the panel, or under the text on a phone. They are 160 pixels wide and open the full screenshots. Its `details` element still opens to each tester's steps and the expected and actual results.
- Hosts keeps its table and its note.

**Settings.**
- Each section is a row. Its heading and a line about it sit on the left, 17rem wide. Its fields sit on the right, at most 46rem wide. A rule separates the rows. Below 860 pixels the heading sits above the fields.
- The sections are the Anthropic key, Runs, Spending, People, Access and records, and the GitHub App. Each is its own form with its own Save button. People keeps a form on each row of its table. The table shows what each person spent today and this month.
- Each section's form names its section in a hidden field. The web process sends the orchestrator only that section's fields. A Save then never clears a field in another section. After a save the page opens at the saved section, which shows "Saved.".

**Tables on a phone.** Below 640 pixels the runs, People, and the audit log become stacked rows. The first cell takes a line of its own and the rest follow it. A cell whose number would not say what it is gets a name before it.

**Audit log.** One table across the frame: when, in UTC with tabular figures on one line, who, what, and the detail. The link to older entries sits under it.

**Sign-in and the first run.** A card in the middle of the page under the signed-out header. The sign-in card is 24rem wide, with the title, one line, and a main button "Sign in with GitHub" with GitHub's mark. The first-run pages use a card 32rem wide and keep their steps and words.

**Notices.** The short pages, such as no such run, refused, and admins only, keep their words. A signed-in person sees them under the full header, with a link to Runs. Anyone else sees them in a card like sign-in.

### The mockups

- Six mockups go in `docs/design/mockups/`: `runs.html`, `run.html` for a run still going, `run-finished.html`, `settings.html`, `audit.html`, and `signin.html`. `docs/design/build_mockups.py` writes them with one header and footer. They share `docs/design/footfall.css`, which becomes the product's stylesheet. They use the fonts and icons copied into `docs/design/`. They use made-up data and load nothing from the network. Each follows the browser's light or dark setting. `render.py` then draws both.
- `docs/design/render.py` draws each at 1440 and at 390 pixels wide, in light and dark, into `docs/images/mockups/`. The two mockups for phase 5 stay as they are, drawn at their current width.
- I approved the mockups on 9 December 2026.

### The pull requests

The UI pass lands in three pull requests after runs from GitHub and before authenticator codes. Each leaves the suite green, updates the documents it touches, and adds its lines to the changelog.

1. **The logo and the mockups.** Design files only: the logo's files, TRADEMARKS.md, and the mockups with their images.
2. **The shell.** The fonts, the icons, the colours, the chrome, the header with its tabs, the footer, the theme toggle, the favicon, and the width. `/` goes to Runs. The home page goes. Sign-in, the first-run pages, and the notices take their new layout.
3. **The pages.** Runs, a run's page, Settings, and the audit log, laid out to their mockups. Each section of Settings saves alone. The list of runs shows each run's findings.

The second and third are tried together on the droplet with `footfall update --build` after the third merges.

## Changes to other documents

- **[The phase 3 design](2026-12-07-phase-3-droplet-design.md):** the pull requests gain the UI pass as item 7. Authenticator codes and the release become 8 and 9. Phase 3 lands in thirteen pull requests.
- **docs/design.md:** under Front end and branding, the theme lives in a cookie and the pages have no JavaScript before the device wall; the pages run to 1440 pixels; and Footfall has its logo. What people see says a person lands on Runs. Phase 3 in the build order gains the UI pass. Its diagram is built again.
- **docs/architecture.md:** the web process's header, the theme cookie, and the fonts, icons, and favicon it serves.
- **THIRD_PARTY_LICENCES.md:** Geist, Geist Mono, and Phosphor.
- **README.md:** the icon beside the title.
- **AGENTS.md:** the line on where phase 3 stands.

## Left to the builder

- The stylesheet's structure, its class names, and breakpoints beyond those given here.
- Which Phosphor icons the pages use.
- How the web process learns the release it is running, for the footer.
- How the fonts, icons, and favicon are served and cached, as long as a new release's files reach browsers within an hour.
- The mockups' made-up data.

## Calls made in this design

- Footfall adapts Snug's look and copies its tokens, type, chrome, and header.
- Pages run to 1440 pixels. Forms and prose stop at 40rem.
- The server sets the theme from a cookie. The pages have no JavaScript.
- A person lands on Runs. The home page goes.
- The logo is the two footprints from the mockups. No concept sheet.
- Each section of Settings saves alone.
- The list of runs shows each run's number of findings.
- The fonts and icons come from Snug's repository at the versions Snug pins.
- The footer shows the release and links to Footfall on GitHub.
