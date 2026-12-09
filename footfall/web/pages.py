"""What every page and redirect of the web process shares: none is kept by a cache."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render

from footfall.orchestrator.client import OrchestratorRefused


@dataclass(frozen=True)
class RefusalPage:
    """The page that shows a person a refusal of the orchestrator that is theirs to read."""

    template: str
    message: str
    status: int


def page(
    request: HttpRequest,
    template: str,
    context: dict[str, Any] | None = None,
    status: int = 200,
) -> HttpResponse:
    """A page that no cache keeps: it carries a CSRF token or says where the setup stands."""
    response = render(request, template, context, status=status)
    response["Cache-Control"] = "no-store"
    return response


def redirect(address: str, status: int = 302) -> HttpResponseRedirect:
    """A redirect that no cache keeps: where it leads depends on the person and the setup."""
    response = HttpResponseRedirect(address, status=status)
    response["Cache-Control"] = "no-store"
    return response


def plain(status: int, text: str) -> HttpResponse:
    """A short plain-text answer that no cache keeps."""
    response = HttpResponse(text, status=status, content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "no-store"
    return response


def jpeg(data: bytes) -> HttpResponse:
    """A screenshot, which no cache keeps, the browser's included: who may see it can change."""
    response = HttpResponse(data, content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    return response


def turned_away(
    request: HttpRequest, refusal: OrchestratorRefused, known: Mapping[str, RefusalPage]
) -> HttpResponse:
    """The page for a request the orchestrator refused. `known` holds, by their text, the
    refusals that are the person's to read. Any other is not, so it gets the page of an
    orchestrator that cannot answer."""
    shown = known.get(str(refusal))
    if shown is None:
        return page(request, "footfall/unavailable.html", status=503)
    return page(request, shown.template, {"message": shown.message}, status=shown.status)
