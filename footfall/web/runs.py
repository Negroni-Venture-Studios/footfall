"""The Runs page: the runs a person may see, and the form that starts a run of a repository on
GitHub. A run's page, its Stop button, its findings' screenshots, and the hosts it reached. The
orchestrator checks the person again on every call, because the pages are only a view of what
it holds."""

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, get_args

from asgiref.sync import async_to_sync
from django.contrib.sessions.backends.base import UpdateError
from django.http import HttpRequest, HttpResponse
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from footfall.orchestrator.approval import NOT_AWAITING, NOT_YOURS_TO_APPROVE
from footfall.orchestrator.client import (
    FindingView,
    HostsView,
    OrchestratorRefused,
    PersonAccess,
    PersonaLine,
    RunListing,
    RunPage,
)
from footfall.orchestrator.run import CANCELLED
from footfall.orchestrator.run_page import NO_SUCH_SCREENSHOT, is_screenshot_path
from footfall.orchestrator.visible import NO_ACCESS, NO_SUCH_RUN, NOT_YOURS
from footfall.runs.models import RUN_ID_PATTERN, Run
from footfall.tester.report import Severity
from footfall.web import orchestrator
from footfall.web.pages import RefusalPage, jpeg, page, redirect, turned_away
from footfall.web.signin import current_person
from footfall.web.tools import said_until

_FORM: Final = ("repository", "ref", "mode", "brief", "focus")
_BLANK: Final = {"repository": "", "ref": "", "mode": "quick", "brief": "default", "focus": ""}
# In English whatever the locale, which `%B` and `%b` would follow.
_MONTHS: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
# A cancelled run is shown as stopped, as its page and its Stop button call it.
_STATES: Final = {"cancelled": "Stopped", "awaiting_approval": "Awaiting approval"}
# The colour of a state's label on the Runs page. A state not here has the plain label.
_KINDS: Final = {
    "finished": "ok",
    "failed": "danger",
    "preparing": "live",
    "checking": "live",
    "running": "live",
    "merging": "live",
    "awaiting_approval": "warn",
}
# A run's state as the first figure on its page says it. A state not here is capitalised.
_FIGURES: Final = {"queued": "Waiting", "cancelled": "Stopped"}
# The colour of a tester's label on a run's page, and of a severity's. Others are plain.
_TESTER_KINDS: Final = {"finished": "ok", "failed": "danger", "running": "live"}
_SEVERITY_KINDS: Final = {"blocker": "danger", "major": "warn"}
# What a run's page says of its hosts when it has no list of them to show.
_SEVERITIES: Final = get_args(Severity)
# The merge's outcomes that leave a run's findings ungrouped. It is "not run" until it runs.
_LEFT_UNGROUPED: Final = ("skipped", "failed")
# How often a run's page reloads itself until the run ends.
REFRESH_SECONDS: Final = 10
_HOSTS_LATER: Final = "The hosts appear here when the run ends."
_NO_RECORD: Final = "Footfall has no record of the hosts this run reached."
_NO_HOSTS: Final = "The egress proxy recorded no host for this run's containers."
# The note under a list that holds a refused name. The code under test chose that name.
_MAY_MISLEAD: Final = (
    "The code under test chose every name on this list. A refused name may be written to mislead."
)
_SIGN_IN_AGAIN: Final = RefusalPage("footfall/signin.html", NO_ACCESS, 403)
# The tokens of the forms the Runs page has shown, newest last, kept in the session. Each lets
# its form start one run, so that a double-click on Start, which a page without JavaScript
# cannot stop, starts one run and not two. The token is no secret: the CSRF token guards the
# form.
START_TOKENS: Final = "start_tokens"
_TOKENS_KEPT: Final = 10


class RunId:
    """A run's id in an address, as `new_run_id` makes them. Any other is not found, and the
    orchestrator is never asked about it."""

    regex = RUN_ID_PATTERN.pattern

    def to_python(self, value: str) -> str:
        return value

    def to_url(self, value: str) -> str:
        return value


@dataclass(frozen=True)
class _Row:
    """A run as a row of the Runs page. A local run's repository is its app's name, and its
    commit and ref are empty."""

    id: str
    repository: str
    commit: str
    ref: str
    mode: str
    state: str
    state_kind: str
    findings: str
    by: str
    started: str
    token: str = ""
    client: str = ""


@dataclass(frozen=True)
class _Shot:
    path: str
    tester: str


@dataclass(frozen=True)
class _Problem:
    """A group of findings, or a finding no group holds, as a run's page shows it. `summary`
    is what the first of its findings saw, and `kind` colours its severity's label."""

    severity: str
    kind: str
    title: str
    pages: list[str]
    seen_by: str
    summary: str
    shots: list[_Shot]
    findings: list[FindingView]


@dataclass(frozen=True)
class _Figure:
    """One of the four figures at the top of a run's page: its value, a smaller part after
    the value, and the caption under it."""

    value: str
    small: str
    caption: str
    kind: str = ""  # a label's colour, for a value that is a label


@dataclass(frozen=True)
class _Tile:
    """A tester as a tile on a run's page. `step` is the last step it saved, at most the
    `actions` each tester may take, and `live` is whether it is running now."""

    persona: str
    description: str
    status: str
    kind: str
    step: int
    actions: int
    steps: str
    findings: str
    live: bool


@dataclass(frozen=True)
class _Host:
    name: str
    outcome: str


@dataclass(frozen=True)
class _Hosts:
    """What a run's page shows of its hosts. `says` is a sentence in place of a list.
    Otherwise `rows` are the list's rows, `more` is the line on the requests the proxy
    refused for names past those it kept, and `note` is the note on refused names. A line the
    page does not show is empty. The page shows the list only when it has a row."""

    says: str = ""
    rows: tuple[_Host, ...] = ()
    more: str = ""
    note: str = ""


def _when(at: str) -> str:
    """An ISO 8601 time as the Runs page shows it, in UTC: `9 Dec 2026, 15:02`."""
    moment = datetime.fromisoformat(at).astimezone(UTC)
    return f"{moment.day} {_MONTHS[moment.month - 1][:3]} {moment:%Y, %H:%M}"


def _mode(mode: str, testers: int) -> str:
    """A run's mode, and for a full run the testers it has started: `Full, 12 testers`."""
    if mode != "full":
        return "Quick"
    if testers == 0:
        return "Full"
    return f"Full, {testers} tester{'' if testers == 1 else 's'}"


def _findings(state: str, count: int) -> str:
    """A run's findings as the Runs page counts them: `3` once it is over, `3 so far` before,
    and `None` for a run that has not started."""
    if state == "awaiting_approval":
        return "None"
    return str(count) if state in Run.OVER else f"{count} so far"


def _at(at: str) -> str:
    """An ISO 8601 time as a run's page says it: `15:02 UTC on 9 December 2026`."""
    moment = datetime.fromisoformat(at).astimezone(UTC)
    return f"{moment:%H:%M} UTC on {moment.day} {_MONTHS[moment.month - 1]} {moment.year}"


def _source(repository: str, commit: str, app_name: str) -> str:
    """Where a run's files came from: a commit of a repository, or a local folder."""
    if repository:
        return f"{repository} at {commit[:7]}"
    return f"{app_name}, from a local folder"


def _refusals(run_id: str) -> dict[str, RefusalPage]:
    """The refusals of a request about a run that are the person's to read: a person the
    orchestrator no longer lets in is asked to sign in again, and a run they may not see, or
    a screenshot it does not have, is not found."""
    gone = NO_SUCH_RUN.format(run_id=run_id)
    missing = NO_SUCH_SCREENSHOT.format(run_id=run_id)
    return {
        NO_ACCESS: _SIGN_IN_AGAIN,
        gone: RefusalPage("footfall/no_such_run.html", gone, 404),
        missing: RefusalPage("footfall/no_such_run.html", missing, 404),
    }


def _row(run: RunListing) -> _Row:
    # Only a run from the Runs page has a repository. One whose starter has no login was
    # started by a person Footfall no longer holds.
    if not run.repository:
        by = "Command line"
    else:
        by = run.started_by_login or "Someone Footfall no longer knows"
    return _Row(
        id=run.id,
        repository=run.repository or run.app_name,
        commit=run.commit[:7],
        ref=run.ref,
        mode=_mode(run.mode, run.testers),
        state=_STATES.get(run.state, run.state.capitalize()),
        state_kind=_KINDS.get(run.state, ""),
        findings=_findings(run.state, run.findings),
        by=by,
        started=_when(run.created_at),
        token=run.token_name,
        client=run.client_name,
    )


def _new_token(request: HttpRequest) -> str:
    """A token for a form the page shows, kept in the session with the newest before it."""
    token = secrets.token_urlsafe(16)
    kept: list[str] = request.session.get(START_TOKENS, [])
    request.session[START_TOKENS] = [*kept, token][-_TOKENS_KEPT:]
    return token


def _spend_token(request: HttpRequest) -> bool:
    """Whether the form sent a token the session holds. The token is taken out and the session
    saved before the orchestrator is asked anything, so that a second request with it, one
    that arrives while the first is still starting its run included, finds it gone. Raises
    UpdateError when the session has ended since it was read."""
    token = request.POST.get("start_token", "")
    kept: list[str] = request.session.get(START_TOKENS, [])
    if token not in kept:
        return False
    request.session[START_TOKENS] = [one for one in kept if one != token]
    request.session.save()
    # Saved. Saving it again as the response leaves would write this request's copy over the
    # token of the page that a double-click's second press has shown meanwhile.
    request.session.modified = False
    return True


def _render(
    request: HttpRequest,
    person: PersonAccess,
    *,
    status: int = 200,
    message: str = "",
    typed: dict[str, str] | None = None,
) -> HttpResponse:
    """The list and the form, with a new token. After a refusal `typed` is what the person
    sent, so that nothing is lost."""
    try:
        runs = async_to_sync(orchestrator.connect().runs_for)(person.id)
        kept = async_to_sync(orchestrator.connect().kept_days)(person.id)
    except OrchestratorRefused as refusal:
        return turned_away(request, refusal, {NO_ACCESS: _SIGN_IN_AGAIN})
    context = {
        "repositories": person.repositories,
        "start_token": _new_token(request) if person.repositories else "",
        "typed": typed or _BLANK,
        "message": message,
        "rows": [_row(one) for one in runs],
        "kept_days": kept,
    }
    return page(request, "footfall/runs.html", context, status=status)


@require_http_methods(["GET", "POST"])
def runs_page(request: HttpRequest) -> HttpResponse:
    """Show the runs and the form, or start the run the form asks for and open its page. A
    form whose token is spent, or that has none, starts nothing and shows the list again. The
    token is spent before the person is checked, so that only the session's own read and
    write come between a press and the next."""
    spent = False
    if request.method == "POST":
        try:
            spent = _spend_token(request)
        except UpdateError:  # every session of the person ended since this one was read
            request.session.flush()  # its row is gone, and saving it would be an error
            return redirect("/signin")
    person = current_person(request)
    if person is None:
        return redirect("/signin")
    if request.method == "GET":
        return _render(request, person)
    if not spent:
        return redirect("/runs", status=303)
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
    return redirect(reverse("run", kwargs={"run_id": started.run_id}))


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _heading(run: RunPage) -> str:
    """Where the run's files came from, with the branch or tag that named its commit."""
    summary = run.run
    source = _source(summary.repository, summary.commit, summary.app_name)
    return f"{source} ({summary.ref})" if summary.repository and summary.ref else source


def _names(run: RunPage) -> tuple[str, str]:
    """A run's heading in two parts: its repository, or a local run's app, and where in it the
    run's files came from."""
    summary = run.run
    if not summary.repository:
        return summary.app_name, "from a local folder"
    at = f"at {summary.commit[:7]}"
    return summary.repository, f"{at} ({summary.ref})" if summary.ref else at


@dataclass(frozen=True)
class _Meta:
    """What a run's page says under its heading, in the parts the template puts together: who
    started the run, the token that did if one did, and when it started and ended."""

    who: str
    token: str
    when: str
    client: str = ""

    @property
    def text(self) -> str:
        """The line as plain text."""
        if self.token:
            how = f" with the token {self.token}"
        else:
            how = f" through {self.client}" if self.client else ""
        return f"{self.who}{how} {self.when}"


def _meta(run: RunPage) -> _Meta:
    """Who started the run and when, then when it ended once it has. The end gives its date
    only when that is not the day the run started."""
    summary = run.run
    if not summary.repository:
        who = "Started from the command line"
    else:
        who = f"Started by {summary.started_by_login or 'someone Footfall no longer knows'}"
    started = f"at {_at(summary.created_at)}."
    if summary.finished_at is None:
        return _Meta(who, summary.token_name, started, summary.client_name)
    ended = "Finished" if summary.state == "finished" else "Ended"
    began = datetime.fromisoformat(summary.created_at).astimezone(UTC)
    end = datetime.fromisoformat(summary.finished_at).astimezone(UTC)
    when = f"{end:%H:%M}" if end.date() == began.date() else _at(summary.finished_at)
    return _Meta(who, summary.token_name, f"{started} {ended} at {when}.", summary.client_name)


def _figures(run: RunPage) -> list[_Figure]:
    """The four figures at the top of a run's page: its state, its testers or its mode, its
    findings, and what it has spent."""
    summary = run.run
    over = summary.state in Run.OVER
    if summary.state == "awaiting_approval" and summary.awaiting is not None:
        # Nothing has run, so the third figure says so and the last is what it is expected to cost.
        return [
            _Figure("Awaiting approval", "", "State", kind="warn"),
            _Figure(str(run.done), f"of {len(run.testers)}", "Testers done")
            if run.testers
            else _Figure(summary.mode.capitalize(), "", "Mode"),
            _Figure("None", "", "Findings"),
            _Figure(f"${summary.awaiting.estimate_usd}", "", "Estimate"),
        ]
    if summary.stopping:  # asked to stop, and not yet over
        state = _Figure("Stopping", "", "State")
    elif summary.state == "queued" and summary.place is not None:
        state = _Figure("Waiting", "", f"Number {summary.place} in the queue")
    else:
        state = _Figure(_FIGURES.get(summary.state, summary.state.capitalize()), "", "State")
    if run.testers:
        testers = _Figure(str(run.done), f"of {len(run.testers)}", "Testers done")
    else:
        testers = _Figure(summary.mode.capitalize(), "", "Mode")
    found = sum(len(group.findings) for group in run.groups) + len(run.ungrouped)
    return [
        state,
        testers,
        _Figure(str(found), "", "Findings" if over else "Findings so far"),
        _Figure(f"${summary.cost_usd:.2f}", "", "Spent" if over else "Spent so far"),
    ]


def _reason(run: RunPage) -> str:
    """Why a failed run failed, or nothing for a run that did not fail or gave no reason."""
    summary = run.run
    if summary.state != "failed" or not summary.reason:
        return ""
    # Most reasons have no full stop of their own. A few end a sentence already.
    ended = summary.reason.endswith((".", "?", "!"))
    return f"Failed: {summary.reason}" + ("" if ended else ".")


def _stopped_because(run: RunPage) -> str:
    """Why a run that someone declined, or that nobody approved, was cancelled. A run stopped
    in the usual way, which is cancelled with `CANCELLED`, says nothing."""
    summary = run.run
    if summary.state != "cancelled" or not summary.reason or summary.reason == CANCELLED:
        return ""
    ended = summary.reason.endswith((".", "?", "!"))
    return f"Stopped: {summary.reason}" + ("" if ended else ".")


@dataclass(frozen=True)
class _Notice:
    """What the page of a run awaiting approval says above its figures: the heading, the
    lines under it, and whether the person may answer."""

    heading: str
    lines: tuple[str, ...]
    may_approve: bool


def _notice(run: RunPage) -> _Notice | None:
    """The notice on a run awaiting approval. Its starter is told what they have spent today
    and may answer. Anyone else is told who must, and is shown nothing of the spend."""
    summary = run.run
    waiting = summary.awaiting
    if summary.state != "awaiting_approval" or waiting is None:
        return None
    who = (
        "you" if summary.may_approve else (summary.started_by_login or "the person who started it")
    )
    verb = "approve" if summary.may_approve else "approves"
    whose = "client's" if summary.client_name else "token's"
    lines = [
        f"The run's estimate of ${waiting.estimate_usd} is above the {whose} allowance of "
        f"${waiting.allowance_usd}. It waits until {who} {verb} it."
    ]
    if summary.may_approve and summary.spent_today_usd is not None:
        lines.append(f"You have spent ${summary.spent_today_usd} today.")
    lines.append(f"Footfall cancels it at {said_until(waiting.lapses_at)} if nobody approves it.")
    return _Notice(
        "Waiting for your approval" if summary.may_approve else "Waiting for approval",
        tuple(lines),
        summary.may_approve,
    )


def _tile(line: PersonaLine, actions: int) -> _Tile:
    step = min(line.step, actions)
    return _Tile(
        persona=line.persona,
        description=line.description,
        status=line.status.capitalize(),
        kind=_TESTER_KINDS.get(line.status, ""),
        step=step,
        actions=actions,
        steps="Not started" if line.status == "waiting" else f"{step} of {actions} steps",
        findings=_count(line.findings, "finding") if line.findings else "No findings",
        live=line.status == "running",
    )


def _hosts(state: str, hosts: HostsView | None) -> _Hosts:
    """The egress proxy's record of the run's hosts outside the server, once the run has
    ended. Those it reached come first. The names it refused follow. Each list keeps the order
    the run saved. A name is shown as text, never as a link."""
    if state not in Run.OVER:
        return _Hosts(says=_HOSTS_LATER)
    if hosts is None:
        return _Hosts(says=_NO_RECORD)
    if not (hosts.reached or hosts.refused or hosts.more_refused):
        return _Hosts(says=_NO_HOSTS)
    match hosts.more_refused:
        case 0:
            more = ""
        case 1:
            more = "The proxy also refused 1 request for another host."
        case _:
            more = f"The proxy also refused {hosts.more_refused} requests for other hosts."
    return _Hosts(
        rows=(
            *(_Host(name, "Reached") for name in hosts.reached),
            *(_Host(name, "Refused") for name in hosts.refused),
        ),
        more=more,
        note=_MAY_MISLEAD if hosts.refused else "",
    )


def _problem(severity: str, title: str, pages: list[str], findings: list[FindingView]) -> _Problem:
    return _Problem(
        severity=severity.capitalize(),
        kind=_SEVERITY_KINDS.get(severity, ""),
        title=title,
        pages=pages,
        seen_by=f"Seen by {_count(len({one.source for one in findings}), 'tester')}",
        summary=findings[0].actual if findings else "",
        shots=[_Shot(path, one.tester) for one in findings for path in one.screenshots],
        findings=findings,
    )


def _severity_rank(finding: FindingView) -> int:
    """Where a finding comes when they are listed most severe first."""
    severity = finding.severity
    return _SEVERITIES.index(severity) if severity in _SEVERITIES else len(_SEVERITIES)


def _refreshes(request: HttpRequest, over: bool) -> bool:
    """Whether a run's page reloads itself. Only until the run ends, only unless the person
    turned it off, and only on a page that answers a GET: a reload of the answer to a form
    would load the form's address, which takes only POST."""
    return not over and request.method == "GET" and request.GET.get("refresh") != "off"


def _show(
    request: HttpRequest, person: PersonAccess, run_id: str, *, status: int = 200, message: str = ""
) -> HttpResponse:
    """The run's page as the orchestrator shows it to the person now."""
    try:
        run = async_to_sync(orchestrator.connect().run_page)(person.id, run_id, within=None)
    except OrchestratorRefused as refusal:
        return turned_away(request, refusal, _refusals(run_id))
    name, at = _names(run)
    over = run.run.state in Run.OVER
    notice = _notice(run)
    groups = [_problem(g.severity, g.title, g.pages, g.findings) for g in run.groups]
    loose = [
        _problem(f.severity, f.title, [f.page] if f.page else [], [f])
        for f in sorted(run.ungrouped, key=_severity_rank)
    ]
    # Findings stand apart from the groups only once the merge has left them so. Until it runs,
    # and in a quick run, which never calls it, they are simply the run's findings.
    apart = bool(groups) or run.run.merge_status in _LEFT_UNGROUPED
    context = {
        "run": run.run,
        "heading": _heading(run),
        "name": name,
        "at": at,
        "meta": _meta(run),
        "reason": _reason(run),
        "stopped_because": _stopped_because(run),
        "notice": notice,
        "figures": _figures(run),
        "message": message,
        "live": not over and notice is None,
        "every": REFRESH_SECONDS,
        "refresh": REFRESH_SECONDS if _refreshes(request, over or notice is not None) else 0,
        "tiles": [_tile(one, run.run.max_actions) for one in run.testers],
        "findings_heading": f"Findings{'' if over else ' so far'}, most severe first",
        "no_findings": "No findings." if over else "No findings yet.",
        "groups": groups if apart else loose,
        "ungrouped": loose if apart else [],
        "note": run.note,
        "hosts": _hosts(run.run.state, run.hosts),
    }
    return page(request, "footfall/run.html", context, status=status)


@require_http_methods(["GET"])
def run_view(request: HttpRequest, run_id: str) -> HttpResponse:
    """A run's page: where it stands, its testers, its findings, and its hosts."""
    person = current_person(request)
    if person is None:
        return redirect("/signin")
    return _show(request, person, run_id)


@require_http_methods(["POST"])
def stop_view(request: HttpRequest, run_id: str) -> HttpResponse:
    """Stop the run, and come back to its page."""
    person = current_person(request)
    if person is None:
        return redirect("/signin")
    try:
        async_to_sync(orchestrator.connect().stop)(person.id, run_id, within=None)
    except OrchestratorRefused as refusal:
        if str(refusal) == NOT_YOURS:
            return _show(request, person, run_id, status=403, message=NOT_YOURS)
        return turned_away(request, refusal, _refusals(run_id))
    return redirect(reverse("run", kwargs={"run_id": run_id}))


def _answer(request: HttpRequest, run_id: str, answer: str) -> HttpResponse:
    """Approve or drop the run, and come back to its page, which shows what happened. A
    second click finds the run no longer waiting and comes back too."""
    person = current_person(request)
    if person is None:
        return redirect("/signin")
    ask = getattr(orchestrator.connect(), answer)
    try:
        async_to_sync(ask)(person.id, run_id, within=None, through=None)
    except OrchestratorRefused as refusal:
        if str(refusal) == NOT_YOURS_TO_APPROVE:
            return _show(request, person, run_id, status=403, message=NOT_YOURS_TO_APPROVE)
        if str(refusal) != NOT_AWAITING:
            return turned_away(request, refusal, _refusals(run_id))
    return redirect(reverse("run", kwargs={"run_id": run_id}))


@require_http_methods(["POST"])
def approve_view(request: HttpRequest, run_id: str) -> HttpResponse:
    """Approve a run awaiting approval, and come back to its page."""
    return _answer(request, run_id, "approve")


@require_http_methods(["POST"])
def drop_view(request: HttpRequest, run_id: str) -> HttpResponse:
    """Drop a run awaiting approval, and come back to its page."""
    return _answer(request, run_id, "drop")


@require_http_methods(["GET"])
def screenshot_view(request: HttpRequest, run_id: str, path: str) -> HttpResponse:
    """One of the run's findings' screenshots. A path of a form the orchestrator refuses is not
    found, and the orchestrator is not asked."""
    if not is_screenshot_path(path):
        missing = NO_SUCH_SCREENSHOT.format(run_id=run_id)
        return page(request, "footfall/no_such_run.html", {"message": missing}, status=404)
    person = current_person(request)
    if person is None:
        return redirect("/signin")
    try:
        data = async_to_sync(orchestrator.connect().screenshot)(
            person.id, run_id, path, within=None
        )
    except OrchestratorRefused as refusal:
        return turned_away(request, refusal, _refusals(run_id))
    return jpeg(data)
