"""The consent page: where a person decides what an OAuth client may do as them.

It subclasses the library's authorisation view and keeps its protocol. What it changes is the
page, which is always shown, the approval, which the orchestrator checks and records before a
code is issued, and what a request that cannot be returned to gets: a page of fixed copy.
Nothing here logs a code, a verifier, or a token.
"""

import math
import re
from decimal import Decimal
from typing import Any, Final
from urllib.parse import urlsplit

from asgiref.sync import async_to_sync
from django import forms
from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.csp import CSP
from oauth2_provider.exceptions import OAuthToolkitError
from oauth2_provider.forms import AllowForm
from oauth2_provider.models import Application
from oauth2_provider.views import AuthorizationView
from oauth2_provider.views.mixins import OAuthLibMixin
from oauthlib.oauth2 import WebApplicationServer
from oauthlib.oauth2.rfc6749.errors import CustomOAuth2Error

from footfall.orchestrator.client import OrchestratorRefused
from footfall.web import chrome, clients, oauth, orchestrator
from footfall.web.models import ClientApproval
from footfall.web.pages import redirect as redirect_to
from footfall.web.sessions import PERSON, end_expired_sessions
from footfall.web.setup import SETUP
from footfall.web.signin import SIGN_IN_LENGTH, SIGN_IN_NEXT

__all__ = ["ConsentForm", "ConsentView"]

_LABELS: Final = {"runs": "Start and read runs", "read": "Read runs"}
_THIS_COMPUTER: Final = "this computer"
_ONLY_THE_ENDPOINT: Final = "Footfall issues tokens for its MCP endpoint alone."
_ONLY_S256: Final = 'Use the "S256" code challenge method.'


class _AnyChoices(forms.MultipleChoiceField):
    """A list of texts: the orchestrator checks each against what the person can read."""

    def valid_value(self, value: str) -> bool:
        return True


class ConsentForm(AllowForm):
    scope = forms.ChoiceField(
        choices=[(name, _LABELS[name]) for name in oauth.SCOPES], widget=forms.RadioSelect
    )
    repositories = _AnyChoices(required=False)
    allowance = forms.CharField(required=False, max_length=32)


def _refused(request: HttpRequest, *, unlisted: bool = False, wait: float = 0) -> HttpResponse:
    """The page for a request Footfall cannot send back to the client, when `unlisted` for a
    client that Settings does not allow, and when `wait` for a person who has met too many new
    clients this hour. It says nothing the client sent."""
    response = render(
        request,
        "footfall/consent_refused.html",
        {"unlisted": unlisted, "waiting": bool(wait), "most": clients.FIRST_SIGHTS_AN_HOUR},
        status=403 if unlisted else 429 if wait else 400,
    )
    response["Cache-Control"] = "no-store"
    if wait:
        response["Retry-After"] = str(math.ceil(wait))
    return response


class ConsentView(AuthorizationView):
    template_name = "footfall/consent.html"
    form_class = ConsentForm
    server_class = WebApplicationServer
    validator_class = oauth.ConsentValidator
    skip_authorization_completely = False

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Refuse a client that Settings does not allow before anything else, before the
        library fetches its document or the person is asked to sign in. An orchestrator that
        does not answer leaves the page unavailable."""
        sent = request.POST if request.method == "POST" else request.GET
        self.allowed = clients.allowed_hosts()
        if not clients.listed(sent.get("client_id", ""), self.allowed):
            return _refused(request, unlisted=True)
        response: HttpResponse = super().dispatch(request, *args, **kwargs)
        return response

    def handle_no_permission(self) -> HttpResponse:
        """Keep where the person was going, and send them to sign in. A session that holds
        nobody and no setup lasts as long as GitHub's code."""
        request = self.request
        end_expired_sessions()
        request.session[SIGN_IN_NEXT] = request.get_full_path()
        if PERSON not in request.session and SETUP not in request.session:
            request.session.set_expiry(timezone.now() + SIGN_IN_LENGTH)
        return redirect_to("/signin")

    # ------------------------------------------------------------------ errors

    def error_response(
        self, error: OAuthToolkitError, application: Any = None, **kwargs: Any
    ) -> HttpResponse:
        """Back to the client with the error when its address is one it registered. Otherwise
        the page of fixed copy, never the library's description."""
        goes_back, shown = OAuthLibMixin.error_response(self, error)
        if goes_back:
            return self.redirect(shown["url"], application)
        return _refused(self.request)

    def redirect(self, redirect_to: str, application: Any) -> HttpResponse:
        response: HttpResponse = super().redirect(oauth.with_issuer(redirect_to), application)
        response["Cache-Control"] = "no-store"
        return response

    def _unfit(self, credentials: dict[str, Any], resources: list[str]) -> OAuthToolkitError | None:
        """The error for a request that asks for another resource than Footfall's endpoint, or
        a code challenge method other than S256. A challenge with no method is `plain`."""
        state = credentials.get("state")
        where = credentials["redirect_uri"]
        if any(one != oauth.resource() for one in resources):
            return OAuthToolkitError(
                error=CustomOAuth2Error(
                    error="invalid_target", description=_ONLY_THE_ENDPOINT, state=state
                ),
                redirect_uri=where,
            )
        if credentials.get("code_challenge") and credentials.get("code_challenge_method") != "S256":
            return OAuthToolkitError(
                error=CustomOAuth2Error(
                    error="invalid_request", description=_ONLY_S256, state=state
                ),
                redirect_uri=where,
            )
        return None

    # ------------------------------------------------------------------ the page

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Show the page. It never reads `approval_prompt` or `prompt`, and never skips.

        A document is fetched only here, so only for a person who has signed in, and the first
        sight of a client counts against that person, 10 an hour. It shares nothing with
        registrations. Past the limit nothing is fetched, and the page of fixed words answers
        429.
        """
        viewer = chrome.viewer(request)
        if viewer is None:  # the person is found when the user is read, so this is not reached
            return self.handle_no_permission()
        if clients.is_first_sight(request.GET.get("client_id", "")) and (
            wait := clients.admit_first_sight(viewer.id)
        ):
            return _refused(request, wait=wait)
        try:
            scopes, credentials = self.validate_authorization_request(request)
        except OAuthToolkitError as error:
            return self.error_response(error, None)
        asked = request.GET.getlist("resource")
        if (unfit := self._unfit(credentials, asked)) is not None:
            return self.error_response(unfit, None)
        application = Application.objects.get(client_id=credentials["client_id"])
        if not clients.client_allowed(application, self.allowed):
            return _refused(request, unlisted=True)
        self.oauth2_data = {
            "redirect_uri": credentials["redirect_uri"],
            "scopes": scopes,
            "client_id": credentials["client_id"],
            "state": credentials.get("state"),
            "response_type": credentials["response_type"],
            "code_challenge": credentials.get("code_challenge"),
            "code_challenge_method": credentials.get("code_challenge_method"),
            "resource": " ".join(asked),
        }
        form = self.get_form(self.get_form_class())
        return self._draw(application, scopes, credentials["redirect_uri"], form, {})

    def _draw(
        self,
        application: Application,
        scopes: list[str],
        uri: str,
        form: forms.Form,
        typed: dict[str, Any],
        *,
        reason: str = "",
        status: int = 200,
    ) -> HttpResponse:
        """The consent page. `typed` holds what the person had chosen when a refusal sends them
        back to it: their scope, repositories, and allowance."""
        viewer = chrome.viewer(self.request)
        if viewer is None:  # the person is found when the user is read, so this is not reached
            return self.handle_no_permission()
        limits = async_to_sync(orchestrator.connect().tokens)(viewer.id)
        offered = ("runs", "read") if "runs" in scopes else ("read",)
        chosen = typed.get("scope") if typed.get("scope") in offered else offered[0]
        ticked = set(typed.get("repositories", ()))
        context = {
            "form": form,
            "client": oauth.client_name(application, uri),
            "host": oauth.returns_to(uri),
            "login": viewer.login,
            "offered": [(name, _LABELS[name], name == chosen) for name in offered],
            "may_start": "runs" in offered,
            "repositories": [(name, name in ticked) for name in viewer.repositories],
            "allowance": typed.get("allowance", limits.allowance_default),
            "allowance_default": limits.allowance_default,
            "allowance_most": limits.allowance_most,
            "reason": reason,
        }
        response = render(self.request, self.template_name, context, status=status)
        response["Cache-Control"] = "no-store"
        origin = _origin(uri)
        response._csp_config = {  # type: ignore[attr-defined]
            **settings.SECURE_CSP,
            "form-action": [CSP.SELF] if origin is None else [CSP.SELF, origin],
        }
        return response

    # ------------------------------------------------------------------ the answer

    def form_valid(self, form: ConsentForm) -> HttpResponse:
        """Deny leads back to the client and records nothing. Approve is checked and recorded
        by the orchestrator first, then kept as the person's approval of this client, and only
        then does the library issue the code."""
        request = self.request
        data = form.cleaned_data
        application = Application.objects.filter(client_id=data["client_id"]).first()
        uri = data["redirect_uri"]
        # The posted address is checked against the registered ones first, because the library's
        # deny path redirects to the form's address without checking it.
        if application is None or not oauth.redirect_allowed(
            uri, application.redirect_uris.split()
        ):
            return _refused(request)
        if not clients.client_allowed(application, self.allowed):
            return _refused(request, unlisted=True)
        try:
            scopes, credentials = self.validate_authorization_request(request)
        except OAuthToolkitError as error:
            return self.error_response(error, application)
        given = data.get("resource", "").split()
        if (unfit := self._unfit(credentials, given)) is not None:
            return self.error_response(unfit, application)
        allow = request.POST.get("allow") == "yes"
        if allow:
            viewer = chrome.viewer(request)
            if viewer is None:
                return self.handle_no_permission()
            try:
                approved = async_to_sync(orchestrator.connect().approve_client)(
                    viewer.id,
                    client=oauth.client_name(application, uri),
                    returns_to=oauth.returns_to(uri) or _THIS_COMPUTER,
                    scope=data["scope"],
                    repositories=data["repositories"],
                    allowance=data["allowance"].strip(),
                )
            except OrchestratorRefused as refusal:
                typed = {
                    "scope": data["scope"],
                    "repositories": data["repositories"],
                    "allowance": data["allowance"],
                }
                return self._draw(
                    application, scopes, uri, form, typed, reason=str(refusal), status=400
                )
            ClientApproval.objects.update_or_create(
                person_id=viewer.id,
                application=application,
                defaults={
                    "scope": approved.scope,
                    "repositories": list(approved.repositories),
                    "allowance_usd": (
                        None if approved.allowance_usd is None else Decimal(approved.allowance_usd)
                    ),
                    "approved_at": timezone.now(),
                    "returns_to": oauth.returns_to(uri) or "",
                },
            )
        asked = {
            "client_id": data["client_id"],
            "redirect_uri": uri,
            "response_type": data["response_type"],
            "state": data.get("state") or None,
            "resource": [oauth.resource()],
        }
        for name in ("code_challenge", "code_challenge_method"):
            if data.get(name):
                asked[name] = data[name]
        try:
            location, _, _, _ = self.create_authorization_response(
                request=request, scopes=data["scope"], credentials=asked, allow=allow
            )
        except OAuthToolkitError as error:
            return self.error_response(error, application)
        return self.redirect(location, application)

    def form_invalid(self, form: forms.Form) -> HttpResponse:
        return _refused(self.request)


_HOST = re.compile(r"[A-Za-z0-9.-]+|[0-9A-Fa-f:]+")


def _origin(uri: str) -> str | None:
    """The scheme, host, and port of `uri`, built from the parts and not from its netloc, as
    the policy's `form-action` takes them. None for an address whose host holds anything that
    could end the source or add a directive, so that the policy keeps `'self'` alone."""
    try:
        parts = urlsplit(uri)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or not _HOST.fullmatch(host):
        return None
    shown = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown}" + ("" if port is None else f":{port}")
