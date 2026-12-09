# The UI pass implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give Footfall's pages Snug's look, a header with tabs, a frame up to 1440 pixels wide, a theme toggle, and the footprints logo, in three pull requests.

**Architecture:** The approved mockups' stylesheet, `docs/design/footfall.css`, becomes the product's stylesheet. A context processor gives every template the theme, the person signed in, the current tab, and the release, so that `base.html` draws the header and footer once. The pages keep their views and gain the fields the mockups show. Two orchestrator replies grow: the list of runs counts each run's findings and testers, and a run's page gives its number of actions.

**Tech Stack:** Django templates, one stylesheet with `light-dark()` tokens, inline SVG, Geist and Phosphor files served by the web process. No JavaScript. No new dependency.

**Spec:** [docs/specs/2026-12-09-phase-3-ui-design.md](../specs/2026-12-09-phase-3-ui-design.md), with the approved mockups in `docs/design/mockups/`.

## Global Constraints

- The content security policy keeps `default-src 'none'`, gains `font-src 'self'`, and has no `script-src`. No page has a `<script>` or a `style` attribute.
- Fonts: Geist and Geist Mono v1.8.2 (SIL Open Font Licence 1.1). Icons: Phosphor core v2.0.8, Regular weight (MIT). Both are copied from Snug, with their licence texts beside them.
- Contrast: every text and background pair passes 4.5:1 in both themes, and field borders pass 3:1, measured by `tests/test_web.py`.
- Every page works at 390 pixels wide.
- Interface copy and documentation are in British English and sentence case, with no em or en dashes.
- The frame is at most 1440 pixels wide, with 2rem at each side, or 1rem below 640 pixels. Forms and prose are at most 40rem.
- The theme cookie is `__Host-footfall-theme`, with the value `dark`, `light`, or `system`. It lasts a year and is Secure, HttpOnly, and SameSite Lax. Without it the theme is dark.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`. Each pull request adds its lines to CHANGELOG.md under `[Unreleased]`.
- Run everything with `uv run`. Never commit to `main`.

## Review Focus

1. A `next` on `/theme` that leads off Footfall, such as `https://evil.example/`, `//evil.example`, or `/\evil.example`, sends the browser to `/`. Task 6 tests it.
2. A Settings form that carries the fields of another section saves only the section it names. Task 12 tests it.
3. A theme cookie with any other value, such as `"><b>`, gives the dark theme and never reaches the page. Task 6 tests it.
4. A quick run has no testers. Its page shows its mode in place of the testers figure and has no Testers section. A tester whose step passes the run's actions shows a full bar. Task 11 tests both.
5. The icon tag refuses a name outside `[a-z0-9-]`, such as `../settings`. Task 6 tests it.

---

## Pull request 7a: the logo and the mockups

Branch `ui-pass`, which holds the design. The mockups, `footfall.css`, the fonts, and the icons are already in `docs/design/`, uncommitted.

### Task 1: The logo's files

**Files:**
- Create: `docs/design/logo/footfall-glyph.svg`, `footfall-icon-campari.svg`, `footfall-icon-vermouth.svg`, `footfall-icon-citrus.svg`, `favicon.svg`, `index.html`
- Modify: `docs/design/build_mockups.py` (its `TILE` reads the glyph)
- Test: `tests/test_logo.py`

**Interfaces:**
- Produces: `docs/design/logo/footfall-glyph.svg`, whose shapes later tasks copy into the header's tile and test against.

- [ ] **Step 1: Write the failing tests**

```python
LOGO = ROOT / "docs/design/logo"
TILES = {"campari": ("#FF6200", "#FFE2CE"), "vermouth": ("#1A0B00", "#FF6200"), "citrus": ("#FFAB1A", "#1A0B00")}

def shapes(svg: str) -> list[str]  # the <path> and <ellipse> elements, as written

def test_the_glyph_is_two_footprints_and_the_sparkle() -> None:
    glyph = (LOGO / "footfall-glyph.svg").read_text()
    assert 'viewBox="0 0 200 200"' in glyph and 'fill="currentColor"' in glyph
    assert [s.split()[0] for s in shapes(glyph)] == ["<path", "<ellipse", "<ellipse", "<ellipse", "<ellipse"]

@pytest.mark.parametrize("name", TILES)
def test_each_tile_holds_the_glyph_in_its_colours(name: str) -> None:
    tile = (LOGO / f"footfall-icon-{name}.svg").read_text()
    back, glyph = TILES[name]
    assert f'fill="{back}"' in tile and f'fill="{glyph}"' in tile
    assert shapes(tile) == shapes((LOGO / "footfall-glyph.svg").read_text())

def test_the_favicon_has_the_footprints_and_no_sparkle() -> None:
    favicon = (LOGO / "favicon.svg").read_text()
    assert [s.split()[0] for s in shapes(favicon)] == ["<ellipse"] * 4
    assert 'fill="#FF6200"' in favicon

def test_every_logo_file_is_well_formed_svg() -> None:  # xml.etree parses each .svg
```

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_logo.py -v`. Expected: FAIL, the files do not exist.

- [ ] **Step 3: Draw the files**

The glyph is the shapes in `build_mockups.py`'s `TILE`, as written there: the sparkle path `M40 26 Q42.5 43.5 60 46 Q42.5 48.5 40 66 Q37.5 48.5 20 46 Q37.5 43.5 40 26 Z`, then the ellipses `(82,120,16,23)`, `(84,161,12,12)`, `(124,76,16,23)`, `(126,117,12,12)` as `cx, cy, rx, ry`. Each tile is a 200 by 200 `<rect>` in its background colour and a `<g>` in its glyph colour holding the same shapes. The favicon is the Campari tile with the four ellipses alone in `#FFE2CE`, inside `<g transform="translate(100 100) scale(1.25) translate(-104 -113)">`. `index.html` shows each tile at 32 and 16 pixels, the favicon at both, and the lockup from the mockups. It links nothing outside the folder. `build_mockups.py` builds `TILE` from the glyph file's shapes, so the mockups and the logo cannot differ. Rebuild the mockups with `python3 docs/design/build_mockups.py` and check that `git diff` shows no change to them.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_logo.py -v`. Expected: PASS.

- [ ] **Step 5: Commit** `Draw Footfall's logo: two footprints on a Campari tile`

### Task 2: The mockups and their images

**Files:**
- Modify: `docs/design/render.py`, `tests/test_mockups.py`
- Add: `docs/design/build_mockups.py`, `docs/design/footfall.css`, `docs/design/fonts/`, `docs/design/icons/`, `docs/design/mockups/*.html`, `docs/design/mockups/shots/`, `docs/images/mockups/*.png`

**Interfaces:**
- Produces: `render.WIDTHS: dict[str, tuple[int, ...]]`, `render.SCALES: dict[int, int]`, and `render.image_name(stem: str, width: int, scheme: str) -> str`.

- [ ] **Step 1: Write the failing tests**

```python
PHASE_5 = ("live-run-device-wall", "summary-report")

def test_the_phase_5_mockups_keep_their_width() -> None:
    assert all(render.widths_of(stem) == (1044,) for stem in PHASE_5)

def test_the_page_mockups_are_drawn_wide_and_narrow() -> None:
    assert render.widths_of("runs") == (1440, 390)

def test_an_image_is_named_by_its_width_unless_it_has_only_one() -> None:
    assert render.image_name("runs", 390, "dark") == "runs-390-dark.png"
    assert render.image_name("summary-report", 1044, "light") == "summary-report-light.png"

@pytest.mark.parametrize("source", MOCKUPS, ids=lambda p: p.stem)
def test_each_mockup_has_an_image_at_each_width_and_scheme(source) -> None:
    for width in render.widths_of(source.stem):
        for scheme in ("light", "dark"):
            image = ROOT / "docs/images/mockups" / render.image_name(source.stem, width, scheme)
            assert png_size(image)[0] == width * render.SCALES[width]
```

`SCALES` is `{1044: 2, 1440: 1, 390: 2}`. The existing test of `render()` keeps its 2088 pixels for a page at 1044.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_mockups.py -v`. Expected: FAIL on `widths_of` and on the missing images.

- [ ] **Step 3: Implement `widths_of(stem: str) -> tuple[int, ...]` and `image_name(stem: str, width: int, scheme: str) -> str` in `docs/design/render.py`**

`render()` draws each source at each of its widths at that width's scale. A phase 5 mockup keeps its two names. Run `uv run python docs/design/render.py` and look at four of the images before committing.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_mockups.py tests/test_logo.py -v`. Expected: PASS.

- [ ] **Step 5: Commit** `Add the mockups of the pages, drawn at 1440 and 390 pixels`

### Task 3: TRADEMARKS.md, the README, and the documents

**Files:**
- Create: `TRADEMARKS.md`
- Modify: `README.md`, `THIRD_PARTY_LICENCES.md`, `docs/specs/2026-12-07-phase-3-droplet-design.md`, `docs/specs/2026-12-09-phase-3-ui-design.md`, `CHANGELOG.md`
- Test: `tests/test_doc_links.py` (runs as it is)

- [ ] **Step 1: Write the documents**

- `TRADEMARKS.md` follows Snug's: the code, documentation, and logo files are MIT-licensed; the name "Footfall" and the footprints icon identify the project, published by Negroni Venture Studios; a modified version distributed as someone's own product takes another name and icon; running Footfall for your own company, writing about it, and saying "based on Footfall" need no permission. Questions go to an issue.
- The README's title becomes `# <img src="docs/design/logo/footfall-icon-campari.svg" alt="" width="40" height="40"> Footfall`.
- THIRD_PARTY_LICENCES.md: Geist's row adds `docs/design/fonts/`. A new section, Icons, lists Phosphor core v2.0.8 (MIT, `docs/design/icons/`, with `LICENSE.txt`) and GitHub's mark (GitHub's logo guidelines, linking to the project on GitHub).
- The phase 3 design: item 7 becomes "**The UI pass,** in three pull requests: the logo and the mockups, the shell, and the pages." Authenticator codes and the release become 8 and 9, and the count says thirteen.
- The UI design's status line becomes `Status: approved, 9 December 2026.`
- CHANGELOG: "Footfall has a logo, two footprints on a Campari tile. TRADEMARKS.md asks a fork to take another name and icon."

- [ ] **Step 2: Check the voice and the links**

Run the writing-voice skill's `voice_audit.py --register docs` on each changed file, then `uv run pytest tests/test_doc_links.py`. Expected: no errors, and PASS.

- [ ] **Step 3: Commit** `Add TRADEMARKS.md and show the icon in the README`

Then run `uv run pre-commit run --all-files`, push, and open pull request 7a.

---

## Pull request 7b: the shell

Branch `ui-shell` from `main` once 7a has merged.

### Task 4: The static files and the content security policy

**Files:**
- Create: `footfall/web/static/fonts/` (the two WOFF2 files and `OFL.txt`), `footfall/web/static/icons/` (the icons Task 6 uses, with `LICENSE.txt`), `footfall/web/static/favicon.svg`, `footfall/web/static/footfall-glyph.svg`
- Modify: `footfall/web/views.py`, `footfall/web/urls.py`, `footfall/settings.py`
- Test: `tests/test_web.py`

**Interfaces:**
- Produces: `views.ASSETS: Final[dict[str, tuple[str, str]]]`, from a path under `/static/` to its file under `footfall/web/static/` and its content type. `views.asset(request, name: str) -> HttpResponse`. `views.favicon(request) -> HttpResponse`.

- [ ] **Step 1: Write the failing tests**

```python
POLICY = ("default-src 'none'; style-src 'self'; img-src 'self'; font-src 'self'; "
          "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")

@pytest.mark.parametrize(("address", "kind"), [
    ("/static/footfall.css", "text/css"),
    ("/static/fonts/Geist-Variable.woff2", "font/woff2"),
    ("/static/fonts/GeistMono-Variable.woff2", "font/woff2"),
    ("/favicon.svg", "image/svg+xml"),
])
def test_each_asset_is_served_and_cached_for_an_hour(client, address, kind) -> None:
    response = client.get(address)
    assert response.status_code == 200 and response["Content-Type"].startswith(kind)
    assert response["Cache-Control"] == "public, max-age=3600"

@pytest.mark.parametrize("address", ["/static/fonts/OFL.txt", "/static/../settings.py", "/static/icons/moon.svg", "/static/nothing.css"])
def test_only_the_listed_assets_are_served(client, address) -> None:
    assert client.get(address).status_code == 404

def test_the_favicon_is_the_logos(client) -> None:
    assert client.get("/favicon.svg").content == (ROOT / "docs/design/logo/favicon.svg").read_bytes()
```

The two tests that compare the policy use `POLICY`. The test that an asset takes only GET and HEAD covers the favicon too.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_web.py -v -k "asset or favicon or policy or security_headers"`. Expected: FAIL.

- [ ] **Step 3: Serve the files**

`asset` answers 404 for a name not in `ASSETS` and reads each file once, as `_stylesheet` does now. `/static/<path:name>` replaces `/static/footfall.css`. `/favicon.svg` is its own path. `SECURE_CSP` gains `"font-src": [CSP.SELF]` after `img-src`. The favicon and the glyph are copies of their files in `docs/design/logo/`. The image holds no `docs/`, so the web process reads its own copies. The glyph is never served.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_web.py -v`. Expected: PASS.

- [ ] **Step 5: Commit** `Serve the fonts and the favicon, and let the policy allow the fonts`

### Task 5: The stylesheet

**Files:**
- Modify: `footfall/web/static/footfall.css`, `docs/design/build_mockups.py`, `tests/test_web.py`
- Create: `docs/design/mockups/mockup.css`
- Delete: `docs/design/footfall.css`, `docs/design/fonts/`, `docs/design/icons/`

**Interfaces:**
- Produces: the class names of `docs/design/footfall.css`, which the templates of Tasks 6 to 13 use as the mockups do. The token `--field` for the border of every input, select, and textarea.

- [ ] **Step 1: Write the failing tests**

```python
def colour(token: str, scheme: str) -> tuple[int, int, int]  # also reads a plain `--name: #rrggbb;`

@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(("text", "background"), [
    ("--text", "--bg"), ("--text", "--surface"), ("--text", "--tint"),
    ("--text-2", "--surface"), ("--text-2", "--tint"), ("--text-3", "--surface"), ("--text-3", "--bg"),
    ("--link", "--surface"), ("--link", "--bg"), ("--link", "--tint"),
    ("--ok", "--surface"), ("--warn", "--surface"), ("--danger", "--surface"),
    ("--on-action", "--action"),
])
def test_text_is_readable_in_both_themes(scheme, text, background) -> None:
    assert contrast(colour(text, scheme), colour(background, scheme)) >= 4.5

@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_field_border_is_visible_in_both_themes(scheme) -> None:
    assert contrast(colour("--field", scheme), colour("--surface", scheme)) >= 3
    assert contrast(colour("--field", scheme), colour("--bg", scheme)) >= 3

def test_the_stylesheet_has_no_mockup_rules() -> None:
    assert "mock-switch" not in STYLESHEET.read_text()
```

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_web.py -v -k "readable or field_border or mockup_rules"`. Expected: FAIL on the old token names.

- [ ] **Step 3: Move the mockups' stylesheet into the product**

`footfall/web/static/footfall.css` becomes `docs/design/footfall.css` without its mockup-only block, with `--field: light-dark(#9a8474, #846a55)` on every field in place of `--border-strong`. The theme toggle shows whichever icon the server draws, so its rules for hiding icons go. The mockups then link `../../../footfall/web/static/footfall.css` and `mockup.css`, which holds the mockup-only block. `build_mockups.py` reads its icons from `footfall/web/static/icons/`. Run `python3 docs/design/build_mockups.py` and `uv run python docs/design/render.py`. The images change only where the field borders darken.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_web.py tests/test_mockups.py tests/test_logo.py -v`. Expected: PASS.

- [ ] **Step 5: Commit** `Make the approved mockups' stylesheet Footfall's`

### Task 6: The header, the footer, the theme toggle, and the icon tag

**Files:**
- Create: `footfall/web/chrome.py`, `footfall/web/templatetags/__init__.py`, `footfall/web/templatetags/footfall.py`, `footfall/web/templates/footfall/notice.html`, `footfall/web/templates/footfall/card.html`
- Modify: `footfall/web/templates/footfall/base.html`, `footfall/web/signin.py` (`current_person` remembers the person), `footfall/web/urls.py`, `footfall/settings.py` (`TEMPLATES` gains the context processor)
- Test: `tests/test_web_chrome.py`

**Interfaces:**
- Produces, in `footfall/web/chrome.py`:
  - `THEMES: Final = ("dark", "light", "system")` and `THEME_COOKIE: Final = "__Host-footfall-theme"`
  - `theme_of(request: HttpRequest) -> str`, the cookie's value when it is one of `THEMES`, else `"dark"`
  - `next_theme(theme: str) -> str`, dark to light to system to dark
  - `remember(request: HttpRequest, person: PersonAccess) -> None` and `viewer(request: HttpRequest) -> PersonAccess | None`, held in a `WeakKeyDictionary` keyed by the request, so that the header asks the orchestrator nothing more
  - `tab_of(path: str) -> str`: `"runs"` for `/runs` and below, `"settings"`, `"audit"`, else `""`
  - `chrome(request: HttpRequest) -> dict[str, object]`, the context processor: `theme`, `viewer`, `tab`, and `release` (`footfall.__version__`)
  - `theme(request: HttpRequest) -> HttpResponse`, the view at `/theme`, POST only
- Produces, in the `footfall` tag library: `{% icon name extra_class="" %}` and `{% logo_tile %}`, as Snug's tags are, reading `footfall/web/static/icons/` and `footfall/web/static/footfall-glyph.svg`.
- Produces the templates `footfall/card.html` (a block `card` in a card in the middle of a signed-out page, and a block `card_class` that `wide` fills for 32rem) and `footfall/notice.html` (a block `notice`, under the full header with a link to Runs for a person signed in, in a card for anyone else).

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize(("now", "then"), [("dark", "light"), ("light", "system"), ("system", "dark"), ("", "light"), ('"><b>', "light")])
def test_the_toggle_moves_to_the_next_theme(client, now, then) -> None:
    client.cookies["__Host-footfall-theme"] = now
    response = client.post("/theme", {"next": "/runs"})
    assert (response.status_code, response["Location"]) == (303, "/runs")
    cookie = response.cookies["__Host-footfall-theme"]
    assert cookie.value == then and cookie["secure"] and cookie["httponly"]
    assert cookie["samesite"] == "Lax" and cookie["path"] == "/" and cookie["max-age"] == 31536000

@pytest.mark.parametrize("away", ["https://evil.example/", "//evil.example", "/\\evil.example", "", "runs"])
def test_a_next_that_leaves_footfall_goes_home(client, away) -> None:
    assert client.post("/theme", {"next": away})["Location"] == "/"

def test_the_toggle_takes_only_post(client) -> None:
    assert client.get("/theme").status_code == 405

def test_the_toggle_asks_the_orchestrator_nothing(client, orchestrator) -> None:
    client.post("/theme", {"next": "/"})
    assert orchestrator.calls == []

@pytest.mark.parametrize(("cookie", "theme", "icon"), [("light", "light", "sun"), ("system", "system", "circle-half"), ('"><b>', "dark", "moon")])
def test_the_page_carries_the_theme_and_its_icon(client, cookie, theme, icon) -> None:
    client.cookies["__Host-footfall-theme"] = cookie
    body = client.get("/signin").content.decode()
    assert f'<html lang="en-GB" data-theme="{theme}">' in body and "&quot;&gt;&lt;b&gt;" not in body
    assert f"Theme: {theme}. Change it" in body  # the toggle's accessible name

def test_a_signed_in_page_has_the_header_and_the_tabs(client, orchestrator) -> None:
    # signed in as an admin: Runs, Settings, Audit log; Runs has aria-current="page" on /runs;
    # the login, the Sign out form, the skip link to #main, href="/favicon.svg", and "Footfall 0.1.0" in the footer

def test_a_person_who_is_not_an_admin_has_only_the_runs_tab(client, orchestrator) -> None:

def test_a_signed_out_page_has_the_lockup_and_the_toggle_only(client) -> None:
    # no tabs, no Sign out

def test_the_icon_tag_refuses_a_name_outside_its_alphabet() -> None:
    with pytest.raises(TemplateSyntaxError):
        Template("{% load footfall %}{% icon '../settings' %}").render(Context())

def test_the_web_process_has_the_logos_glyph() -> None:
    # footfall/web/static/footfall-glyph.svg is byte for byte docs/design/logo/footfall-glyph.svg

def test_the_header_tile_draws_the_glyph() -> None:
    # the shapes `{% logo_tile %}` renders equal the glyph file's, on a rect of class "tile"
```

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_web_chrome.py -v`. Expected: FAIL, `/theme` is not found.

- [ ] **Step 3: Implement `chrome.py`, the tags, and the templates**

`theme` sets the cookie with `max_age=31536000, secure=True, httponly=True, samesite="Lax", path="/"`. It redirects with status 303 to `next` when `url_has_allowed_host_and_scheme(next, allowed_hosts=set())` holds and `next` starts with `/`, else to `/`, through `pages.redirect`. It needs no session. `base.html` follows the mockups' markup: the skip link, the chrome, the header with `{% logo_tile %}`, the tabs from `viewer.admin` and `tab`, the toggle form posting `next={{ request.path }}`, Sign out as a form, `<main id="main" class="frame">`, and the footer. The context processor list also holds `django.template.context_processors.request`. The toggle draws only the current theme's icon.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_web_chrome.py tests/test_web.py -v`. Expected: PASS.

- [ ] **Step 5: Commit** `Give every page the header, the footer, and the theme toggle`

### Task 7: Where a person lands, sign-in, the first run, and the notices

**Files:**
- Delete: `footfall/web/templates/footfall/home.html`
- Modify: `footfall/web/views.py` (`root`, `csrf_failure`), the templates `signin`, `setup`, `setup_owner`, `setup_create`, `setup_install`, `setup_failed`, `closed`, `csrf`, `refused`, `unavailable`, `admins_only`, `no_such_run`
- Test: `tests/test_web.py`, `tests/test_web_app.py`

**Interfaces:**
- Consumes: `card.html` and `notice.html` from Task 6.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_root_goes_to_setup_then_sign_in_then_runs(client, orchestrator) -> None:
    # as now, and once signed in: (302, "/runs") with Cache-Control no-store

def test_the_sign_in_page_is_a_card_with_githubs_button(client, orchestrator) -> None:
    body = client.get("/signin").content.decode()
    assert '<div class="card">' in body and 'class="btn btn-primary btn-wide" href="/signin/github"' in body
    assert "Sign in with GitHub" in body and "<svg" in body  # GitHub's mark

def test_the_first_run_pages_use_the_wide_card(client, orchestrator) -> None:
    assert '<div class="card wide">' in client.get("/setup").content.decode()

def test_a_notice_for_someone_signed_in_has_the_header_and_a_link_to_runs(client, orchestrator) -> None:
    # /runs/r_<unknown> signed in: 404, the tabs, and <a href="/runs">
```

`test_no_page_has_a_script_or_an_inline_style` loses the home page, so it counts 12 pages. Each page also has `href="/favicon.svg"` and `data-theme="dark"`.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_web.py tests/test_web_app.py -v`. Expected: FAIL on the root and the cards.

- [ ] **Step 3: Implement**

`root` redirects a signed-in person to `/runs`. `csrf_failure` calls `current_person` so that a person signed in keeps the header. The sign-in page's line is "Sign in with the GitHub account that can read your repositories." Each first-run page keeps its words.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_web.py tests/test_web_app.py tests/test_web_chrome.py -v`. Expected: PASS.

- [ ] **Step 5: Commit** `Send a person to Runs, and put sign-in and the notices in cards`

### Task 8: The shell's documents

**Files:**
- Modify: `docs/design.md` (Front end and branding, What people see, the build order and its diagram source), `docs/architecture.md`, `THIRD_PARTY_LICENCES.md` (the files' new places), `CHANGELOG.md`

- [ ] **Step 1: Write them**

`docs/design.md`: the theme lives in a cookie, the pages have no JavaScript before the device wall, they run to 1440 pixels, and Footfall has its logo; a person lands on Runs; phase 3 gains the UI pass. Rebuild the diagrams with `python3 docs/diagrams/build.py`. `docs/architecture.md`: the context processor, the theme cookie, and the fonts and favicon the web process serves. CHANGELOG: "The pages have a header with tabs, a theme toggle, and room to 1440 pixels wide. Signing in leads to Runs."

- [ ] **Step 2: Check them**

Run the voice audit on each file, `uv run pytest tests/test_doc_links.py tests/test_diagrams.py`, and `uv run pre-commit run --all-files`. Expected: PASS.

- [ ] **Step 3: Commit** `Describe the shell in the design and the architecture`

Push and open pull request 7b.

---

## Pull request 7c: the pages

Branch `ui-pages` from `main` once 7b has merged.

### Task 9: Counts on the list of runs, and a run's actions

**Files:**
- Modify: `footfall/orchestrator/server.py` (`_runs_for`), `footfall/orchestrator/run_page.py`, `footfall/orchestrator/client.py` (`RunListing`, `RunSummary`), `tests/web_fakes.py`, `tests/orchestrator_fakes.py` where they build either
- Test: `tests/test_orchestrator_protocol.py`, `tests/test_run_page.py`

**Interfaces:**
- Produces: `RunListing.findings: int`, `RunListing.testers: int`, and `RunSummary.max_actions: int`.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_list_counts_each_runs_findings_and_testers() -> None:
    # a run with 3 findings and 2 RunPersona rows, and one with none: findings 3 and 0, testers 2 and 0

def test_counting_testers_does_not_multiply_findings() -> None:
    # 3 findings and 4 testers on one run still give findings 3

def test_a_runs_page_gives_its_actions() -> None:
    # a run made with max_actions=17 gives run["max_actions"] == 17, and the client's RunSummary.max_actions == 17
```

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_orchestrator_protocol.py tests/test_run_page.py -v -k "counts or multiply or actions"`. Expected: FAIL.

- [ ] **Step 3: Implement**

`_runs_for` annotates `findings=Count("findings", distinct=True)` and `testers=Count("personas", distinct=True)`. `_run_page` adds `"max_actions": run.max_actions`. The client reads both with `_int`.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_orchestrator_protocol.py tests/test_run_page.py tests/test_web_runs.py -v`. Expected: PASS.

- [ ] **Step 5: Commit** `Count each run's findings and testers for the list of runs`

### Task 10: The Runs page

**Files:**
- Modify: `footfall/web/runs.py` (`_Row`, `_row`, `_when`), `footfall/web/templates/footfall/runs.html`
- Test: `tests/test_web_runs.py`

**Interfaces:**
- Consumes: `RunListing.findings` and `RunListing.testers` from Task 9.
- Produces: `_Row(id, repository, at, mode, state, state_kind, findings, by, started)`. `at` is `"41be0d2 (main)"`, or the app's name and "from a local folder" for a local run. `mode` is `"Quick"` or `"Full, 12 testers"`. `state_kind` is `"ok"`, `"danger"`, `"live"`, or `""`. `findings` is `"3"` or `"None"` for a run that is over, and `"3 so far"` or `"None yet"` for one that is not. `started` is `"9 Dec 2026, 15:02"`.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_row_names_the_repository_its_commit_and_its_ref() -> None:
def test_a_full_run_says_how_many_testers_it_has() -> None:          # "Full, 12 testers"; "Full, 1 tester"
@pytest.mark.parametrize(("state", "count", "shown"), [("finished", 3, "3"), ("finished", 0, "None"), ("running", 9, "9 so far"), ("queued", 0, "None yet")])
def test_the_findings_column(state, count, shown) -> None:
@pytest.mark.parametrize(("state", "kind"), [("finished", "ok"), ("failed", "danger"), ("running", "live"), ("cancelled", ""), ("queued", "")])
def test_a_states_label_has_its_colour(state, kind) -> None:
def test_the_page_puts_the_list_beside_the_form(client, orchestrator) -> None:
    # 'class="runs-layout"', the form inside '<aside class="panel start"', and 'class="data stack"'
def test_the_stacked_cells_name_themselves(client, orchestrator) -> None:
    # 'data-label="Findings"' and 'data-label="By"'
```

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_web_runs.py -v`. Expected: FAIL on the new fields.

- [ ] **Step 3: Implement** the row and the template from `docs/design/mockups/runs.html`. The form keeps its fields, names, token, and words.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_web_runs.py -v`. Expected: PASS.

- [ ] **Step 5: Commit** `Lay out the Runs page with the list beside the form`

### Task 11: A run's page

**Files:**
- Modify: `footfall/web/runs.py` (`_top` gives way to `_meta`, `_figures`, and `_reason`; `_tester` to `_tile`; `_problem`), `footfall/web/templates/footfall/run.html`, `footfall/web/templates/footfall/run_problem.html`
- Test: `tests/test_web_runs.py`

**Interfaces:**
- Consumes: `RunSummary.max_actions` from Task 9.
- Produces:
  - `_meta(run: RunPage) -> str`: `"Started by morgan-r at 15:02 UTC on 9 December 2026."`, then `" Finished at 16:49."` once `finished_at` is set. A local run says "Started from the command line".
  - `_Figure(value: str, small: str, caption: str)` and `_figures(run: RunPage) -> list[_Figure]`, four of them: the state (`Waiting`, `Preparing`, `Checking`, `Running`, `Merging`, `Stopping`, `Finished`, `Failed`, or `Stopped`; its caption is `Number 3 in the queue` while it waits with a place, else `State`); the testers (`7`, small `of 12`, caption `Testers done`), or for a run with no testers `Quick` with the caption `Mode`; the findings, counted over groups and ungrouped (caption `Findings so far` until the run is over, then `Findings`); the spend (`$0.92`, caption `Spent so far`, then `Spent`).
  - `_reason(run: RunPage) -> str`: `"Failed: <reason>."` for a failed run with a reason, keeping today's rule on the full stop, else empty.
  - `_Tile(persona, description, status, kind, step, actions, steps, findings, live)`. `status` is the status capitalised. `kind` is `ok` for finished, `danger` for failed, `live` for running, else empty. `steps` is `"Not started"` for a waiting tester, else `"14 of 30 steps"`. `findings` is `"No findings"`, `"1 finding"`, or `"3 findings"`. `step` is at most `actions`.
  - `_Problem` gains `summary: str`, the first finding's `actual`, and `kind: str`: `danger` for a blocker, `warn` for a major, else empty.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_figures_of_a_running_run() -> None:          # Running / 7 of 12 / 9, Findings so far / $0.92, Spent so far
def test_a_queued_runs_state_gives_its_place() -> None:   # Waiting, Number 3 in the queue
def test_a_quick_run_shows_its_mode_and_no_testers(client, orchestrator) -> None:
    # the figure "Quick" with "Mode", and no "Testers" heading
def test_a_failed_runs_reason_is_a_notice() -> None:      # "Failed: The run's disk is full." with one full stop
def test_a_tile_says_its_steps_and_findings() -> None:    # "14 of 30 steps", "1 finding", kind "live"
def test_a_tile_never_passes_its_actions() -> None:       # step 31 of 30 gives step 30 and "30 of 30 steps"
def test_a_problem_carries_its_first_findings_actual() -> None:
@pytest.mark.parametrize(("severity", "kind"), [("blocker", "danger"), ("major", "warn"), ("minor", ""), ("cosmetic", "")])
def test_a_severitys_label_has_its_colour(severity, kind) -> None:
def test_the_page_has_the_figures_the_tiles_and_stop(client, orchestrator) -> None:
    # 'class="stats"', '<ul class="testers">', '<progress max="30" value="14"', and Stop the run as 'btn btn-danger'
```

The tests of `_top` and `_tester` go with them.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_web_runs.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement** the functions and the templates from `docs/design/mockups/run.html` and `run-finished.html`. Thumbnails are 160 pixels wide. The note on observations, the `details`, and Hosts keep their words.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_web_runs.py -v`. Expected: PASS.

- [ ] **Step 5: Commit** `Lay out a run's page with its figures, tiles, and findings`

### Task 12: Settings, one section at a time

**Files:**
- Modify: `footfall/web/admin.py` (`settings_page`, `settings_key`, `settings_person`, `_render`), `footfall/web/templates/footfall/settings.html`, `footfall/web/templates/footfall/settings_field.html`
- Test: `tests/test_web_admin.py`

**Interfaces:**
- Produces: `_SECTIONS: Final[dict[str, tuple[str, ...]]]`, from a section to the names it saves: `"runs"` to the five of `_RUNS` and `default_personas`, `"spending"` to the two of `_SPENDING`, and `"records"` to `team` and `retention_days`. `team` is left out for an instance without an organisation. The ids `key` and `people` name the other two forms. A save redirects to `/settings?saved=<id>#<id>`.

- [ ] **Step 1: Write the failing tests**

```python
def changed(orchestrator) -> list[dict[str, str]]:
    return [fields["values"] for operation, fields in orchestrator.calls if operation == "change_settings"]

def test_saving_spending_sends_only_its_two_values(client, orchestrator) -> None:
    # signed in as an admin
    post = {"section": "spending", "run_ceiling_usd": "5", "day_ceiling_usd": "", "model": "claude-fable-5-2", "retention_days": "3"}
    response = client.post("/settings", post)
    assert response["Location"] == "/settings?saved=spending#spending"
    assert changed(orchestrator) == [{"run_ceiling_usd": "5", "day_ceiling_usd": ""}]

def test_saving_runs_sends_its_values_and_the_personas(client, orchestrator) -> None:
def test_saving_records_leaves_out_the_team_without_an_organisation(client, orchestrator) -> None:
@pytest.mark.parametrize("section", ["", "key", "people", "everything"])
def test_a_form_that_names_no_section_saves_nothing(client, orchestrator, section) -> None:
    # 400, "Nothing was saved. Use a section's Save button.", and changed(orchestrator) == []
def test_saved_shows_in_the_saved_section_only(client, orchestrator) -> None:
    # GET /settings?saved=spending: "Saved." inside the Spending section and nowhere else; ?saved=bogus shows none
def test_the_key_and_a_persons_ceiling_return_to_their_sections(client, orchestrator) -> None:
    # /settings?saved=key#key and /settings?saved=people#people
def test_each_section_is_a_row_with_its_own_form(client, orchestrator) -> None:
    # five 'class="settings-section"', a hidden section field in each of runs, spending, and records
```

Existing tests that post the whole form add `"section"`.

- [ ] **Step 2: Run them and see them fail**

Run: `uv run pytest tests/test_web_admin.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement** the sections and the template from `docs/design/mockups/settings.html`. A refusal shows the page with the message at the top, as now, and keeps what was typed in the section sent. The labels, sources, and notes keep their words.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_web_admin.py -v`. Expected: PASS.

- [ ] **Step 5: Commit** `Save each section of Settings on its own`

### Task 13: The audit log

**Files:**
- Modify: `footfall/web/templates/footfall/audit.html`
- Test: `tests/test_web_admin.py`

- [ ] **Step 1: Write the failing test**

```python
def test_the_audit_log_is_one_table_that_stacks_on_a_phone(client, orchestrator) -> None:
    # 'class="data stack"', the time cell 'class="when"', and the what and detail cells 'class="full"'
```

- [ ] **Step 2: Run it and see it fail.** Run: `uv run pytest tests/test_web_admin.py -v -k audit_log_is`. Expected: FAIL.

- [ ] **Step 3: Implement** from `docs/design/mockups/audit.html`.

- [ ] **Step 4: Run it and see it pass.** Expected: PASS.

- [ ] **Step 5: Commit** `Lay out the audit log across the frame`

### Task 14: The pages' documents and a look at each page

**Files:**
- Modify: `docs/configuration.md` where it describes Settings, `AGENTS.md` (the line on where phase 3 stands), `CHANGELOG.md`

- [ ] **Step 1: Write them**

CHANGELOG: "Each section of Settings has its own Save button. Saving one leaves the others as they are." and "The list of runs shows each run's findings." AGENTS.md says the UI pass is merged and authenticator codes come next.

- [ ] **Step 2: Look at every page**

Start the development stack in `deploy/dev/`, sign in, and look at Runs, a run's page, Settings, and the audit log at 1440 and 390 pixels in dark and light, against the mockups. Fix what differs in the task that owns it.

- [ ] **Step 3: Check everything**

Run the voice audit on the changed documents and `uv run pre-commit run --all-files`. Expected: PASS.

- [ ] **Step 4: Commit** `Describe the pages as the UI pass leaves them`

Push and open pull request 7c. Pull requests 7b and 7c are then tried together on the droplet with `footfall update --build`.
