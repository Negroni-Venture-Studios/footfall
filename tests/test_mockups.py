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
SIGNED_OUT = ("signin", "consent")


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
    assert ' style="' not in text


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
                await page.close()
                if width > 390:
                    wide[source.stem] = width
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


def test_a_new_token_is_shown_once_in_a_field_a_person_can_copy() -> None:
    text = (ROOT / "docs/design/mockups/tokens-made.html").read_text()
    shown = [f for f in fields_of(text) if "readonly" in f]
    assert len(shown) == 1
    assert "mono-input" in (shown[0].get("class") or "").split()
    value = shown[0].get("value") or ""
    assert re.fullmatch(r"footfall_[A-Za-z0-9_-]{43}", value)
    body = value.removeprefix("footfall_")
    assert any(body == (body[:n] * 43)[:43] for n in range(3, 11))
    assert "Copy it now. Footfall keeps only a digest and cannot show it again." in text


def test_the_consent_page_names_the_client_and_where_it_returns() -> None:
    text = (ROOT / "docs/design/mockups/consent.html").read_text()
    assert "Connect Claude to Footfall" in text
    assert '<span class="mono">claude.ai</span>' in text
    assert '<nav class="tabs"' not in text
    fields = fields_of(text)
    assert {"scope", "repositories", "allowance"} <= {f.get("name") for f in fields}
    assert [f.get("value") for f in fields if f.get("name") == "allowance"] == ["5.00"]
    assert re.search(r'<button class="btn btn-primary"[^>]*>Approve</button>', text)
    assert re.search(r'<button class="btn"[^>]*>Deny</button>', text)


def test_a_run_awaiting_approval_offers_approve_and_drop() -> None:
    text = (ROOT / "docs/design/mockups/run-awaiting.html").read_text()
    assert '<span class="label label-warn">Awaiting approval</span>' in text
    assert "Its estimate of $6.00 is above the token's allowance of $5.00." in text
    assert "You have spent $2.40 today." in text
    assert "Footfall cancels it at 15:02 UTC on 11 December if nobody approves it." in text
    assert re.search(r'<button class="btn btn-primary"[^>]*>Approve the run</button>', text)
    assert re.search(r'<button class="btn btn-danger"[^>]*>Drop the run</button>', text)


def test_the_runs_list_says_how_each_run_was_started() -> None:
    text = (ROOT / "docs/design/mockups/runs.html").read_text()
    assert 'with <span class="mono">ci-checks</span>' in text
    assert "through Claude" in text
    assert text.count(">Awaiting approval</span>") == 1


def test_settings_has_the_agents_section() -> None:
    text = (ROOT / "docs/design/mockups/settings.html").read_text()
    assert text.index('id="spending"') < text.index('id="agents"')
    agents = text.split('id="agents"', 1)[1].split("</section>", 1)[0]
    fields = {f.get("name"): f for f in fields_of(agents)}
    assert {"default_allowance_usd", "allowance_cap_usd", "allowed_clients"} <= set(fields)
    assert '<textarea id="allowed_clients" name="allowed_clients"' in agents
    ceiling = [f for f in fields_of(text) if f.get("name") == "run_ceiling_usd"]
    assert [f.get("value") for f in ceiling] == ["10.00"]


IMAGES = sorted((ROOT / "docs/images/mockups").glob("*.png"))


@pytest.mark.parametrize("image", IMAGES, ids=lambda p: p.name)
def test_each_image_is_under_the_repositorys_500_kb_limit(image: pathlib.Path) -> None:
    assert image.stat().st_size <= 500 * 1024
