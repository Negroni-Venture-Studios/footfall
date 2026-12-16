"""The Person model that the OAuth server needs, and the middleware that makes it the request's
user from the session."""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, override_settings

from footfall.orchestrator.client import PersonAccess
from footfall.web import orchestrator as web_orchestrator
from footfall.web.middleware import PersonUser
from footfall.web.models import PersonSession
from footfall.web.people.models import Person
from footfall.web.sessions import PERSON, SessionStore
from tests.web_fakes import FakeOrchestrator

OCTOCAT = 583231
DOMAIN = "footfall.example"


@pytest.fixture(autouse=True)
def the_domain() -> Iterator[None]:
    with override_settings(DOMAIN=DOMAIN, ALLOWED_HOSTS=[DOMAIN]):
        yield


@pytest.fixture
def orchestrator(monkeypatch: pytest.MonkeyPatch, web_database: Path) -> FakeOrchestrator:
    fake = FakeOrchestrator()
    fake.people[OCTOCAT] = PersonAccess(
        OCTOCAT, "octocat", True, False, "2026-12-07T10:00:00+00:00", ["acme/shop"]
    )
    monkeypatch.setattr(web_orchestrator, "connect", lambda: fake)
    return fake


def through_the_middleware(person: int | None) -> tuple[HttpRequest, list[HttpRequest]]:
    """A request with a session that holds `person`, sent through `PersonUser`. The view reads
    nothing, and the second answer holds the request the view was given."""
    request = RequestFactory().get("/")
    request.session = SessionStore()
    if person is not None:
        request.session[PERSON] = person
        request.session.save()
    seen: list[HttpRequest] = []

    def view(given: HttpRequest) -> HttpResponse:
        seen.append(given)
        return HttpResponse("ok")

    PersonUser(view)(request)
    return request, seen


def test_a_signed_in_person_is_the_requests_user(orchestrator: FakeOrchestrator) -> None:
    _, seen = through_the_middleware(OCTOCAT)
    user = seen[0].user
    assert user.is_authenticated
    assert user.pk == OCTOCAT
    assert Person.objects.get().login == "octocat"
    assert Person.objects.count() == 1


def test_a_signed_out_request_has_the_anonymous_user(orchestrator: FakeOrchestrator) -> None:
    _, seen = through_the_middleware(None)
    assert isinstance(seen[0].user, AnonymousUser)
    assert not seen[0].user.is_authenticated
    assert orchestrator.calls == []


def test_the_orchestrator_is_asked_only_when_the_user_is_read(
    orchestrator: FakeOrchestrator,
) -> None:
    through_the_middleware(OCTOCAT)
    assert orchestrator.calls == []
    _, seen = through_the_middleware(OCTOCAT)
    seen[0].user.is_authenticated  # noqa: B018
    seen[0].user.is_authenticated  # noqa: B018
    assert [name for name, _ in orchestrator.calls] == ["person"]


def test_a_renamed_person_keeps_their_row_with_the_new_login(
    orchestrator: FakeOrchestrator,
) -> None:
    Person.objects.create(github_id=OCTOCAT, login="octocat")
    orchestrator.people[OCTOCAT] = replace(orchestrator.people[OCTOCAT], login="octo-renamed")
    _, seen = through_the_middleware(OCTOCAT)
    assert seen[0].user.is_authenticated
    row = Person.objects.get(github_id=OCTOCAT)
    assert row.login == "octo-renamed"
    assert Person.objects.count() == 1


def test_a_refused_person_is_anonymous_and_loses_the_session(
    orchestrator: FakeOrchestrator,
) -> None:
    orchestrator.people[OCTOCAT] = replace(orchestrator.people[OCTOCAT], allowed=False)
    request, seen = through_the_middleware(OCTOCAT)
    assert isinstance(seen[0].user, AnonymousUser)
    assert PERSON not in request.session
    assert PersonSession.objects.filter(person=OCTOCAT).count() == 0
    assert Person.objects.count() == 0


def test_an_orchestrator_that_refuses_gives_the_anonymous_user(
    orchestrator: FakeOrchestrator,
) -> None:
    orchestrator.refusals["person"] = "no such person"
    _, seen = through_the_middleware(OCTOCAT)
    assert isinstance(seen[0].user, AnonymousUser)


def test_the_person_has_no_password() -> None:
    names = {field.name for field in Person._meta.get_fields()}
    assert "password" not in names
    assert "last_login" not in names
    assert Person.USERNAME_FIELD == "github_id"
    assert Person.REQUIRED_FIELDS == []


def test_djangos_checks_pass(web_database: Path) -> None:
    call_command("check")
