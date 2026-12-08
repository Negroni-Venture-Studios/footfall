"""The web process's views, which are synchronous: Django's ASGI handler runs them in a thread."""

from functools import cache
from pathlib import Path

from asgiref.sync import async_to_sync
from django.db import DatabaseError, connection
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from footfall.web import orchestrator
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


@cache
def _stylesheet() -> bytes:
    return (Path(__file__).parent / "static" / "footfall.css").read_bytes()


@require_http_methods(["GET", "HEAD"])
def stylesheet(request: HttpRequest) -> HttpResponse:
    response = HttpResponse(_stylesheet(), content_type="text/css; charset=utf-8")
    response["Cache-Control"] = "public, max-age=3600"
    return response


def root(request: HttpRequest) -> HttpResponse:
    """The home page for a signed-in person. Before the App is installed the way on is the
    setup page, and for anyone else it is signing in."""
    if not async_to_sync(orchestrator.connect().github)().installed:
        return redirect("/setup")
    person = current_person(request)
    if person is None:
        return redirect("/signin")
    return page(request, "footfall/home.html", {"person": person})


def csrf_failure(request: HttpRequest, reason: str = "") -> HttpResponse:
    return page(request, "footfall/csrf.html", status=403)
