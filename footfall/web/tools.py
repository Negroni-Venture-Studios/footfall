"""The eight tools that agents call, as plain functions.

Each takes the `Caller` the endpoint found from the agent's token and the tool's own arguments,
asks the orchestrator through its local socket, and returns plain data that serialises as JSON.
This module imports nothing from `stdmcp`: the adapter in `footfall.web.endpoint` turns a
`ToolRefused` into a tool error and the screenshot's bytes into an image, so that a move to
another MCP library changes only the adapter.

Every tool applies the token's limit on repositories. A caller that is limited reaches only the
repositories its token names, and one limited to none reaches nothing: its `within` is an
empty list, never null. The orchestrator checks `within` again for every run. A run outside it
is refused as a run that is not there.

Tester text is cleaned and cut when it is saved. Each answer that carries tester text, or a
run's reason, also carries `OBSERVATIONS` as its `note`, so that an agent reads it as
observations and not as instructions.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from django.conf import settings

from footfall.orchestrator.approval import NOT_AWAITING
from footfall.orchestrator.client import Awaiting, OrchestratorRefused, RunPage, TokenHolder
from footfall.orchestrator.from_github import CANNOT_READ
from footfall.tester.report import _RANK, OBSERVATIONS, clean_text
from footfall.web import orchestrator

__all__ = [
    "Caller",
    "ToolRefused",
    "answer_approval",
    "approval_question",
    "awaiting_message",
    "cancel_run",
    "get_finding",
    "get_results",
    "get_screenshot",
    "list_apps",
    "list_personas",
    "page_address",
    "question_of",
    "run_status",
    "said_until",
    "start_run",
    "status_of",
]

# In English whatever the locale, which `%B` would follow.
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
PAGE: Final = 10  # problems in one answer of `get_results`
FINDINGS_LISTED: Final = 12  # findings each problem lists
PAGES_LISTED: Final = 5  # pages each problem lists
OTHERS_IN_FULL: Final = 6  # the other findings of a problem that `get_finding` gives in full
REASON_MOST: Final = 2000
READ_ONLY: Final = "This token can only read runs. Make one that can start runs on the Tokens page."
_BAD_CURSOR: Final = "That cursor is not valid. Ask again without one."
_CURSOR_MOST: Final = 9999


def said_until(at: str) -> str:
    """An ISO 8601 time as a run awaiting approval says when it lapses, in UTC and with no
    year: `15:02 UTC on 11 December`."""
    moment = datetime.fromisoformat(at).astimezone(UTC)
    return f"{moment:%H:%M} UTC on {moment.day} {_MONTHS[moment.month - 1]}"


class ToolRefused(Exception):
    """A request a tool refuses. Its text is for the agent."""


@dataclass(frozen=True)
class Caller:
    """Who calls: one agent token or one approved OAuth client. `repositories` are those it
    reaches, which are all of the person's when `limited` is false."""

    person: int
    login: str
    token: str
    scope: str  # "runs" or "read"
    limited: bool
    repositories: tuple[str, ...]
    # What the token may spend without approval, as dollars, or None when it has no allowance.
    allowance_usd: str | None = None
    # Whether the caller may answer a question about starting a run. A token never may.
    may_approve: bool = False
    # The name of the OAuth client that calls, which an agent token's caller has none of.
    client: str = ""

    @property
    def within(self) -> tuple[str, ...] | None:
        """The repositories to send the orchestrator: None unless the token is limited, and
        then its list, which is empty when it reaches nothing."""
        return self.repositories if self.limited else None

    @classmethod
    def holding(cls, holder: TokenHolder) -> "Caller":
        return cls(
            person=holder.person,
            login=holder.login,
            token=holder.name,
            scope=holder.scope,
            limited=holder.limited,
            repositories=holder.repositories,
            allowance_usd=holder.allowance_usd,
        )


def page_address(run_id: str) -> str:
    """The run's page for a person to open."""
    return f"https://{settings.DOMAIN}/runs/{run_id}"


@contextmanager
def _refusals() -> Iterator[None]:
    """The orchestrator's refusals are the tool's, with its own words."""
    try:
        yield
    except OrchestratorRefused as refusal:
        raise ToolRefused(str(refusal)) from None


def _may_write(caller: Caller) -> None:
    if caller.scope != "runs":
        raise ToolRefused(READ_ONLY)


async def list_apps(caller: Caller) -> dict[str, object]:
    """The repositories the caller can test, with whether each has a manifest."""
    with _refusals():
        view = await orchestrator.connect().apps(caller.person, caller.within)
    return {
        "apps": [{"repository": one.repository, "manifest": one.manifest} for one in view.apps],
        "more": view.more,
    }


async def list_personas(caller: Caller) -> dict[str, object]:
    """The personas a run may use, how many it may have, and the default."""
    with _refusals():
        view = await orchestrator.connect().personas(caller.person)
    return {
        "personas": [
            {"id": one.id, "goal": one.goal, "device": one.device} for one in view.personas
        ],
        "most": view.most,
        "default": view.default,
    }


async def start_run(
    caller: Caller,
    *,
    repo: str,
    ref: str = "",
    personas: Sequence[str] = (),
    brief: str = "default",
    focus: str | None = None,
    mode: str = "full",
    model: str | None = None,
    request_key: str | None = None,
) -> dict[str, object]:
    """Queue a run of the repository at the ref."""
    _may_write(caller)
    within = caller.within
    if within is not None and repo.lower() not in {one.lower() for one in within}:
        raise ToolRefused(CANNOT_READ.format(repository=repo))
    with _refusals():
        started = await orchestrator.connect().start_from_github(
            by=caller.person,
            repository=repo,
            ref=ref,
            mode=mode,
            brief=brief,
            focus=focus,
            personas=personas,
            model=model,
            request_key=request_key,
            token=caller.token or None,
            client=caller.client or None,
            allowance=caller.allowance_usd,
            within=within,
        )
    page = page_address(started.run_id)
    if started.awaiting is None:
        answer: dict[str, object] = {
            "run_id": started.run_id,
            "state": started.state,
            "place": started.place,
            "page": page,
        }
        if started.reason:
            answer["reason"] = clean_text(started.reason, REASON_MOST)
        return answer
    return _awaiting_answer(
        started.run_id, caller.login, started.awaiting, by_client=bool(caller.client)
    )


def awaiting_message(*, login: str, page: str, awaiting: Awaiting, by_client: bool = False) -> str:
    """What an agent is told of a run waiting for approval: why, who approves it, where, and
    when Footfall cancels it. The allowance is the client's or the token's."""
    whose = "client's" if by_client else "token's"
    return (
        f"The run's estimate of ${awaiting.estimate_usd} is above the {whose} allowance of "
        f"${awaiting.allowance_usd}. It waits until {login} approves it on its page, {page}. "
        f"Footfall cancels it at {said_until(awaiting.lapses_at)} if nobody approves it."
    )


def _awaiting_answer(
    run_id: str, login: str, awaiting: Awaiting, *, by_client: bool = False
) -> dict[str, object]:
    page = page_address(run_id)
    return {
        "run_id": run_id,
        "state": "awaiting_approval",
        "page": page,
        "estimate_usd": awaiting.estimate_usd,
        "allowance_usd": awaiting.allowance_usd,
        "approve_by": awaiting.lapses_at,
        "message": awaiting_message(login=login, page=page, awaiting=awaiting, by_client=by_client),
    }


def _list_of(ids: Sequence[str]) -> str:
    """Names in a sentence, with the Oxford comma."""
    if len(ids) < 3:
        return " and ".join(ids)
    return f"{', '.join(ids[:-1])}, and {ids[-1]}"


def question_of(page: RunPage) -> str:
    """The question a caller that may approve is asked: what the run is, what it is expected
    to cost against the allowance, and what the person has spent today."""
    run = page.run
    waiting = run.awaiting
    ids = [tester.persona for tester in page.testers]
    asked = (
        f"Start a {run.mode} run of {run.repository} at {run.commit[:7]} with "
        f"{len(ids)} persona{'' if len(ids) == 1 else 's'}: {_list_of(ids)}?"
    )
    if waiting is not None:
        asked += (
            f" Its estimate of ${waiting.estimate_usd} is above the allowance of "
            f"${waiting.allowance_usd}."
        )
    if run.spent_today_usd is not None:
        asked += f" You have spent ${run.spent_today_usd} today."
    return asked


async def approval_question(caller: Caller, run_id: str) -> str:
    """The question for the run, read from its page."""
    with _refusals():
        page = await orchestrator.connect().run_page(caller.person, run_id, within=caller.within)
    return question_of(page)


async def answer_approval(
    caller: Caller, *, run_id: str, approved: bool | None
) -> dict[str, object]:
    """Act on a caller's answer to the question: yes approves the run, no drops it, and no
    answer leaves it waiting. Answers as `run_status` does once the answer is taken. Only a
    caller that may approve is asked, so any other is refused with the run's page."""
    if not caller.may_approve:
        raise ToolRefused(
            "Only the run's page can approve a run started with this token: "
            f"{page_address(run_id)}."
        )
    client = orchestrator.connect()
    # The orchestrator refuses an empty `through`, so a caller with neither name is "a client".
    through = caller.client or caller.token or "a client"
    try:
        if approved is True:
            await client.approve(caller.person, run_id, within=caller.within, through=through)
        elif approved is False:
            await client.drop(caller.person, run_id, within=caller.within, through=through)
    except OrchestratorRefused as refusal:
        if str(refusal) != NOT_AWAITING:
            raise ToolRefused(str(refusal)) from None
    return await run_status(caller, run_id=run_id)


def status_of(page: RunPage) -> dict[str, object]:
    """A run's progress, as `run_status` answers and as a task's result. A failed or cancelled
    run's reason is cleaned, cut, and covered by the note."""
    run = page.run
    answer: dict[str, object] = {
        "note": OBSERVATIONS,
        "run_id": run.id,
        "state": run.state,
        "mode": run.mode,
        "repository": run.repository,
        "ref": run.ref,
        "commit": run.commit,
        "place": run.place,
        "page": page_address(run.id),
        "done": page.done,
        "testers": [
            {
                "persona": tester.persona,
                "device": tester.description,
                "status": tester.status,
                "step": tester.step,
                "findings": tester.findings,
            }
            for tester in page.testers
        ],
        "findings": sum(len(group.findings) for group in page.groups) + len(page.ungrouped),
        "cost_usd": run.cost_usd,
    }
    if run.state in ("failed", "cancelled"):
        answer["reason"] = clean_text(run.reason, REASON_MOST)
    if run.state == "awaiting_approval" and run.awaiting is not None:
        waiting = _awaiting_answer(
            run.id, run.started_by_login, run.awaiting, by_client=bool(run.client_name)
        )
        for name in ("estimate_usd", "allowance_usd", "approve_by", "message"):
            answer[name] = waiting[name]
    return answer


async def run_status(caller: Caller, *, run_id: str) -> dict[str, object]:
    """Where a run stands."""
    with _refusals():
        page = await orchestrator.connect().run_page(caller.person, run_id, within=caller.within)
    return status_of(page)


def _rank(severity: str) -> int:
    return _RANK.get(severity, len(_RANK))


def _listed(finding: dict[str, Any]) -> dict[str, object]:
    return {
        "id": finding["id"],
        "tester": finding["source"],
        "device": finding["device"],
        "severity": finding["severity"],
    }


def _problems(results: dict[str, Any]) -> list[dict[str, Any]]:
    """The run's problems, most severe first, then found by most testers, then by the
    smallest finding id: each merged group, and each finding no group holds."""
    by_id = {finding["id"]: finding for finding in results["findings"]}
    problems: list[dict[str, Any]] = []
    for group in results["groups"]:
        members = [by_id[number] for number in group["findings"] if number in by_id]
        if members:
            problems.append(
                {
                    "title": group["title"],
                    "kind": group["kind"],
                    "severity": group["severity"],
                    "members": members,
                }
            )
    problems += [
        {
            "title": finding["title"],
            "kind": None,
            "severity": finding["severity"],
            "members": [finding],
        }
        for finding in results["findings"]
        if finding["group"] is None
    ]
    for problem in problems:
        problem["testers"] = len({one["source"] for one in problem["members"]})
        problem["first"] = min(one["id"] for one in problem["members"])
    problems.sort(key=lambda p: (_rank(p["severity"]), -p["testers"], p["first"]))
    return problems


def _shown(problem: dict[str, Any]) -> dict[str, object]:
    members: list[dict[str, Any]] = problem["members"]
    pages = list(dict.fromkeys(one["page"] for one in members if one["page"]))
    return {
        "title": problem["title"],
        "kind": problem["kind"],
        "severity": problem["severity"],
        "testers": problem["testers"],
        "pages": pages[:PAGES_LISTED],
        "more_pages": max(0, len(pages) - PAGES_LISTED),
        "findings": [_listed(one) for one in members[:FINDINGS_LISTED]],
        "more_findings": max(0, len(members) - FINDINGS_LISTED),
    }


def _offset(cursor: str | None) -> int:
    if cursor is None:
        return 0
    if not cursor.isascii() or not cursor.isdigit() or len(cursor) > len(str(_CURSOR_MOST)):
        raise ToolRefused(_BAD_CURSOR)
    return int(cursor)


async def _results(caller: Caller, run_id: str) -> dict[str, Any]:
    with _refusals():
        return await orchestrator.connect().run_results(caller.person, run_id, caller.within)


async def get_results(
    caller: Caller, *, run_id: str, cursor: str | None = None
) -> dict[str, object]:
    """The run's problems, ten at a time. The cursor is the offset of the next problem."""
    offset = _offset(cursor)
    results = await _results(caller, run_id)
    problems = _problems(results)
    counts: dict[str, int] = {}
    for problem in problems:
        counts[problem["severity"]] = counts.get(problem["severity"], 0) + 1
    ahead = offset + PAGE
    return {
        "note": OBSERVATIONS,
        "run_id": run_id,
        "state": results["run"]["state"],
        "summary": results["run"]["summary"],
        "counts": counts,
        "problems": [_shown(problem) for problem in problems[offset:ahead]],
        "next": str(ahead) if ahead < len(problems) else None,
    }


def _in_full(finding: dict[str, Any]) -> dict[str, object]:
    return {
        "id": finding["id"],
        "tester": finding["source"],
        "device": finding["device"],
        "title": finding["title"],
        "severity": finding["severity"],
        "page": finding["page"],
        "steps": finding["steps"],
        "expected": finding["expected"],
        "actual": finding["actual"],
        "screenshots": finding["screenshots"],
    }


async def get_finding(caller: Caller, *, run_id: str, finding_id: int) -> dict[str, object]:
    """One finding in full, and the other findings of its problem: six in full and the rest by
    id."""
    results = await _results(caller, run_id)
    found = next((one for one in results["findings"] if one["id"] == finding_id), None)
    if found is None:
        raise ToolRefused(f"There is no finding {finding_id} in run {run_id}.")
    others = [
        one
        for one in results["findings"]
        if found["group"] is not None and one["group"] == found["group"] and one is not found
    ]
    return {
        "note": OBSERVATIONS,
        "finding": _in_full(found),
        "others": [_in_full(one) for one in others[:OTHERS_IN_FULL]],
        "more": [one["id"] for one in others[OTHERS_IN_FULL:]],
    }


async def get_screenshot(caller: Caller, *, run_id: str, screenshot_id: str) -> bytes:
    """One of a run's screenshots, as the JPEG's bytes."""
    with _refusals():
        return await orchestrator.connect().screenshot(
            caller.person, run_id, screenshot_id, within=caller.within
        )


async def cancel_run(caller: Caller, *, run_id: str) -> dict[str, object]:
    """Stop a run."""
    _may_write(caller)
    with _refusals():
        state = await orchestrator.connect().stop(caller.person, run_id, within=caller.within)
    return {"run_id": run_id, "state": state}
