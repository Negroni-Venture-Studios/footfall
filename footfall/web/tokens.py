"""The Tokens page: a person's agent tokens, the form that makes one, and revoking one.

The web process makes a token's value and sends the orchestrator only its SHA-256 digest. The
value goes once into the answer to the form, which no cache keeps. No log, session, or other
page holds it. The orchestrator checks the person and the form again on every call. The page
is only a view of what the orchestrator holds."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Final

from asgiref.sync import async_to_sync
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_http_methods
from oauth2_provider.models import AccessToken, Grant, RefreshToken

from footfall.orchestrator.client import (
    OrchestratorError,
    OrchestratorRefused,
    PersonAccess,
    TokenRow,
    TokensView,
)
from footfall.orchestrator.visible import NO_ACCESS
from footfall.token_value import digest, new_value
from footfall.web import oauth, orchestrator
from footfall.web.models import ClientApproval
from footfall.web.pages import RefusalPage, page, redirect, turned_away
from footfall.web.signin import current_person

_FIELDS: Final = ("name", "scope", "expires", "allowance")
_BLANK: Final[dict[str, object]] = {
    "name": "",
    "scope": "runs",
    "repositories": [],
    "expires": "30",
    "allowance": "",
}
_CAN: Final = {"runs": "Start and read runs", "read": "Read runs"}
_EXPIRIES: Final = (("30", "In 30 days"), ("90", "In 90 days"), ("365", "In a year"))
# In English whatever the locale, which `%b` would follow.
_MONTHS: Final = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
_INCOMPLETE: Final = "Fill in every field of the form, then make the token."
_NO_SUCH_TOKEN: Final = "There is no such token."  # noqa: S105  # a message, not a secret
_NO_SUCH_CLIENT: Final = "There is no such client."
_THIS_COMPUTER: Final = "this computer"
# What the orchestrator says when it refuses the entry's `client` or `returns_to` field.
_FIELD_REFUSALS: Final = ("client must be ", "returns_to must be ")
_RETURNS_TO_MOST: Final = 253  # what the orchestrator takes for where a client returns
_ID_MOST: Final = 2**63 - 1  # the largest id the orchestrator takes
_SIGN_IN_AGAIN: Final = {NO_ACCESS: RefusalPage("footfall/signin.html", NO_ACCESS, 403)}


@dataclass(frozen=True)
class _Row:
    """A token as a row of the page."""

    id: int
    name: str
    can: str
    repositories: tuple[str, ...]
    allowance: str
    expires: str
    last_used: str


@dataclass(frozen=True)
class _ClientRow:
    """An approved client as a row of the page."""

    id: int
    name: str
    returns_to: str
    can: str
    repositories: tuple[str, ...]
    allowance: str
    approved: str
    last_used: str


@dataclass(frozen=True)
class _Made:
    """The token just made, whose name and value the page shows this once."""

    name: str
    value: str


def _moment(at: str) -> datetime:
    return datetime.fromisoformat(at).astimezone(UTC)


def _date(at: str | None) -> str:
    """A day as the page shows an expiry, in UTC: `9 Jan 2027`, or `Never`."""
    if at is None:
        return "Never"
    moment = _moment(at)
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment.year}"


def _minute(at: str | None) -> str:
    """A time as the page shows the last use, in UTC: `10 Dec 14:31`, or `Never`."""
    if at is None:
        return "Never"
    moment = _moment(at)
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment:%H:%M}"


def _row(token: TokenRow) -> _Row:
    return _Row(
        id=token.id,
        name=token.name,
        can=_CAN.get(token.scope, token.scope),
        repositories=token.repositories,
        allowance="None" if token.allowance_usd is None else f"${token.allowance_usd}",
        expires=_date(token.expires_at),
        last_used=_minute(token.last_used_at),
    )


def _client_rows(person: int, allowance_most: str) -> list[_ClientRow]:
    """The person's approved clients, the newest approval first. An allowance shows at no more
    than the highest allowance, as a token's does."""
    rows = []
    approvals = ClientApproval.objects.filter(person_id=person).select_related("application")
    for approval in approvals.order_by("-approved_at", "-id"):
        uris = approval.application.redirect_uris.split()
        if approval.allowance_usd is None:
            allowance = "None"
        else:
            allowance = f"${min(approval.allowance_usd, Decimal(allowance_most)):.2f}"
        rows.append(
            _ClientRow(
                id=approval.id,
                name=oauth.client_name(approval.application, uris[0] if uris else ""),
                returns_to=approval.returns_to or _THIS_COMPUTER,
                can=_CAN.get(approval.scope, approval.scope),
                repositories=tuple(approval.repositories),
                allowance=allowance,
                approved=_day(approval.approved_at),
                last_used=_minute(
                    None if approval.last_used_at is None else approval.last_used_at.isoformat()
                ),
            )
        )
    return rows


def _day(at: datetime) -> str:
    """A day as the page shows an approval, in UTC: `2 Dec`."""
    moment = at.astimezone(UTC)
    return f"{moment.day} {_MONTHS[moment.month - 1]}"


def _render(
    request: HttpRequest,
    person: PersonAccess,
    *,
    status: int = 200,
    message: str = "",
    gone: str = "",
    typed: dict[str, object] | None = None,
    made: _Made | None = None,
) -> HttpResponse:
    """The list and the form. `message` says why the form was refused and `gone` why a
    revocation was. `typed` is what the person sent, so nothing is lost. `made` is the token
    just made. Its value is shown even when the list cannot be read. The token exists, and no
    other answer can hold the value."""
    view: TokensView | None
    try:
        view = async_to_sync(orchestrator.connect().tokens)(person.id)
    except OrchestratorError as error:
        if made is None and isinstance(error, OrchestratorRefused):
            return turned_away(request, error, _SIGN_IN_AGAIN)
        if made is None:
            raise
        view = None
    context = {
        "listed": view is not None,
        "rows": [] if view is None else [_row(token) for token in view.tokens],
        "clients": [] if view is None else _client_rows(person.id, view.allowance_most),
        "this_computer": _THIS_COMPUTER,
        "repositories": person.repositories,
        "typed": typed or _BLANK,
        "expiries": _EXPIRIES,
        "allowance_most": "" if view is None else view.allowance_most,
        "allowance_default": "" if view is None else view.allowance_default,
        "message": message,
        "gone": gone,
        "made": made,
    }
    return page(request, "footfall/tokens.html", context, status=status)


@require_http_methods(["GET", "POST"])
def tokens_page(request: HttpRequest) -> HttpResponse:
    """Show the tokens and the form, or make the token the form asks for and show its value."""
    person = current_person(request)
    if person is None:
        return redirect("/signin")
    if request.method == "GET":
        return _render(request, person)
    typed: dict[str, object] = {name: request.POST.get(name, "").strip() for name in _FIELDS}
    typed["repositories"] = request.POST.getlist("repositories")
    if any(name not in request.POST for name in _FIELDS):
        return _render(request, person, status=400, message=_INCOMPLETE, typed=typed)
    value = new_value()
    try:
        async_to_sync(orchestrator.connect().make_token)(
            person.id,
            name=str(typed["name"]),
            scope=str(typed["scope"]),
            repositories=list(request.POST.getlist("repositories")),
            expires=str(typed["expires"]),
            allowance=str(typed["allowance"]),
            digest=digest(value),
        )
    except OrchestratorRefused as refusal:
        if str(refusal) == NO_ACCESS:
            return turned_away(request, refusal, _SIGN_IN_AGAIN)
        return _render(request, person, status=400, message=str(refusal), typed=typed)
    return _render(request, person, made=_Made(str(typed["name"]), value))


@require_http_methods(["POST"])
def revoke(request: HttpRequest, token: int) -> HttpResponse:
    """Revoke one of the person's tokens with one click and come back to the page. An id the
    orchestrator could not hold is not found. The orchestrator is not asked about it."""
    person = current_person(request)
    if person is None:
        return redirect("/signin")
    if not 1 <= token <= _ID_MOST:
        return _render(request, person, status=404, gone=_NO_SUCH_TOKEN)
    try:
        async_to_sync(orchestrator.connect().revoke_token)(person.id, token)
    except OrchestratorRefused as refusal:
        if str(refusal) == _NO_SUCH_TOKEN:
            return _render(request, person, status=404, gone=_NO_SUCH_TOKEN)
        return turned_away(request, refusal, _SIGN_IN_AGAIN)
    return redirect("/tokens", status=303)


@require_http_methods(["POST"])
def revoke_client(request: HttpRequest, approval: int) -> HttpResponse:
    """Revoke a client the person approved with one click and come back to the page.

    The orchestrator records the revocation first, and an entry it refuses for its fields does
    not stop the revocation. Any other refusal, a refusal of the person included, and an
    orchestrator that does not answer, delete nothing and show the page that says to try
    again, or the sign-in page for a person it refuses. Then, in one transaction,
    the person's access tokens, refresh tokens, and codes for that client go, and the approval.
    Other people's stay, and the client's own row stays.
    """
    person = current_person(request)
    if person is None:
        return redirect("/signin")
    found = (
        ClientApproval.objects.select_related("application")
        .filter(pk=approval, person_id=person.id)
        .first()
        if 1 <= approval <= _ID_MOST
        else None
    )
    if found is None:
        return _render(request, person, status=404, gone=_NO_SUCH_CLIENT)
    uris = found.application.redirect_uris.split()
    try:
        async_to_sync(orchestrator.connect().revoke_client)(
            person.id,
            client=oauth.client_name(found.application, uris[0] if uris else ""),
            returns_to=(found.returns_to or _THIS_COMPUTER)[:_RETURNS_TO_MOST],
        )
    except OrchestratorRefused as refusal:
        # Only a refusal of one of the entry's fields, which the cuts above should prevent,
        # lets the revocation go on, so that it never leaves a client's tokens working. A
        # refusal of the person, a failure of the run database, and any other refusal
        # delete nothing, and the person is told to try again.
        if not str(refusal).startswith(_FIELD_REFUSALS):
            return turned_away(request, refusal, _SIGN_IN_AGAIN)
    with transaction.atomic():
        for model in (AccessToken, RefreshToken, Grant):
            model.objects.filter(user_id=person.id, application=found.application).delete()
        found.delete()
    return redirect("/tokens", status=303)
