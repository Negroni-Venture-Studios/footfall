"""The mockups' images and the script that renders them.

docs/design/render.py draws each mockup in docs/design/mockups/ as a light and a dark
PNG in docs/images/mockups/. The pages are drawn 1440 and 390 pixels wide; the two
mockups for phase 5 keep their one width of 1044. Run it after changing a mockup.
"""

import importlib.util
import pathlib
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


IMAGES = sorted((ROOT / "docs/images/mockups").glob("*.png"))


@pytest.mark.parametrize("image", IMAGES, ids=lambda p: p.name)
def test_each_image_is_under_the_repositorys_500_kb_limit(image: pathlib.Path) -> None:
    assert image.stat().st_size <= 500 * 1024
