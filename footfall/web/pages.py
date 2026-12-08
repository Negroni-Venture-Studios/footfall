"""What every page and redirect of the web process shares: none is kept by a cache."""

from typing import Any

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render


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


def redirect(address: str) -> HttpResponseRedirect:
    """A redirect that no cache keeps: where it leads depends on the person and the setup."""
    response = HttpResponseRedirect(address)
    response["Cache-Control"] = "no-store"
    return response


def plain(status: int, text: str) -> HttpResponse:
    """A short plain-text answer that no cache keeps."""
    response = HttpResponse(text, status=status, content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "no-store"
    return response
