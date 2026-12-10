"""A browser window drawn around a screenshot of one of Footfall's pages, for the documentation.

The window has a toolbar with three traffic lights, back and forward buttons, and an address
bar holding `ADDRESS`. Its corners are rounded and it casts a soft shadow onto a transparent
background, so the picture sits on GitHub's light and dark pages. The toolbar takes its
colours from Footfall's own stylesheet in the page's theme. The window is drawn in HTML for
Playwright to shoot. Nothing in it is copied from a real browser.

The whole window, toolbar included, is `WIDTH` by `HEIGHT` CSS pixels, 16 wide by 11 high,
the proportions of an empty Safari window. The page inside it is `WIDTH` by
`HEIGHT - TOOLBAR`. Each image is drawn at `SCALE` device pixels for each CSS pixel, with
`MARGIN` CSS pixels on every side for the shadow.
"""

import base64
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parent.parent
SHOTS: Final = ROOT / "docs" / "images" / "screenshots"
STYLESHEET: Final = ROOT / "footfall" / "web" / "static" / "footfall.css"

WIDTH: Final = 1280
HEIGHT: Final = 880
TOOLBAR: Final = 52
MARGIN: Final = 40
SCALE: Final = 2
ADDRESS: Final = "footfall.example.com"
NAMES: Final = ("run", "runs", "settings", "audit", "signin", "setup")

_BACK: Final = (
    '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">'
    '<path d="M10 3 5 8l5 5" fill="none" stroke="currentColor" stroke-width="1.75" '
    'stroke-linecap="round" stroke-linejoin="round"/></svg>'
)
_FORWARD: Final = _BACK.replace("M10 3 5 8l5 5", "M6 3l5 5-5 5")

_STYLE: Final = f"""
html, body {{ margin: 0; padding: 0; background: transparent !important; }}
body {{ width: {WIDTH + 2 * MARGIN}px; height: {HEIGHT + 2 * MARGIN}px; overflow: hidden; }}
.window {{
    position: absolute; left: {MARGIN}px; top: {MARGIN}px;
    width: {WIDTH}px; height: {HEIGHT}px; overflow: hidden;
    border-radius: 12px; background: var(--bg);
    box-shadow: 0 0 0 1px var(--border), 0 10px 26px rgb(0 0 0 / var(--shadow));
}}
:root {{ --shadow: 0.45; }}
:root[data-theme="light"] {{ --shadow: 0.22; }}
.toolbar {{
    box-sizing: border-box; height: {TOOLBAR}px; display: flex; align-items: center;
    gap: 14px; padding: 0 18px; background: var(--tint);
    border-bottom: 1px solid var(--border); color: var(--text-3);
    font-family: var(--font); font-size: 13px;
}}
.lights {{ display: flex; gap: 8px; }}
.lights span {{ width: 12px; height: 12px; border-radius: 50%; }}
.lights span:nth-child(1) {{ background: #ff5f57; }}
.lights span:nth-child(2) {{ background: #febc2e; }}
.lights span:nth-child(3) {{ background: #28c840; }}
.arrows {{ display: flex; gap: 6px; margin-left: 10px; }}
.address {{
    box-sizing: border-box; height: 30px; width: 520px; margin: 0 auto;
    display: flex; align-items: center; justify-content: center;
    background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
    color: var(--text-2);
}}
.balance {{ width: 104px; }}
.page {{ display: block; width: {WIDTH}px; height: {HEIGHT - TOOLBAR}px; }}
"""


def window_html(shot: bytes, theme: str) -> str:
    """A page that draws the screenshot `shot`, a PNG, inside the window in `theme`."""
    image = base64.b64encode(shot).decode("ascii")
    return (
        f'<!doctype html><html lang="en-GB" data-theme="{theme}"><head><meta charset="utf-8">'
        f'<link rel="stylesheet" href="{STYLESHEET.as_uri()}"><style>{_STYLE}</style></head>'
        '<body><div class="window"><div class="toolbar">'
        '<div class="lights"><span></span><span></span><span></span></div>'
        f'<div class="arrows">{_BACK}{_FORWARD}</div>'
        f'<div class="address">{ADDRESS}</div><div class="balance"></div></div>'
        f'<img class="page" alt="" src="data:image/png;base64,{image}"></div></body></html>'
    )
