"""Draw each mockup in docs/design/mockups/ as a light and a dark PNG.

The images in docs/images/mockups/ come from this script. Run it after changing a
mockup:

    uv run python docs/design/render.py

Headless Chromium draws each page once for each colour scheme at each of its widths. The
pages are drawn 1440 CSS pixels wide and 390 wide, the width of a phone, at one device
pixel each, which keeps every image under the repository's limit of 500 KB. The two
mockups for phase 5 are drawn only 1044 wide, at two. A mockup may load
nothing from the network.

It also draws the logo's Campari tile as a PNG 512 pixels square, for the GitHub App's
settings, which take no SVG.
"""

import asyncio
import pathlib
from collections.abc import Callable, Iterable

from playwright.async_api import Route, async_playwright

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCES = ROOT / "docs" / "design" / "mockups"
OUT = ROOT / "docs" / "images" / "mockups"
PAGE_WIDTHS = (1440, 390)
WIDTHS = {"live-run-device-wall": (1044,), "summary-report": (1044,)}
SCALES = {1044: 2, 1440: 1, 390: 1}
LOGO_SOURCE = ROOT / "docs" / "design" / "logo" / "footfall-icon-campari.svg"
LOGO = LOGO_SOURCE.with_suffix(".png")


def widths_of(stem: str) -> tuple[int, ...]:
    """The widths, in CSS pixels, at which the mockup named `stem` is drawn."""
    return WIDTHS.get(stem, PAGE_WIDTHS)


def _name(stem: str, width: int, scheme: str, only_width: bool) -> str:
    return f"{stem}-{scheme}.png" if only_width else f"{stem}-{width}-{scheme}.png"


def image_name(stem: str, width: int, scheme: str) -> str:
    """The image's file name: NAME-SCHEME.png for a mockup with one width, else
    NAME-WIDTH-SCHEME.png."""
    return _name(stem, width, scheme, len(widths_of(stem)) == 1)


async def _local_only(route: Route) -> None:
    if route.request.url.startswith("file:"):
        await route.continue_()
    else:
        await route.abort()


async def render(
    sources: Iterable[pathlib.Path],
    out: pathlib.Path,
    widths: Callable[[str], tuple[int, ...]] = widths_of,
) -> list[pathlib.Path]:
    """Write a light and a dark image into `out` for each source at each of its widths,
    and return them."""
    out.mkdir(parents=True, exist_ok=True)
    written: list[pathlib.Path] = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            for source in sources:
                sizes = widths(source.stem)
                for width in sizes:
                    for scheme in ("light", "dark"):
                        page = await browser.new_page(
                            viewport={"width": width, "height": 400},
                            device_scale_factor=SCALES[width],
                            color_scheme=scheme,
                        )
                        await page.route("**/*", _local_only)
                        await page.goto(source.resolve().as_uri())
                        path = out / _name(source.stem, width, scheme, len(sizes) == 1)
                        await page.screenshot(path=path, full_page=True)
                        await page.close()
                        written.append(path)
        finally:
            await browser.close()
    return written


async def render_logo(source: pathlib.Path, path: pathlib.Path, size: int = 512) -> pathlib.Path:
    """Draw the SVG `source`, which fills its viewport, as a PNG `size` pixels square."""
    path.parent.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": size, "height": size})
            await page.route("**/*", _local_only)
            await page.goto(source.resolve().as_uri())
            await page.screenshot(path=path)
        finally:
            await browser.close()
    return path


def main() -> None:
    for path in asyncio.run(render(sorted(SOURCES.glob("*.html")), OUT)):
        print(path.relative_to(ROOT))
    print(asyncio.run(render_logo(LOGO_SOURCE, LOGO)).relative_to(ROOT))


if __name__ == "__main__":
    main()
