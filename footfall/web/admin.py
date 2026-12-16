"""The Settings page, for admins. Every address checks the person first; the orchestrator
checks again, because the page is only a view of what it holds."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from asgiref.sync import async_to_sync
from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_http_methods

from footfall.orchestrator.client import (
    AuditEntry,
    AuditPage,
    OrchestratorRefused,
    PersonAccess,
    SettingsView,
)
from footfall.orchestrator.instance_settings import (
    ENVIRONMENT,
    LABELS,
    NOT_AN_ADMIN,
    PERSON_DAY_CEILING_USD,
)
from footfall.web import orchestrator
from footfall.web.pages import RefusalPage, page, plain, redirect, turned_away
from footfall.web.signin import current_person

# 18 digits sit inside the orchestrator's range (1 to 2^63-1), so it accepts every value passed.
_BEFORE: Final = re.compile(r"[1-9][0-9]{0,17}", re.ASCII)
_BAD_BEFORE: Final = "The before value must be the number of an entry in the log.\n"
_ACTIONS: Final = {
    "setup_code_used": "Setup code used",
    "setup_code_wrong": "Wrong setup code",
    "app_created": "App created",
    "app_installed": "App installed",
    "app_uninstalled": "App uninstalled",
    "signed_in": "Signed in",
    "sign_in_refused": "Sign-in refused",
    "access_lost": "Access lost",
    "role_changed": "Role changed",
    "setting_changed": "Setting changed",
    "key_changed": "Anthropic key replaced",
    "run_started": "Run started",
    "run_stopped": "Run stopped",
    "run_approved": "Run approved",
    "run_declined": "Run declined",
    "run_lapsed": "Run lapsed",
    "token_made": "Token made",
    "token_revoked": "Token revoked",
    "client_approved": "Client approved",
    "client_revoked": "Client revoked",
}
_ADMINS_ONLY: Final = "Only an admin can see this page."
# A read refused because the person is no longer an admin, which the orchestrator checks again.
_NO_LONGER_AN_ADMIN: Final = {
    NOT_AN_ADMIN: RefusalPage("footfall/admins_only.html", _ADMINS_ONLY, 403)
}
# The inputs, in the order the page shows them: the name and whether it is a text, a whole
# number or an amount, which only chooses the keyboard a phone offers. `LABELS` names each.
_RUNS: Final = (
    ("model", "text"),
    ("personas_per_run", "numeric"),
    ("personas_at_once", "numeric"),
    ("queued_runs", "numeric"),
    ("max_actions", "numeric"),
)
_SPENDING: Final = (("run_ceiling_usd", "decimal"), ("day_ceiling_usd", "decimal"))
_AGENTS: Final = (("default_allowance_usd", "decimal"), ("allowance_cap_usd", "decimal"))
_ACCESS: Final = (("team", "text"), ("retention_days", "numeric"))
_DOLLARS: Final = (
    "run_ceiling_usd",
    "day_ceiling_usd",
    "default_allowance_usd",
    "allowance_cap_usd",
)
# The sections the form at /settings saves, each with the names it sends. A section sends
# only its own, so that a value typed in another section and not saved is never sent.
_SECTIONS: Final[dict[str, tuple[str, ...]]] = {
    "runs": (*(name for name, _ in _RUNS), "default_personas"),
    "spending": tuple(name for name, _ in _SPENDING),
    "agents": (*(name for name, _ in _AGENTS), "allowed_clients"),
    "records": tuple(name for name, _ in _ACCESS),
}
# Every section a save returns to. The key and the people have forms of their own.
_RETURNS: Final = (*_SECTIONS, "key", "people")
_NO_SECTION: Final = "Nothing was saved. Use a section's Save button."


@dataclass(frozen=True)
class _Field:
    name: str
    label: str
    mode: str
    typed: str
    placeholder: str
    source: str
    note: str
    lead: str = ""


def _source(name: str, source: str) -> str:
    if source == "settings":
        return "Set here."
    if source == "environment" and name in ENVIRONMENT:
        return f"From {ENVIRONMENT[name]}."
    if name == "allowance_cap_usd":
        return "The default is the ceiling for a run."
    return "The default."


def admin_or_refusal(request: HttpRequest) -> PersonAccess | HttpResponse:
    """The signed-in admin, or the response that turns anyone else away."""
    person = current_person(request)
    if person is None:
        return redirect("/signin")
    if not person.admin:
        return page(request, "footfall/admins_only.html", {"message": _ADMINS_ONLY}, status=403)
    return person


def _read_settings(request: HttpRequest, person: PersonAccess) -> SettingsView | HttpResponse:
    try:
        return async_to_sync(orchestrator.connect().settings)(person.id)
    except OrchestratorRefused as refusal:
        return turned_away(request, refusal, _NO_LONGER_AN_ADMIN)


def _saved(section: str) -> HttpResponse:
    """Back to the section that was saved, which says so."""
    return redirect(f"/settings?saved={section}#{section}")


def _fields(
    view: SettingsView, rows: tuple[tuple[str, str], ...], typed: dict[str, str] | None
) -> list[_Field]:
    """The inputs of `rows`, each holding what was typed in it if it is in `typed`, else what
    the orchestrator holds."""
    fields = []
    for name, mode in rows:
        if name == "team" and not view.organisation:
            continue
        one = view.values[name]
        label = f"{LABELS[name]}, in dollars" if name in _DOLLARS else LABELS[name]
        note = "Leave it empty to let every member sign in." if name == "team" else ""
        lead = (
            "Runs estimated above a token's or a client's allowance wait for approval."
            if name == "default_allowance_usd"
            else ""
        )
        fields.append(
            _Field(
                name=name,
                label=label,
                mode=mode,
                typed=typed[name] if typed is not None and name in typed else one.set,
                placeholder=one.value,
                source=_source(name, one.source),
                note=note,
                lead=lead,
            )
        )
    return fields


def _render(
    request: HttpRequest,
    person: PersonAccess,
    *,
    status: int = 200,
    message: str = "",
    typed: dict[str, str] | None = None,
    personas: list[str] | None = None,
    ceilings: dict[int, str] | None = None,
) -> HttpResponse:
    """The page as the orchestrator holds it now. After a refusal `typed` and `personas` are
    what the admin sent in the section they saved, so that nothing is lost. The key's field is
    never filled."""
    view = _read_settings(request, person)
    if isinstance(view, HttpResponse):
        return view
    app = async_to_sync(orchestrator.connect().github)()
    chosen = view.values["default_personas"]
    if personas is None:
        ticked = {one.strip() for one in chosen.set.split(",") if one.strip()}
    else:
        ticked = set(personas)
    saved = request.GET.get("saved", "")
    model, *runs = _fields(view, _RUNS, typed)
    context = {
        "model": model,
        "runs": runs,
        "spending": _fields(view, _SPENDING, typed),
        "agents": _fields(view, _AGENTS, typed),
        "allowed": _fields(view, (("allowed_clients", "text"),), typed)[0],
        "records": _fields(view, _ACCESS, typed),
        "personas": [(one, one in ticked) for one in view.personas],
        "personas_source": _source("default_personas", chosen.source),
        "key": view.key,
        "person_default": f"${PERSON_DAY_CEILING_USD:.2f}",
        "people": [(one, (ceilings or {}).get(one.id, one.ceiling_set)) for one in view.people],
        "message": message,
        "saved": "" if message or saved not in _RETURNS else saved,
        "app_settings": app.settings_url,
    }
    return page(request, "footfall/settings.html", context, status=status)


@require_http_methods(["GET", "POST"])
def settings_page(request: HttpRequest) -> HttpResponse:
    """Show the values, or save the values of the section the form names. Blank clears a
    value."""
    person = admin_or_refusal(request)
    if isinstance(person, HttpResponse):
        return person
    if request.method == "GET":
        return _render(request, person)
    section = request.POST.get("section", "")
    if section not in _SECTIONS:
        return _render(request, person, status=400, message=_NO_SECTION)
    view = _read_settings(request, person)
    if isinstance(view, HttpResponse):
        return view
    names = _SECTIONS[section]
    texts = [one for one in names if one != "default_personas"]
    if not view.organisation and "team" in texts:
        texts.remove("team")
    typed = {name: request.POST.get(name, "").strip() for name in texts}
    values = dict(typed)
    chosen = None
    if "default_personas" in names:
        chosen = [one for one in view.personas if one in request.POST.getlist("default_personas")]
        values["default_personas"] = ",".join(chosen)
    try:
        async_to_sync(orchestrator.connect().change_settings)(person.id, values)
    except OrchestratorRefused as refusal:
        return _render(
            request, person, status=400, message=str(refusal), typed=typed, personas=chosen
        )
    return _saved(section)


@require_http_methods(["POST"])
def settings_key(request: HttpRequest) -> HttpResponse:
    """Keep a new Anthropic key. The key is passed on and forgotten: no page holds it."""
    person = admin_or_refusal(request)
    if isinstance(person, HttpResponse):
        return person
    try:
        async_to_sync(orchestrator.connect().set_key)(person.id, request.POST.get("key", ""))
    except OrchestratorRefused as refusal:
        return _render(request, person, status=400, message=str(refusal))
    return _saved("key")


@require_http_methods(["POST"])
def settings_person(request: HttpRequest, person: int) -> HttpResponse:
    """Set one person's daily ceiling, or clear it with blank text."""
    admin = admin_or_refusal(request)
    if isinstance(admin, HttpResponse):
        return admin
    typed = request.POST.get("ceiling", "").strip()
    try:
        async_to_sync(orchestrator.connect().set_person_ceiling)(admin.id, person, typed)
    except OrchestratorRefused as refusal:
        return _render(request, admin, status=400, message=str(refusal), ceilings={person: typed})
    return _saved("people")


def _row(entry: AuditEntry) -> tuple[str, str, str, str]:
    when = datetime.fromisoformat(entry.at).astimezone(UTC).strftime("%Y-%m-%d %H:%M")
    return (
        when,
        entry.login or "Not signed in",
        _ACTIONS.get(entry.action, entry.action),
        entry.detail,
    )


@require_http_methods(["GET"])
def audit_page(request: HttpRequest) -> HttpResponse:
    """The audit log, 50 entries at a time, newest first."""
    person = admin_or_refusal(request)
    if isinstance(person, HttpResponse):
        return person
    before = None
    if "before" in request.GET:
        asked = request.GET["before"]
        if not _BEFORE.fullmatch(asked):
            return plain(400, _BAD_BEFORE)
        before = int(asked)
    try:
        log: AuditPage = async_to_sync(orchestrator.connect().audit_log)(person.id, before)
    except OrchestratorRefused as refusal:
        return turned_away(request, refusal, _NO_LONGER_AN_ADMIN)
    context = {
        "rows": [_row(one) for one in log.entries],
        "older": log.entries[-1].id if log.more and log.entries else None,
    }
    return page(request, "footfall/audit.html", context)
