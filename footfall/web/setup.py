"""The first-run page: the setup code, the App's owner, the manifest GitHub builds the App
from, and the install. Every address asks the orchestrator for the App's state first."""

import json
import secrets
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Final

from asgiref.sync import async_to_sync
from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.utils import timezone
from django.utils.csp import CSP
from django.views.decorators.csp import csp_override
from django.views.decorators.http import require_http_methods

from footfall.orchestrator.client import App, OrchestratorRefused
from footfall.setup_code import Outcome, check
from footfall.web import orchestrator
from footfall.web.app import (
    GITHUB,
    install_url,
    is_code,
    is_organisation_name,
    manifest,
    manifest_action,
)
from footfall.web.pages import page, redirect

SETUP: Final = "setup"  # when the setup code was accepted, as ISO 8601
MANIFEST_STATE: Final = "manifest_state"
SETUP_LENGTH: Final = timedelta(hours=1)  # GitHub's hour for the manifest flow
_MOST_ID: Final = 2**63 - 1
_START_AGAIN: Final = "Start again from the setup page."
_HOUR_RAN_OUT: Final = (
    "The setup's hour ran out before GitHub sent you back, so Footfall cannot use the App "
    "that GitHub created. Delete the App on GitHub, in the developer settings of the account "
    "that owns it, then start again."
)
# Only the create page posts to GitHub. Every other page keeps the strict policy.
_POSTS_TO_GITHUB: Final[dict[str, Sequence[str]]] = {
    **settings.SECURE_CSP,
    "form-action": [CSP.SELF, GITHUB],
}


def _failed(request: HttpRequest, message: str) -> HttpResponse:
    return page(request, "footfall/setup_failed.html", {"message": message}, status=400)


def _state_of_the_app() -> tuple[orchestrator.Orchestrator, App]:
    """Where the App stands, which every setup address asks first: the state decides what
    each one does, and an orchestrator that is down must answer before anything is spent."""
    api = orchestrator.connect()
    return api, async_to_sync(api.github)()


def _slug_of(app: App) -> str:
    if app.slug is None:
        raise Http404
    return app.slug


def _code_accepted(request: HttpRequest) -> bool:
    """Whether this session took the setup code within the last hour."""
    marked = request.session.get(SETUP)
    if not isinstance(marked, str):
        return False
    try:
        since = datetime.fromisoformat(marked)
    except ValueError:
        return False
    if since.tzinfo is None:
        return False
    return timedelta(0) <= timezone.now() - since < SETUP_LENGTH


@require_http_methods(["GET", "POST"])
def setup(request: HttpRequest) -> HttpResponse:
    """The first-run page. What was typed is never logged and never put back in the form. A
    closed code gets one page whatever the reason, so the page says nothing about which."""
    api, app = _state_of_the_app()
    if app.installed:
        raise Http404
    if app.created:
        if request.method != "GET":
            raise Http404
        return page(
            request, "footfall/setup_install.html", {"install_url": install_url(_slug_of(app))}
        )
    if request.method == "GET":
        if _code_accepted(request):
            return page(request, "footfall/setup_owner.html")
        return page(request, "footfall/setup.html")
    # The typed code has no length cap of its own. Django refuses a body over
    # DATA_UPLOAD_MAX_MEMORY_SIZE, and the page's field takes 32 characters.
    typed = request.POST.get("code", "")
    if not typed.strip():  # not a try: `check` would count it as a wrong one
        return page(request, "footfall/setup.html", {"error": "Type the setup code."}, status=400)
    match check(typed, timezone.now()):
        case Outcome.ACCEPTED:
            async_to_sync(api.audit)("setup_code_used")
            request.session.cycle_key()
            request.session[SETUP] = timezone.now().isoformat()
            response = HttpResponseRedirect("/setup", status=303)
            response["Cache-Control"] = "no-store"
            return response
        case Outcome.WRONG:
            async_to_sync(api.audit)("setup_code_wrong")
            return page(
                request, "footfall/setup.html", {"error": "That code is wrong."}, status=400
            )
        case Outcome.CLOSED:
            return page(request, "footfall/closed.html", status=403)


@csp_override(_POSTS_TO_GITHUB)
def _create_page(request: HttpRequest, organisation: str | None, domain: str) -> HttpResponse:
    state = secrets.token_urlsafe(32)
    request.session[MANIFEST_STATE] = state
    return page(
        request,
        "footfall/setup_create.html",
        {
            "action": manifest_action(organisation, state),
            "manifest": json.dumps(manifest(domain, organisation=organisation is not None)),
        },
    )


@require_http_methods(["POST"])
def owner(request: HttpRequest) -> HttpResponse:
    """The deployer names who owns the App. The page that follows posts GitHub's manifest
    form, and GitHub sends the person back to `/setup/app` with a code."""
    _, app = _state_of_the_app()
    if app.created:
        raise Http404
    if not _code_accepted(request):
        return page(request, "footfall/closed.html", status=403)
    kind = request.POST.get("owner", "")
    if kind == "personal":
        return _create_page(request, None, settings.DOMAIN)
    if kind != "organisation":
        error = "Choose an organisation or your own account."
        return page(request, "footfall/setup_owner.html", {"error": error}, status=400)
    name = request.POST.get("organisation", "").strip()
    if not is_organisation_name(name):
        error = "Type the organisation's name as it is on GitHub."
        return page(request, "footfall/setup_owner.html", {"error": error}, status=400)
    return _create_page(request, name, settings.DOMAIN)


@require_http_methods(["GET"])
def created(request: HttpRequest) -> HttpResponse:
    """Where GitHub sends the person after the manifest: the state says it is the same
    person who asked, and it is good once. The orchestrator turns the code into the App."""
    api, app = _state_of_the_app()
    expected = request.session.pop(MANIFEST_STATE, None)  # good once, and not kept past a refusal
    if app.installed:
        raise Http404
    if app.created:
        return _failed(request, _START_AGAIN)
    given = request.GET.get("state", "")
    if not isinstance(expected, str) or not secrets.compare_digest(
        expected.encode(), given.encode()
    ):
        return _failed(request, _START_AGAIN)
    code = request.GET.get("code", "")
    if not is_code(code):
        return _failed(request, _START_AGAIN)
    if not _code_accepted(request):
        # The state is this session's, so GitHub has created the App that this session asked
        # for. Its code is no longer one Footfall takes.
        return _failed(request, _HOUR_RAN_OUT)
    try:
        made = async_to_sync(api.create_app)(code)
    except OrchestratorRefused as refusal:
        return _failed(request, str(refusal))
    if made.slug is None:
        return _failed(request, _START_AGAIN)
    return redirect(install_url(made.slug))


def _installation_id(text: str) -> int | None:
    """The number GitHub sent, if it is a plain decimal that a database holds."""
    if not (text.isascii() and text.isdecimal() and len(text) <= len(str(_MOST_ID))):
        return None
    number = int(text)
    return number if 1 <= number <= _MOST_ID else None


@require_http_methods(["GET"])
def installed(request: HttpRequest) -> HttpResponse:
    """Where GitHub sends the person after the install. It needs no session: only the owner
    can install a private App, and the orchestrator checks the installation against the owner,
    so a deployer who lost the session can still finish."""
    api, app = _state_of_the_app()
    if not app.created or app.installed:
        raise Http404
    number = _installation_id(request.GET.get("installation_id", ""))
    if number is None:
        return _failed(request, "GitHub did not send a valid installation number. " + _START_AGAIN)
    try:
        async_to_sync(api.install)(number)
    except OrchestratorRefused as refusal:
        return _failed(request, str(refusal))
    return redirect("/")
