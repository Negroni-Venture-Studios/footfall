"""The web process's views, which are synchronous: Django's ASGI handler runs them in a thread."""

from django.db import DatabaseError, connection
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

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
