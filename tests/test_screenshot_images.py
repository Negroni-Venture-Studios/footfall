"""The documentation's screenshots: one light and one dark image of each page, each a browser
window 16 wide by 11 high inside the margin for its shadow, and each small enough to commit.
`tests/test_screenshots.py` draws them."""

import struct
from pathlib import Path

from tests.browser_window import ADDRESS, MARGIN, NAMES, SCALE, SHOTS, window_html

THEMES = ("light", "dark")


def png_size(path: Path) -> tuple[int, int]:
    """The width and height a PNG's header gives, read without an imaging library."""
    header = path.read_bytes()[:24]
    assert header[:8] == b"\x89PNG\r\n\x1a\n" and header[12:16] == b"IHDR", path.name
    width, height = struct.unpack(">II", header[16:24])
    return width, height


def test_each_page_has_a_light_and_a_dark_image() -> None:
    assert sorted(path.name for path in SHOTS.glob("*.png")) == sorted(
        f"{name}-{theme}.png" for name in NAMES for theme in THEMES
    )


def test_each_image_is_a_16_by_11_window_in_its_margin() -> None:
    images = list(SHOTS.glob("*.png"))
    assert images
    for path in images:
        width, height = png_size(path)
        assert (width - 2 * MARGIN * SCALE, height - 2 * MARGIN * SCALE) == (2560, 1760), path.name


def test_each_light_image_differs_from_its_dark_one() -> None:
    for name in NAMES:
        light, dark = (SHOTS / f"{name}-{theme}.png" for theme in THEMES)
        assert light.read_bytes() != dark.read_bytes(), name


def test_each_image_is_under_500_kb() -> None:
    images = list(SHOTS.glob("*.png"))
    assert images
    for path in images:
        assert path.stat().st_size < 500 * 1024, path.name


def test_the_window_shows_the_address_and_loads_nothing() -> None:
    html = window_html(b"\x89PNG", "light")
    assert ADDRESS in html
    assert 'data-theme="light"' in html
    assert "data:image/png;base64," in html
    assert "http://" not in html and "https://" not in html
