"""The web process's views, which are synchronous: Django's ASGI handler runs them in a thread."""

from contextlib import suppress
from functools import cache
from pathlib import Path
from typing import Final

from asgiref.sync import async_to_sync
from django.db import DatabaseError, connection
from django.http import Http404, HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from footfall.orchestrator.client import OrchestratorError
from footfall.web import chrome, orchestrator
from footfall.web.pages import page, redirect
from footfall.web.signin import current_person

TEXT = "text/plain; charset=utf-8"


@csrf_exempt  # it acts on no method, so CSRF protects nothing, and a POST is 405, not 403
@require_http_methods(["GET", "HEAD"])
def health(request: HttpRequest) -> HttpResponse:
    """Say whether the web database is there and migrated, which `footfall web` sees to before
    it serves: a request never makes it. `footfall doctor` reads this through Caddy."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM django_migrations LIMIT 1")
            cursor.fetchall()
    except DatabaseError:
        response = HttpResponse("the database is not ready\n", content_type=TEXT, status=503)
    else:
        response = HttpResponse("ok\n", content_type=TEXT)
    response["Cache-Control"] = "no-store"
    return response


STATIC = Path(__file__).parent / "static"

# The files served under /static/, each with its content type. Nothing else in the folder is
# served: the licence texts, the icons, and the logo's glyph, which the templates draw inline,
# stay on the disk.
ASSETS: Final[dict[str, tuple[str, str]]] = {
    "footfall.css": ("footfall.css", "text/css; charset=utf-8"),
    "fonts/Geist-Variable.woff2": ("fonts/Geist-Variable.woff2", "font/woff2"),
    "fonts/GeistMono-Variable.woff2": ("fonts/GeistMono-Variable.woff2", "font/woff2"),
}


@cache
def _read(relative: str) -> bytes:
    return (STATIC / relative).read_bytes()


def _serve(relative: str, kind: str) -> HttpResponse:
    response = HttpResponse(_read(relative), content_type=kind)
    response["Cache-Control"] = "public, max-age=3600"
    return response


@require_http_methods(["GET", "HEAD"])
def asset(request: HttpRequest, name: str) -> HttpResponse:
    if name not in ASSETS:
        raise Http404
    return _serve(*ASSETS[name])


@require_http_methods(["GET", "HEAD"])
def favicon(request: HttpRequest) -> HttpResponse:
    return _serve("favicon.svg", "image/svg+xml")


def root(request: HttpRequest) -> HttpResponse:
    """Runs, for a signed-in person. Before the App is installed the way on is the setup
    page, and for anyone else it is signing in."""
    if not async_to_sync(orchestrator.connect().github)().installed:
        return redirect("/setup")
    if current_person(request) is None:
        return redirect("/signin")
    return redirect("/runs")


def not_found(request: HttpRequest, exception: Exception) -> HttpResponse:
    """The page for an address with nothing at it. A person signed in keeps the header. The
    view may already have asked who they are; otherwise this asks, and an orchestrator that
    cannot answer leaves the page without the header."""
    if chrome.viewer(request) is None:
        with suppress(OrchestratorError):
            current_person(request)
    return page(request, "footfall/not_found.html", status=404)


def csrf_failure(request: HttpRequest, reason: str = "") -> HttpResponse:
    """The page for a form that came without its token. A person signed in keeps the
    header. Django calls this view from its CSRF middleware, where an orchestrator that
    cannot answer would end in a 500, so the page then goes without the header."""
    with suppress(OrchestratorError):
        current_person(request)
    return page(request, "footfall/csrf.html", status=403)
