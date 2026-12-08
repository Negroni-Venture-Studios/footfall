"""The web process's middleware."""

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render

from footfall.orchestrator.client import OrchestratorUnreachable


class OrchestratorDown:
    """Answers a page that needed the orchestrator when nothing answers there. The page says
    nothing about the error."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response: HttpResponse = self.get_response(request)
        return response

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        if not isinstance(exception, OrchestratorUnreachable):
            return None
        response = render(request, "footfall/unavailable.html", status=503)
        response["Cache-Control"] = "no-store"
        return response
