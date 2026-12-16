"""Signing in with GitHub through the App: OAuth with PKCE, and who the session belongs to.
The callback is asynchronous because a sign-in waits on GitHub for up to a minute, and Django
runs every synchronous view in one shared thread."""

import secrets
from datetime import timedelta
from typing import Final

from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from footfall.orchestrator.client import OrchestratorRefused, PersonAccess
from footfall.web import chrome, oauth, orchestrator
from footfall.web.app import authorize_url, callback_url, challenge, is_code
from footfall.web.pages import page, redirect
from footfall.web.sessions import PERSON, end_expired_sessions, end_sessions_of
from footfall.web.setup import SETUP

SIGN_IN_STATE: Final = "sign_in_state"
SIGN_IN_VERIFIER: Final = "sign_in_verifier"
# Where the consent page sends a person who is not signed in, so that they return to it.
SIGN_IN_NEXT: Final = "sign_in_next"
SIGN_IN_LENGTH: Final = timedelta(minutes=10)  # GitHub's code lasts ten minutes
_AGAIN: Final = "Sign in again."


def _failed(request: HttpRequest, message: str) -> HttpResponse:
    return page(request, "footfall/signin.html", {"message": message}, status=400)


def current_person(request: HttpRequest) -> PersonAccess | None:
    """Who the session belongs to, as the orchestrator last found them. A person it does not
    know, or no longer lets in, is signed out of every session they hold."""
    person_id = request.session.get(PERSON)
    if not isinstance(person_id, int):
        return None
    try:
        access = async_to_sync(orchestrator.connect().person)(person_id)
    except OrchestratorRefused:
        access = None
    if access is None or not access.allowed:
        end_sessions_of(person_id)
        oauth.forget_tokens_of(person_id)
        request.session.flush()
        return None
    chrome.remember(request, access)
    return access


@require_http_methods(["GET"])
def signin(request: HttpRequest) -> HttpResponse:
    if not async_to_sync(orchestrator.connect().github)().installed:
        return redirect("/setup")
    return page(request, "footfall/signin.html")


@require_http_methods(["GET"])
def signin_github(request: HttpRequest) -> HttpResponse:
    """Keep a state and a verifier in the session, and send the person to GitHub with the
    state and the verifier's challenge. A new session lasts as long as GitHub's code, so that
    one left by a sign-in that is never finished ends with it. A session that holds a person
    or a setup keeps its own end. Every session past its end is deleted first."""
    app = async_to_sync(orchestrator.connect().github)()
    if not app.installed or app.client_id is None:
        return redirect("/setup")
    end_expired_sessions()
    oauth.clear_expired()
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    request.session[SIGN_IN_STATE] = state
    request.session[SIGN_IN_VERIFIER] = verifier
    if PERSON not in request.session and SETUP not in request.session:
        request.session.set_expiry(timezone.now() + SIGN_IN_LENGTH)
    return redirect(authorize_url(app.client_id, settings.DOMAIN, state, challenge(verifier)))


@require_http_methods(["GET"])
async def signin_callback(request: HttpRequest) -> HttpResponse:
    """Where GitHub sends the person back to. The state is good once, and is dropped whatever
    follows. The code, the state, and the verifier are never logged or shown."""
    expected = await request.session.apop(SIGN_IN_STATE, None)
    verifier = await request.session.apop(SIGN_IN_VERIFIER, None)
    back = await request.session.apop(SIGN_IN_NEXT, None)
    given = request.GET.get("state", "")
    if (
        not isinstance(expected, str)
        or not isinstance(verifier, str)
        or not secrets.compare_digest(expected.encode(), given.encode())
    ):
        return _failed(request, _AGAIN)
    if "error" in request.GET:
        return _failed(request, "GitHub did not sign you in.")
    code = request.GET.get("code", "")
    if not is_code(code):
        return _failed(request, _AGAIN)
    try:
        signed_in = await orchestrator.connect().sign_in(
            code, verifier, callback_url(settings.DOMAIN)
        )
    except OrchestratorRefused as refusal:
        return _failed(request, str(refusal))
    if not signed_in.allowed:
        await sync_to_async(end_sessions_of)(signed_in.id)
        await sync_to_async(oauth.forget_tokens_of)(signed_in.id)
        await request.session.aflush()  # its row is gone, and saving it would be an error
        return page(request, "footfall/refused.html", {"reason": signed_in.reason}, status=403)
    await request.session.acycle_key()
    await request.session.aset(PERSON, signed_in.id)
    # An expiry set here is kept as it is, so the session does not slide with each visit.
    await request.session.aset_expiry(
        timezone.now() + timedelta(seconds=settings.SESSION_COOKIE_AGE)
    )
    return redirect(chrome.local_path(back) if isinstance(back, str) else "/")


@require_http_methods(["POST"])
def signout(request: HttpRequest) -> HttpResponse:
    request.session.flush()
    return redirect("/")
