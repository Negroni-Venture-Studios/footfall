"""What the header and footer of every page need: the theme, the person signed in, the tab,
and the release. The theme is a cookie, so that pages need no JavaScript to draw it."""

import unicodedata
from typing import Final
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_http_methods

import footfall
from footfall.orchestrator.client import PersonAccess
from footfall.web.pages import redirect

THEMES: Final = ("dark", "light", "system")
THEME_COOKIE: Final = "__Host-footfall-theme"
_NEXT: Final = {"dark": "light", "light": "system", "system": "dark"}
_ICONS: Final = {"dark": "moon", "light": "sun", "system": "circle-half"}
_YEAR: Final = 365 * 24 * 60 * 60
_PATH_MOST: Final = 4096
_TABS: Final = ("runs", "tokens", "settings", "audit")
# The addresses that act on what GitHub sent once. Drawing one again would act again, and its
# query holds GitHub's one-use code, which no page shows.
_ONCE: Final = ("/signin/callback", "/setup/app", "/setup/installed")

# Who `current_person` found for each request, for the header. The person is kept only while
# the request is, so the header asks the orchestrator nothing more.
_viewers: WeakKeyDictionary[HttpRequest, PersonAccess] = WeakKeyDictionary()


def theme_of(request: HttpRequest) -> str:
    """The theme the cookie holds, or dark for a cookie that holds anything else."""
    theme = request.COOKIES.get(THEME_COOKIE, "")
    return theme if theme in THEMES else "dark"


def next_theme(theme: str) -> str:
    """The theme the toggle moves to: dark, then light, then the system's, then dark."""
    return _NEXT[theme]


def remember(request: HttpRequest, person: PersonAccess) -> None:
    _viewers[request] = person


def viewer(request: HttpRequest) -> PersonAccess | None:
    return _viewers.get(request)


def local_path(text: str) -> str:
    """`text` when it is a path on Footfall of at most 4,096 characters, and `/` for anything
    else: an address on another host, a path that a browser reads as one (it takes a backslash
    for a slash, and drops a tab or a line break), or one too long. Django's own check refuses
    anything over 2,048 characters, which is less than a consent request may need."""
    if (
        len(text) > _PATH_MOST
        or not text.startswith("/")
        or text.startswith("//")
        or "\\" in text
        or any(unicodedata.category(character).startswith("C") for character in text)
    ):
        return "/"
    try:
        parts = urlsplit(text)
    except ValueError:
        return "/"
    return "/" if parts.scheme or parts.netloc else text


def tab_of(path: str) -> str:
    """The tab a page sits under, or nothing for a page under none."""
    first = path.strip("/").split("/", 1)[0]
    return first if first in _TABS else ""


def back_to(request: HttpRequest) -> str:
    """Where the theme toggle leads back to. A page that a GET drew is drawn again. A page that
    a POST drew leads to its tab's page, or home under no tab, because a GET of its address
    is refused or acts again. So does a page that acted on what GitHub sent."""
    if request.method in ("GET", "HEAD") and request.path not in _ONCE:
        return request.get_full_path()
    tab = tab_of(request.path)
    return f"/{tab}" if tab else "/"


def chrome(request: HttpRequest) -> dict[str, object]:
    """The context processor that gives every template what the header and footer draw."""
    theme = theme_of(request)
    return {
        "theme": theme,
        "theme_icon": _ICONS[theme],
        "viewer": viewer(request),
        "tab": tab_of(request.path),
        "back": back_to(request),
        "release": footfall.__version__,
    }


@require_http_methods(["POST"])
def theme(request: HttpRequest) -> HttpResponse:
    """Move to the next theme and go back to the page the toggle was on. A `next` that leads
    off Footfall leads home."""
    response = redirect(local_path(request.POST.get("next", "")), status=303)
    response.set_cookie(
        THEME_COOKIE,
        next_theme(theme_of(request)),
        max_age=_YEAR,
        path="/",
        secure=True,
        httponly=True,
        samesite="Lax",
    )
    return response
