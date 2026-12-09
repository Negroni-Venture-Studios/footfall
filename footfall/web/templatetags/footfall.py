"""Template tags for Footfall's inline SVG: Phosphor icons and the logo's tile."""

import re
from functools import cache
from pathlib import Path
from typing import Final

from django import template
from django.utils.safestring import SafeString, mark_safe

register = template.Library()

_STATIC: Final = Path(__file__).resolve().parent.parent / "static"
_NAME: Final = re.compile(r"^[a-z0-9-]+$")


@cache
def _read(relative: str) -> str:
    return (_STATIC / relative).read_text(encoding="utf-8").strip()


@register.simple_tag
def icon(name: str, extra_class: str = "") -> SafeString:
    """A Phosphor icon, or the GitHub mark, inline and coloured by the text around it."""
    if not _NAME.match(name) or (extra_class and not _NAME.match(extra_class)):
        raise template.TemplateSyntaxError(f"Bad icon name or class: {name!r} {extra_class!r}")
    classes = f"icon {extra_class}".strip()
    svg = _read(f"icons/{name}.svg").replace(
        "<svg ", f'<svg class="{classes}" aria-hidden="true" focusable="false" ', 1
    )
    if 'fill="' not in svg.split(">", 1)[0]:
        svg = svg.replace("<svg ", '<svg fill="currentColor" ', 1)
    return mark_safe(svg)  # noqa: S308 - Footfall's own files, never what a person sent


@register.simple_tag
def logo_tile() -> SafeString:
    """The logo's tile, inline: the glyph on a Campari square that the stylesheet colours."""
    glyph = _read("footfall-glyph.svg")
    inner = glyph.split(">", 1)[1].rsplit("</svg>", 1)[0]
    inner = re.sub(r"<!--.*?-->", "", inner, flags=re.S).strip()
    return mark_safe(  # noqa: S308 - Footfall's own file, never what a person sent
        '<svg class="brand-tile" viewBox="0 0 200 200" aria-hidden="true" focusable="false">'
        '<rect class="tile" width="200" height="200"/>' + inner + "</svg>"
    )
