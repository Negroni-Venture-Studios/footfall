"""The mockups' images and the script that renders them.

docs/design/render.py draws each mockup in docs/design/mockups/ as a light and a dark
PNG in docs/images/mockups/. The pages are drawn 1440 and 390 pixels wide; the two
mockups for phase 5 keep their one width of 1044. Run it after changing a mockup.
"""

import html.parser
import importlib.util
import pathlib
import re
import struct

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("render_mockups", ROOT / "docs/design/render.py")
assert SPEC is not None and SPEC.loader is not None
render = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(render)

MOCKUPS = sorted((ROOT / "docs/design/mockups").glob("*.html"))
PHASE_5 = ("live-run-device-wall", "summary-report")


def png_size(path: pathlib.Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n", f"{path} is not a PNG"
    width, height = struct.unpack(">II", head[16:24])
    return width, height


def test_there_are_mockups() -> None:
    assert MOCKUPS


def test_the_phase_5_mockups_keep_their_width() -> None:
    assert all(render.widths_of(stem) == (1044,) for stem in PHASE_5)


def test_the_page_mockups_are_drawn_wide_and_narrow() -> None:
    assert render.widths_of("runs") == (1440, 390)
    assert render.SCALES == {1044: 2, 1440: 1, 390: 1}


def test_an_image_is_named_by_its_width_unless_it_has_only_one() -> None:
    assert render.image_name("runs", 390, "dark") == "runs-390-dark.png"
    assert render.image_name("summary-report", 1044, "light") == "summary-report-light.png"


@pytest.mark.parametrize("source", MOCKUPS, ids=lambda p: p.stem)
def test_each_mockup_has_an_image_at_each_width_and_scheme(source: pathlib.Path) -> None:
    for width in render.widths_of(source.stem):
        for scheme in ("light", "dark"):
            image = ROOT / "docs/images/mockups" / render.image_name(source.stem, width, scheme)
            assert png_size(image)[0] == width * render.SCALES[width]


async def test_render_writes_both_schemes_at_double_width(tmp_path: pathlib.Path) -> None:
    page = tmp_path / "plain.html"
    page.write_text(
        "<!doctype html><style>body{background:#fff}"
        "@media (prefers-color-scheme:dark){body{background:#000}}</style><p>Plain</p>"
    )
    written = await render.render([page], tmp_path / "out", widths=lambda _: (1044,))
    assert sorted(p.name for p in written) == ["plain-dark.png", "plain-light.png"]
    assert all(png_size(p)[0] == 2088 for p in written)
    assert written[0].read_bytes() != written[1].read_bytes()


async def test_render_names_each_width_when_a_page_has_two(tmp_path: pathlib.Path) -> None:
    page = tmp_path / "plain.html"
    page.write_text("<!doctype html><p>Plain</p>")
    written = await render.render([page], tmp_path / "out", widths=lambda _: (1440, 390))
    sizes = {p.name: png_size(p)[0] for p in written}
    assert sizes == {
        "plain-1440-light.png": 1440,
        "plain-1440-dark.png": 1440,
        "plain-390-light.png": 390,
        "plain-390-dark.png": 390,
    }


async def test_render_logo_draws_a_tile_as_a_square_png(tmp_path: pathlib.Path) -> None:
    tile = tmp_path / "tile.svg"
    tile.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">'
        '<rect width="200" height="200" fill="#FF6200"/></svg>'
    )
    drawn = await render.render_logo(tile, tmp_path / "out" / "tile.png", size=300)
    assert drawn == tmp_path / "out" / "tile.png"
    assert png_size(drawn) == (300, 300)


PAGE_MOCKUPS = [p for p in MOCKUPS if p.stem not in PHASE_5]
SIGNED_OUT = ("signin", "consent", "consent-local")


@pytest.mark.parametrize(
    "source", [p for p in PAGE_MOCKUPS if p.stem not in SIGNED_OUT], ids=lambda p: p.stem
)
def test_every_signed_in_mockup_has_the_tokens_tab(source: pathlib.Path) -> None:
    text = source.read_text()
    nav = text.split('<nav class="tabs"', 1)[1].split("</nav>", 1)[0]
    runs = nav.index('<a href="runs.html"')
    tokens = nav.index('<a href="tokens.html"')
    settings = nav.find('<a href="settings.html"')
    assert runs < tokens
    assert settings == -1 or tokens < settings


@pytest.mark.parametrize("source", PAGE_MOCKUPS, ids=lambda p: p.stem)
def test_no_mockup_has_a_script_or_a_style_attribute(source: pathlib.Path) -> None:
    text = source.read_text()
    assert "<script" not in text
    assert "<style" not in text
    assert not re.search(r"\sstyle\s*=", text)


async def test_no_page_mockup_scrolls_sideways_on_a_phone() -> None:
    wide: dict[str, int] = {}
    async with render.async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            for source in PAGE_MOCKUPS:
                page = await browser.new_page(viewport={"width": 390, "height": 800})
                await page.route("**/*", render._local_only)
                await page.goto(source.resolve().as_uri())
                width = await page.evaluate("document.documentElement.scrollWidth")
                # A box that scrolls on its own, such as .table-wrap, keeps the page 390
                # wide while its content runs off the side, so each box is measured too.
                # The strip of screenshots scrolls on purpose. A stacked table hides its
                # header row in a box one pixel wide.
                inner = await page.evaluate(
                    """() => [...document.querySelectorAll("body *")]
                        .filter((el) => !["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName))
                        .filter((el) => !el.classList.contains("shots"))
                        .filter((el) => el.clientWidth > 1)
                        .filter((el) => getComputedStyle(el).overflowX !== "visible")
                        .map((el) => el.scrollWidth - el.clientWidth)
                        .reduce((most, over) => Math.max(most, over), 0)"""
                )
                await page.close()
                if width > 390 or inner > 1:
                    wide[source.stem] = max(width, 390 + inner)
        finally:
            await browser.close()
    assert wide == {}


async def test_a_long_name_in_a_table_wraps_on_a_phone() -> None:
    """Token names, repositories, and run ids sit in monospaced cells. A long one with no
    hyphen must wrap, or the table runs off the side of its box."""
    wide: dict[str, int] = {}
    async with render.async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            for source in PAGE_MOCKUPS:
                if '<table class="data' not in source.read_text():
                    continue
                page = await browser.new_page(viewport={"width": 390, "height": 800})
                await page.route("**/*", render._local_only)
                await page.goto(source.resolve().as_uri())
                over = await page.evaluate(
                    """() => {
                        for (const el of document.querySelectorAll("table.data .mono")) {
                            el.textContent = "nightly_".repeat(10);
                        }
                        return [...document.querySelectorAll(".table-wrap")]
                            .map((el) => el.scrollWidth - el.clientWidth)
                            .reduce((most, over) => Math.max(most, over), 0);
                    }"""
                )
                await page.close()
                if over > 1:
                    wide[source.stem] = over
        finally:
            await browser.close()
    assert wide == {}


class Inputs(html.parser.HTMLParser):
    """Every input, select, and textarea in a page, with its attributes."""

    def __init__(self) -> None:
        super().__init__()
        self.fields: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("input", "select", "textarea"):
            self.fields.append(dict(attrs))


def fields_of(text: str) -> list[dict[str, str | None]]:
    parser = Inputs()
    parser.feed(text)
    return parser.fields


class Buttons(html.parser.HTMLParser):
    """Every button in a page: its attributes and its text."""

    def __init__(self) -> None:
        super().__init__()
        self.buttons: list[tuple[dict[str, str | None], str]] = []
        self._open: dict[str, str | None] | None = None
        self._text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "button":
            self._open, self._text = dict(attrs), ""

    def handle_data(self, data: str) -> None:
        if self._open is not None:
            self._text += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "button" and self._open is not None:
            self.buttons.append((self._open, self._text.strip()))
            self._open = None


def button(text: str, label: str) -> dict[str, str | None]:
    parser = Buttons()
    parser.feed(text)
    found = [attrs for attrs, words in parser.buttons if words == label]
    assert len(found) == 1, label
    return found[0]


def repository_fields(form: str) -> list[dict[str, str | None]]:
    return [f for f in fields_of(form) if f.get("name") == "repositories"]


def runs_form_repositories() -> list[str]:
    text = (ROOT / "docs/design/mockups/runs.html").read_text()
    select = text.split('<select id="repository"', 1)[1].split("</select>", 1)[0]
    return re.findall(r"<option[^>]*>([^<]+)</option>", select)


def test_the_tokens_page_lists_tokens_and_clients_and_makes_tokens() -> None:
    text = (ROOT / "docs/design/mockups/tokens.html").read_text()
    for heading in ("Agent tokens", "Approved clients", "Make a token"):
        assert re.search(rf"<h2[^>]*>{heading}</h2>", text), heading
    form = text.split('<form class="form" method="post" action="/tokens">', 1)[1].split(
        "</form>", 1
    )[0]
    names = {f.get("name") for f in fields_of(form)}
    assert {"name", "scope", "repositories", "expires", "allowance"} <= names
    assert text.count(">Revoke</button>") == 5
    assert '<td data-label="Returns to"><span class="mono">claude.ai</span></td>' in text
    assert "All you can read" not in text


@pytest.mark.parametrize("page", ["tokens", "consent", "consent-local"])
def test_repositories_are_checkboxes_and_none_ticked_means_every_one(page: str) -> None:
    """A radio for "every repository" beside live checkboxes would let someone tick snug
    and still get a token for every repository."""
    text = (ROOT / f"docs/design/mockups/{page}.html").read_text()
    form = text.split('<form class="form"', 1)[1].split("</form>", 1)[0]
    fields = repository_fields(form)
    assert {f.get("type") for f in fields} == {"checkbox"}
    assert [f.get("value") for f in fields] == runs_form_repositories()
    assert "None ticked means every repository you can read." in form


def test_a_new_token_is_shown_once_in_a_field_a_person_can_copy() -> None:
    text = (ROOT / "docs/design/mockups/tokens-made.html").read_text()
    shown = [f for f in fields_of(text) if "readonly" in f]
    assert len(shown) == 1
    assert "mono-input" in (shown[0].get("class") or "").split()
    value = shown[0].get("value") or ""
    assert re.fullmatch(r"footfall_[A-Za-z0-9_-]{43}", value)
    body = value.removeprefix("footfall_")
    assert any(body == (body[:n] * 43)[:43] for n in range(3, 11))
    assert text.count(value) == 1
    assert value not in (ROOT / "docs/design/mockups/tokens.html").read_text()
    assert "Copy it now. Footfall keeps only a digest and cannot show it again." in text


@pytest.mark.parametrize(
    ("page", "heading", "name"),
    [
        ("consent", 'Connect <span class="mono">claude.ai</span> to Footfall', "Claude"),
        ("consent-local", "Connect an app on this computer to Footfall", "Claude Code"),
    ],
)
def test_the_consent_page_heads_with_where_the_client_returns(
    page: str, heading: str, name: str
) -> None:
    """A client chooses its own name, so the heading gives the host it returns to and the
    page says the name is the client's own."""
    text = (ROOT / f"docs/design/mockups/{page}.html").read_text()
    assert f"<h1>{heading}</h1>" in text
    assert f"It calls itself {name}." in text
    assert "It asks to start and read runs as aallan." in text
    assert '<nav class="tabs"' not in text
    fields = fields_of(text)
    assert {"scope", "repositories", "allowance"} <= {f.get("name") for f in fields}
    assert [f.get("value") for f in fields if f.get("name") == "allowance"] == ["5.00"]


@pytest.mark.parametrize("page", ["consent", "consent-local"])
def test_deny_sends_no_allow_and_approve_sends_one_django_reads_as_true(page: str) -> None:
    """django-oauth-toolkit's form reads allow with a BooleanField, which takes every
    string but "false" and "0" as true. A Deny that sent allow=no would approve."""
    text = (ROOT / f"docs/design/mockups/{page}.html").read_text()
    deny = button(text, "Deny")
    assert deny.get("class") == "btn"
    assert "name" not in deny
    approve = button(text, "Approve")
    assert approve.get("class") == "btn btn-primary"
    assert approve.get("name") == "allow"
    assert (approve.get("value") or "").lower() not in ("", "false", "0")


def test_a_run_awaiting_approval_offers_approve_and_drop() -> None:
    text = (ROOT / "docs/design/mockups/run-awaiting.html").read_text()
    assert '<span class="label label-warn">Awaiting approval</span>' in text
    assert re.search(r'<h2 id="approval-h">Waiting for your approval</h2>', text)
    assert "The run's estimate of $6.00 is above the token's allowance of $5.00." in text
    assert "You have spent $2.40 today." in text
    assert "Footfall cancels it at 15:02 UTC on 11 December if nobody approves it." in text
    assert re.search(r'<button class="btn btn-primary"[^>]*>Approve the run</button>', text)
    assert re.search(r'<button class="btn btn-danger"[^>]*>Drop the run</button>', text)


def test_the_runs_list_says_how_each_run_was_started() -> None:
    text = (ROOT / "docs/design/mockups/runs.html").read_text()
    assert 'with <span class="mono">ci-checks</span>' in text
    assert "through Claude" in text
    assert text.count(">Awaiting approval</span>") == 1


def test_the_sample_data_agrees_across_pages() -> None:
    """The pages show one moment, just after 15:02 UTC on 10 December 2026."""
    runs = (ROOT / "docs/design/mockups/runs.html").read_text()
    for row in runs.split("<tr>")[2:]:
        if ">Running</span>" in row:
            assert '<td class="when">10 Dec' in row
    settings = (ROOT / "docs/design/mockups/settings.html").read_text()
    aallan = settings.split('<th scope="row" class="full">aallan</th>', 1)[1].split("</tr>", 1)[0]
    assert '<td class="r" data-label="Today">$2.40</td>' in aallan
    assert "10 Dec" in "".join(r for r in runs.split("<tr>") if "aallan" in r and "Finished" in r)
    tokens = (ROOT / "docs/design/mockups/tokens.html").read_text()
    snug_review = tokens.split(">snug-review</th>", 1)[1].split("</tr>", 1)[0]
    assert snug_review.count('<span class="mono">') == 1


@pytest.mark.parametrize(
    ("page", "testers"), [("run", 12), ("run-finished", 12), ("run-awaiting", 6)]
)
def test_each_run_lists_every_tester(page: str, testers: int) -> None:
    text = (ROOT / f"docs/design/mockups/{page}.html").read_text()
    assert text.count('<li class="tester') == testers


def test_settings_has_the_agents_section() -> None:
    text = (ROOT / "docs/design/mockups/settings.html").read_text()
    assert text.index('id="spending"') < text.index('id="agents"')
    agents = text.split('id="agents"', 1)[1].split("</section>", 1)[0]
    fields = {f.get("name"): f for f in fields_of(agents)}
    assert {"default_allowance_usd", "allowance_cap_usd", "allowed_clients"} <= set(fields)
    assert '<textarea class="mono-input" id="allowed_clients" name="allowed_clients"' in agents
    ceiling = [f for f in fields_of(text) if f.get("name") == "run_ceiling_usd"]
    assert [f.get("value") for f in ceiling] == ["10.00"]


def test_the_allowed_clients_hint_says_which_apps_claude_ai_covers() -> None:
    """An admin who lists claude.ai should know it lets in Claude Desktop and Claude Code too."""
    text = (ROOT / "docs/design/mockups/settings.html").read_text()
    hint = text.split('id="allowed_clients-source">', 1)[1].split("</p>", 1)[0]
    words = re.sub(r"<[^>]+>", "", hint)
    assert "claude.ai covers Claude Code and Claude's web, desktop, and mobile apps." in words


IMAGES = sorted((ROOT / "docs/images/mockups").glob("*.png"))


@pytest.mark.parametrize("image", IMAGES, ids=lambda p: p.name)
def test_each_image_is_under_the_repositorys_500_kb_limit(image: pathlib.Path) -> None:
    assert image.stat().st_size <= 500 * 1024
