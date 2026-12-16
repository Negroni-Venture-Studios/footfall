"""The web process's middleware."""

from typing import TYPE_CHECKING

from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils.deprecation import MiddlewareMixin
from django.utils.functional import SimpleLazyObject

from footfall.orchestrator.client import OrchestratorError, OrchestratorRefused

if TYPE_CHECKING:
    from footfall.web.people.models import Person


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


def _user_of(request: HttpRequest) -> "Person | AnonymousUser":
    """The `Person` row for whoever the session belongs to, made or given their current login,
    or the anonymous user. The orchestrator decides who may be let in, as it does for a page."""
    from footfall.web.people.models import Person
    from footfall.web.signin import current_person

    access = current_person(request)
    if access is None:
        return AnonymousUser()
    person, _ = Person.objects.update_or_create(
        github_id=access.id, defaults={"login": access.login}
    )
    return person


class PersonUser(MiddlewareMixin):
    """Sets `request.user` from the session, for the OAuth server's views. It is lazy: the
    orchestrator is asked, and the row written, only when something reads the user. No
    asynchronous code reads it, because the read is synchronous."""

    def process_request(self, request: HttpRequest) -> None:
        request.user = SimpleLazyObject(lambda: _user_of(request))  # type: ignore[assignment]
