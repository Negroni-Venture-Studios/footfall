"""Footfall's logo: two footprints and the Negroni sparkle on a 200 by 200 grid.

The files are in docs/design/logo/. The glyph takes `currentColor`; each tile puts it on
one of the brand's colours, and the favicon is the footprints alone on Campari.
"""

import pathlib
import re
import struct

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOGO = ROOT / "docs/design/logo"
TILES = {
    "campari": ("#FF6200", "#FFE2CE"),
    "vermouth": ("#1A0B00", "#FF6200"),
    "citrus": ("#FFAB1A", "#1A0B00"),
}
SHAPE = re.compile(r"<(?:path|ellipse)\b[^>]*>")


def shapes(svg: str) -> list[str]:
    """The `<path>` and `<ellipse>` elements, as written."""
    return SHAPE.findall(svg)


def glyph() -> str:
    return (LOGO / "footfall-glyph.svg").read_text()


def test_the_glyph_is_two_footprints_and_the_sparkle() -> None:
    svg = glyph()
    assert 'viewBox="0 0 200 200"' in svg
    assert 'fill="currentColor"' in svg
    kinds = [s.split()[0] for s in shapes(svg)]
    assert kinds == ["<path", "<ellipse", "<ellipse", "<ellipse", "<ellipse"]


@pytest.mark.parametrize("name", TILES)
def test_each_tile_holds_the_glyph_in_its_colours(name: str) -> None:
    tile = (LOGO / f"footfall-icon-{name}.svg").read_text()
    back, colour = TILES[name]
    assert f'fill="{back}"' in tile
    assert f'fill="{colour}"' in tile
    assert shapes(tile) == shapes(glyph())


def test_the_favicon_has_the_footprints_and_no_sparkle() -> None:
    favicon = (LOGO / "favicon.svg").read_text()
    assert [s.split()[0] for s in shapes(favicon)] == ["<ellipse"] * 4
    assert shapes(favicon) == shapes(glyph())[1:]
    assert 'fill="#FF6200"' in favicon


def test_every_logo_file_is_a_standalone_svg() -> None:
    files = sorted(LOGO.glob("*.svg"))
    assert len(files) == 5
    for path in files:
        svg = path.read_text().strip()
        assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"')
        assert svg.endswith("</svg>") and svg.count("<svg") == 1, path.name
        assert all(shape.endswith("/>") for shape in shapes(svg)), path.name


def test_the_mockups_draw_the_logos_glyph() -> None:
    page = (ROOT / "docs/design/mockups/runs.html").read_text()
    tile = page.split('<svg class="brand-tile"', 1)[1].split("</svg>", 1)[0]
    assert shapes(tile) == shapes(glyph())


def test_the_apps_logo_is_a_png_of_the_campari_tile_that_github_takes() -> None:
    """GitHub's App settings take a PNG, JPG, or GIF under 1 MB for the logo, at least 200
    pixels square. Its manifest takes no picture, so the deployer uploads this one."""
    png = LOGO / "footfall-icon-campari.png"
    head = png.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", head[16:24]) == (512, 512)
    assert png.stat().st_size < 1024 * 1024
