"""The web process's views, which are synchronous: Django's ASGI handler runs them in a thread."""

from functools import cache
from pathlib import Path

from django.db import DatabaseError, connection
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from footfall.setup_code import Outcome, check

TEXT = "text/plain; charset=utf-8"


@csrf_exempt  # it acts on no method, so CSRF protects nothing, and a POST is 405, not 403
@require_http_methods(["GET", "HEAD"])
def health(request: HttpRequest) -> HttpResponse:
    """Say whether the run database is there and migrated, which is the orchestrator's doing:
    the web process never makes it. Caddy and the compose health check read this."""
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


def root(request: HttpRequest) -> HttpResponseRedirect:
    return HttpResponseRedirect("/setup")


@require_http_methods(["GET", "POST"])
def setup(request: HttpRequest) -> HttpResponse:
    """The first-run page. What was typed is never logged and never put back in the form. A
    closed code gets one page whatever the reason, so the page says nothing about which."""
    if request.method == "GET":
        return render(request, "footfall/setup.html")
    typed = request.POST.get("code", "")
    if not typed.strip():  # not a try: `check` would count it as a wrong one
        return render(request, "footfall/setup.html", {"error": "Type the setup code."}, status=400)
    match check(typed, timezone.now()):
        case Outcome.ACCEPTED:
            return render(request, "footfall/accepted.html")
        case Outcome.WRONG:
            return render(
                request, "footfall/setup.html", {"error": "That code is wrong."}, status=400
            )
        case Outcome.CLOSED:
            return render(request, "footfall/closed.html", status=403)


def csrf_failure(request: HttpRequest, reason: str = "") -> HttpResponse:
    return render(request, "footfall/csrf.html", status=403)
