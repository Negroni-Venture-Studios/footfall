"""The web process's middleware."""

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils.deprecation import MiddlewareMixin

from footfall.orchestrator.client import OrchestratorError, OrchestratorRefused


class OrchestratorDown(MiddlewareMixin):
    """Answers a page that needed the orchestrator when nothing answers there, or when the
    orchestrator stops before it replies, as it does while it restarts. A refusal is the
    view's to show. The page says nothing about the error. It runs in either mode: one
    middleware that could only run synchronously would make Django send every asynchronous
    view through the one thread the synchronous ones share."""

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        if not isinstance(exception, OrchestratorError) or isinstance(
            exception, OrchestratorRefused
        ):
            return None
        response = render(request, "footfall/unavailable.html", status=503)
        response["Cache-Control"] = "no-store"
        return response
