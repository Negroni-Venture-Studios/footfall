"""The Runs page: the runs a person may see, and the form that starts a run of a repository on
GitHub. The orchestrator checks the person again on every call, because the page is only a
view of what it holds."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from asgiref.sync import async_to_sync
from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_http_methods

from footfall.orchestrator.client import OrchestratorRefused, PersonAccess, RunListing
from footfall.orchestrator.visible import NO_ACCESS
from footfall.web import orchestrator
from footfall.web.pages import page, redirect
from footfall.web.signin import current_person

_FORM: Final = ("repository", "ref", "mode", "brief", "focus")
_BLANK: Final = {"repository": "", "ref": "", "mode": "quick", "brief": "default", "focus": ""}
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
# A cancelled run is shown as stopped, as its page and its Stop button call it.
_STATES: Final = {"cancelled": "Stopped"}


@dataclass(frozen=True)
class _Row:
    id: str
    source: str
    state: str
    by: str
    started: str


def _when(at: str) -> str:
    """An ISO 8601 time as the pages show it: `9 Dec 2026, 15:02 UTC`."""
    moment = datetime.fromisoformat(at).astimezone(UTC)
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment:%Y, %H:%M} UTC"


def _source(repository: str, commit: str, app_name: str) -> str:
    """Where a run's files came from: a commit of a repository, or a local folder."""
    if repository:
        return f"{repository} at {commit[:7]}"
    return f"{app_name}, from a local folder"


def _turned_away(request: HttpRequest, refusal: OrchestratorRefused) -> HttpResponse:
    """The page for a read the orchestrator refused. It refuses a person it no longer lets in,
    who is asked to sign in again. Any other refusal is not the person's to read, so it gets
    the page of an orchestrator that cannot answer."""
    if str(refusal) == NO_ACCESS:
        return page(request, "footfall/signin.html", {"message": NO_ACCESS}, status=403)
    return page(request, "footfall/unavailable.html", status=503)


def _row(run: RunListing) -> _Row:
    return _Row(
        id=run.id,
        source=_source(run.repository, run.commit, run.app_name),
        state=_STATES.get(run.state, run.state.capitalize()),
        by=run.started_by_login or "Command line",
        started=_when(run.created_at),
    )


def _render(
    request: HttpRequest,
    person: PersonAccess,
    *,
    status: int = 200,
    message: str = "",
    typed: dict[str, str] | None = None,
) -> HttpResponse:
    """The list and the form. After a refusal `typed` is what the person sent, so that nothing
    is lost."""
    try:
        runs = async_to_sync(orchestrator.connect().runs_for)(person.id)
    except OrchestratorRefused as refusal:
        return _turned_away(request, refusal)
    context = {
        "repositories": person.repositories,
        "typed": typed or _BLANK,
        "message": message,
        "rows": [_row(one) for one in runs],
    }
    return page(request, "footfall/runs.html", context, status=status)


@require_http_methods(["GET", "POST"])
def runs_page(request: HttpRequest) -> HttpResponse:
    """Show the runs and the form, or start the run the form asks for and open its page."""
    person = current_person(request)
    if person is None:
        return redirect("/signin")
    if request.method == "GET":
        return _render(request, person)
    typed = {name: request.POST.get(name, "").strip() for name in _FORM}
    try:
        started = async_to_sync(orchestrator.connect().start_from_github)(
            by=person.id,
            repository=typed["repository"],
            ref=typed["ref"],
            mode=typed["mode"],
            brief=typed["brief"],
            focus=typed["focus"] or None,
        )
    except OrchestratorRefused as refusal:
        # The list is read again. Should that be refused with NO_ACCESS, the person sees the
        # sign-in page in place of this refusal's reason. Nothing was started either way.
        return _render(request, person, status=400, message=str(refusal), typed=typed)
    return redirect(f"/runs/{started.run_id}")
