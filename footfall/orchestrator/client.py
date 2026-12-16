"""The command line's side of the orchestrator's socket.

`OrchestratorClient` sends one request per connection and awaits its reply, as the runner's
client does. Every failure is raised as OrchestratorError: OrchestratorUnreachable when
nothing answers on the socket, and OrchestratorRefused, with the orchestrator's own message,
when it refused the request.

The rest is what `footfall run` and `footfall test` do around a request. The command line
checks the folder as phase 1 did, resolves the personas, makes the run's id, copies the
folder into the run's workspace, and only then asks the orchestrator to start the run. It
holds a lock on the workspace from before the copy until the orchestrator answers. A
refusal deletes the copy. While it waits for the run to end, an interruption asks the
orchestrator to cancel it.
"""

import asyncio
import base64
import contextlib
import functools
import json
import logging
import math
import os
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final, TextIO, cast

from footfall.client_metadata import NAME_MOST, REDIRECTS_MOST, redirect_fit
from footfall.manifest import load_brief, load_manifest, require_listed
from footfall.orchestrator.doctor import Check
from footfall.orchestrator.export import (
    export_run,
    format_table,
    prepare_results,
    reports_from,
)
from footfall.orchestrator.instance_settings import Source
from footfall.orchestrator.run import APP_OUTPUT
from footfall.personas import Persona, load_devices, load_personas, select
from footfall.runs.models import Run, new_run_id
from footfall.spend import is_amount
from footfall.tester.model import model_from_spec
from footfall.tester.report import PersonaReport
from footfall.workspace import (
    Listing,
    LocalRunError,
    copy_folder,
    hold_workspace,
    list_files,
    name_untracked,
    refuse_a_link_into,
    shown,
    worktree_top,
)

__all__ = [
    "OVER",
    "App",
    "Awaiting",
    "ClientApproved",
    "ClientDocument",
    "FindingView",
    "GroupView",
    "HostsView",
    "OrchestratorClient",
    "OrchestratorError",
    "OrchestratorRefused",
    "OrchestratorUnreachable",
    "PersonAccess",
    "PersonaLine",
    "PersonaStatus",
    "RunLine",
    "RunListing",
    "RunPage",
    "RunStatus",
    "RunSummary",
    "SignIn",
    "Started",
    "TokenHolder",
    "TokenRow",
    "TokensView",
    "checks_line",
    "export_results",
    "failure_of",
    "parse_started",
    "parse_token_holder",
    "parse_tokens",
    "results_table",
    "results_text",
    "submit_folder",
    "table_of",
    "wait_for",
]

LOG = logging.getLogger(__name__)

# A run's results are its largest reply: every finding of up to 32 personas, each field cut to
# its cap, which JSON's escapes can make several times longer.
_REPLY_LIMIT: Final = 64 * 1024 * 1024
_GARBLED: Final = "the orchestrator sent a reply this client does not understand"
OVER: Final = frozenset(Run.OVER)
POLL_SECONDS = 2.0  # between two looks at a run being waited for; read when used
RETRY_SECONDS = 1.0  # between two cancels of a run the orchestrator did not know; read when used
CANCEL_TIMEOUT = 10.0  # the most an interrupted command waits for its run to be cancelled


class OrchestratorError(Exception):
    """A request the orchestrator refused or did not answer."""


class OrchestratorUnreachable(OrchestratorError):
    """Nothing answers on the orchestrator's socket."""


class OrchestratorRefused(OrchestratorError):
    """The orchestrator refused the request; the message is its own."""


@dataclass(frozen=True)
class Awaiting:
    """What a run waiting for approval is waiting on: its estimate and the allowance it was
    judged against, each in dollars, and when it is cancelled if nobody approves it."""

    estimate_usd: str
    allowance_usd: str
    lapses_at: str


@dataclass(frozen=True)
class Started:
    run_id: str
    place: int
    state: str = "queued"
    awaiting: Awaiting | None = None
    # Why a run a retried start found has ended, when it has ended with a reason.
    reason: str = ""


@dataclass(frozen=True)
class App:
    """Where the GitHub App stands: whether it exists and is installed, and what the setup
    page shows of it."""

    created: bool
    installed: bool
    slug: str | None
    client_id: str | None
    owner: str | None
    organisation: bool
    settings_url: str | None


@dataclass(frozen=True)
class SignIn:
    """Who signed in, and whether this instance lets them in; `reason` says why not."""

    id: int
    login: str
    allowed: bool
    admin: bool
    reason: str


@dataclass(frozen=True)
class PersonAccess:
    """What the last check found for a person: whether they may sign in, whether they are an
    admin, when it was made (ISO 8601), and the repositories they can read."""

    id: int
    login: str
    allowed: bool
    admin: bool
    checked_at: str
    repositories: list[str]
    # When the person was last refused, as ISO 8601, or None. Only `oauth_person` answers it.
    void_before: str | None = None
    # The hosts Settings lists as allowed clients, none for any client. Only `oauth_person`
    # answers it, and it must.
    allowed_clients: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClientDocument:
    """What the orchestrator kept of a client's metadata document: the client's name, which may
    be empty, its redirect addresses, and how many seconds to keep them."""

    name: str
    redirect_uris: tuple[str, ...]
    max_age: int


@dataclass(frozen=True)
class ClientApproved:
    """What the orchestrator accepted when a person approved an OAuth client: the scope, the
    repositories as GitHub spells them (none for all the person can read), and the allowance
    in dollars, which a read approval does not have."""

    scope: str
    repositories: tuple[str, ...]
    allowance_usd: str | None


@dataclass(frozen=True)
class SettingValue:
    """A value in Settings as it stands: the effective `value` as text, `set` the text held in
    Settings (empty when it is not set there), and where `value` comes from."""

    value: str
    set: str
    source: Source


@dataclass(frozen=True)
class KeyView:
    """The Anthropic key, as far as Settings may show it: its last four characters and where
    it comes from."""

    last4: str
    source: Source


@dataclass(frozen=True)
class PersonSpend:
    """An allowed person, their ceiling for a day, the part of it their own setting holds
    (empty when there is none), and what their runs have cost today and this month, all in
    dollars as text with two decimals."""

    id: int
    login: str
    ceiling_usd: str
    ceiling_set: str
    today_usd: str
    month_usd: str


@dataclass(frozen=True)
class SettingsView:
    """What the Settings page shows."""

    values: dict[str, SettingValue]
    key: KeyView | None
    people: list[PersonSpend]
    personas: list[str]
    organisation: bool


@dataclass(frozen=True)
class AuditEntry:
    """One entry of the audit log: who did what, and when."""

    id: int
    at: str  # ISO 8601, in UTC
    action: str
    login: str
    detail: str


@dataclass(frozen=True)
class AuditPage:
    """Up to 50 entries, newest first, and whether older ones remain."""

    entries: list[AuditEntry]
    more: bool


@dataclass(frozen=True)
class TokenRow:
    """One of a person's agent tokens as the Tokens page lists it: its scope, `runs` or `read`;
    the repositories it is limited to, none for every one; its allowance in dollars as text
    with two decimals, None for a read-only token; and when it expires and was last used, in
    ISO 8601, each None for never."""

    id: int
    name: str
    scope: str
    repositories: tuple[str, ...]
    allowance_usd: str | None
    expires_at: str | None
    last_used_at: str | None


@dataclass(frozen=True)
class TokensView:
    """What the Tokens page shows: a person's unexpired tokens, newest first, and the most and
    the default for a new token's allowance, in dollars as text with two decimals."""

    tokens: tuple[TokenRow, ...]
    allowance_most: str
    allowance_default: str


@dataclass(frozen=True)
class TokenHolder:
    """Whom an agent token speaks for: the person, the token's scope, whether it is limited to
    some repositories, the repositories it reaches, its allowance, and its name."""

    person: int
    login: str
    scope: str
    limited: bool
    repositories: tuple[str, ...]
    allowance_usd: str | None
    name: str = ""


@dataclass(frozen=True)
class AppLine:
    """A repository a person can read, and whether it has a manifest on its default branch:
    None when GitHub did not say in time."""

    repository: str
    manifest: bool | None


@dataclass(frozen=True)
class AppsView:
    """The repositories `apps` lists, and how many more there are."""

    apps: list[AppLine]
    more: int


@dataclass(frozen=True)
class PersonaChoice:
    """A shipped persona: its id, its goal, and its device as a run's page describes it."""

    id: str
    goal: str
    device: str


@dataclass(frozen=True)
class PersonasView:
    """The shipped personas, the most a run may have, and those a run has when it names
    none."""

    personas: list[PersonaChoice]
    most: int
    default: list[str]


@dataclass(frozen=True)
class PersonaStatus:
    persona: str
    status: str
    reason: str


@dataclass(frozen=True)
class RunStatus:
    run_id: str
    state: str
    reason: str
    mode: str
    place: int | None
    merge_status: str
    cost_usd: float
    personas: list[PersonaStatus]


@dataclass(frozen=True)
class RunLine:
    run_id: str
    state: str
    mode: str
    app_name: str
    created_at: str
    finished_at: str | None


@dataclass(frozen=True)
class RunListing:
    """A run as a person's list of runs shows it. A local run's repository, ref and commit are
    empty, and so is the login of a run nobody started or someone Footfall no longer knows.
    `findings` and `testers` count the run's findings and the testers it has started."""

    id: str
    state: str
    mode: str
    app_name: str
    repository: str
    ref: str
    commit: str
    started_by_login: str
    created_at: str
    finished_at: str | None
    findings: int
    testers: int
    # The name of the agent token that started the run; blank when no token did.
    token_name: str = ""
    # The name of the OAuth client that started the run; blank when none did.
    client_name: str = ""


@dataclass(frozen=True)
class RunSummary:
    """The top of a run's page. A local run's repository, ref and commit are empty, and so is
    the login of a run nobody started or someone Footfall no longer knows. `place` is the
    run's place in the queue while it waits there. `may_stop` is whether the person who asked
    may stop the run now: they started it or are an admin, and it is neither over nor already
    stopping. `stopping` is whether someone has asked the run to stop and it has not yet
    ended. `max_actions` is how many actions each tester may take."""

    id: str
    state: str
    reason: str
    mode: str
    app_name: str
    repository: str
    ref: str
    commit: str
    started_by_login: str
    created_at: str
    started_at: str | None
    finished_at: str | None
    place: int | None
    cost_usd: float
    merge_status: str
    may_stop: bool
    stopping: bool
    max_actions: int
    # The name of the agent token that started the run; blank when no token did.
    token_name: str = ""
    # The name of the OAuth client that started the run; blank when none did.
    client_name: str = ""
    # For a run awaiting approval: its estimate, the allowance it was judged against, and when
    # it lapses. `may_approve` is true only for the person who started it, who is then also
    # told `spent_today_usd`, and who does not stop it.
    awaiting: Awaiting | None = None
    may_approve: bool = False
    spent_today_usd: str | None = None


@dataclass(frozen=True)
class PersonaLine:
    """One tester of a run: its persona's id, how its device and browser are set, its status,
    the last step it saved, and how many findings it has made."""

    persona: str
    description: str
    status: str
    step: int
    findings: int


@dataclass(frozen=True)
class FindingView:
    """One finding as a tester, or the scripted checks, reported it. Its text is the tester's
    observation. Each screenshot is a path in the run's folder of results."""

    tester: str
    source: str
    title: str
    severity: str
    page: str
    steps: list[str]
    expected: str
    actual: str
    screenshots: list[str]


@dataclass(frozen=True)
class GroupView:
    """Findings the merge took to be one problem, and the pages they were seen on."""

    title: str
    kind: str
    severity: str
    pages: list[str]
    findings: list[FindingView]


@dataclass(frozen=True)
class HostsView:
    """The hosts outside the server that a run's containers reached through the egress proxy
    and the names it refused them. Each list is as the run saved it. `more_refused` counts the
    requests the proxy refused for names past those it kept. The code under test chose each
    refused name. A saved name may also hold a redaction. Nothing checks these names as host
    names or looks them up."""

    reached: list[str]
    refused: list[str]
    more_refused: int


@dataclass(frozen=True)
class RunPage:
    """What a run's page shows: the run, its testers and how many of them are done, its
    groups of findings most severe first, the findings no group holds, the note that the
    findings are the testers' observations, and the run's hosts. `hosts` is None until the
    run has saved them. It stays None when Footfall has no record of them."""

    run: RunSummary
    testers: list[PersonaLine]
    done: int
    groups: list[GroupView]
    ungrouped: list[FindingView]
    note: str
    hosts: HostsView | None = None


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise OrchestratorError(_GARBLED)
    return value


def _list(value: object) -> list[Any]:
    if not isinstance(value, list):
        raise OrchestratorError(_GARBLED)
    return value


def _text(data: Mapping[str, Any], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str):
        raise OrchestratorError(_GARBLED)
    return value


def _bool(data: Mapping[str, Any], name: str) -> bool:
    value = data.get(name)
    if not isinstance(value, bool):
        raise OrchestratorError(_GARBLED)
    return value


def _listed(within: Sequence[str] | None) -> list[str] | None:
    """`within` as a request carries it: null for no limit, and a list, empty or not, for one."""
    return None if within is None else list(within)


def _optional_bool(data: Mapping[str, Any], name: str) -> bool | None:
    return None if data.get(name) is None else _bool(data, name)


def _optional_text(data: Mapping[str, Any], name: str) -> str | None:
    value = data.get(name)
    return None if value is None else _text(data, name)


def _whole(data: Mapping[str, Any], name: str) -> int:
    value = data.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise OrchestratorError(_GARBLED)
    return value


def _number(data: Mapping[str, Any], name: str) -> float:
    value = data.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise OrchestratorError(_GARBLED)
    return float(value)


def _source(data: Mapping[str, Any]) -> Source:
    value = data.get("source")
    if value not in ("settings", "environment", "default"):
        raise OrchestratorError(_GARBLED)
    return cast("Source", value)


def _setting(value: object) -> SettingValue:
    data = _object(value)
    return SettingValue(_text(data, "value"), _text(data, "set"), _source(data))


def _key(value: object) -> KeyView | None:
    if value is None:
        return None
    data = _object(value)
    return KeyView(_text(data, "last4"), _source(data))


def _person_spend(value: object) -> PersonSpend:
    data = _object(value)
    return PersonSpend(
        id=_whole(data, "id"),
        login=_text(data, "login"),
        ceiling_usd=_text(data, "ceiling_usd"),
        ceiling_set=_text(data, "ceiling_set"),
        today_usd=_text(data, "today_usd"),
        month_usd=_text(data, "month_usd"),
    )


def _audit_entry(value: object) -> AuditEntry:
    data = _object(value)
    return AuditEntry(
        id=_whole(data, "id"),
        at=_text(data, "at"),
        action=_text(data, "action"),
        login=_text(data, "login"),
        detail=_text(data, "detail"),
    )


def _persona_line(value: object) -> PersonaLine:
    data = _object(value)
    return PersonaLine(
        persona=_text(data, "persona"),
        description=_text(data, "description"),
        status=_text(data, "status"),
        step=_whole(data, "step"),
        findings=_whole(data, "findings"),
    )


def _finding_view(value: object) -> FindingView:
    data = _object(value)
    return FindingView(
        tester=_text(data, "tester"),
        source=_text(data, "source"),
        title=_text(data, "title"),
        severity=_text(data, "severity"),
        page=_text(data, "page"),
        steps=_texts(data.get("steps")),
        expected=_text(data, "expected"),
        actual=_text(data, "actual"),
        screenshots=_texts(data.get("screenshots")),
    )


def _group_view(value: object) -> GroupView:
    data = _object(value)
    return GroupView(
        title=_text(data, "title"),
        kind=_text(data, "kind"),
        severity=_text(data, "severity"),
        pages=_texts(data.get("pages")),
        findings=[_finding_view(one) for one in _list(data.get("findings"))],
    )


def _texts(value: object) -> list[str]:
    items = _list(value)
    if not all(isinstance(item, str) for item in items):
        raise OrchestratorError(_GARBLED)
    return items


def _hosts_view(value: object) -> HostsView | None:
    """A run's hosts, or None when it has none. The names are checked only as texts, because
    a saved name may hold a redaction."""
    if value is None:
        return None
    data = _object(value)
    more = _whole(data, "more_refused")
    if more < 0:
        raise OrchestratorError(_GARBLED)
    return HostsView(
        reached=_texts(data.get("reached")),
        refused=_texts(data.get("refused")),
        more_refused=more,
    )


def _app(value: object) -> App:
    data = _object(value)
    return App(
        created=_bool(data, "created"),
        installed=_bool(data, "installed"),
        slug=_optional_text(data, "slug"),
        client_id=_optional_text(data, "client_id"),
        owner=_optional_text(data, "owner"),
        organisation=_bool(data, "organisation"),
        settings_url=_optional_text(data, "settings_url"),
    )


def _decode(line: bytes) -> object:
    try:
        reply = json.loads(line)
    except (ValueError, RecursionError) as error:
        raise OrchestratorError(_GARBLED) from error
    if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool):
        raise OrchestratorError(_GARBLED)
    if not reply["ok"]:
        message = reply.get("error")
        raise OrchestratorRefused(message if isinstance(message, str) else _GARBLED)
    return reply.get("result")


def parse_runs(value: object) -> list[RunListing]:
    """A reply to `runs_for`: the runs a person may see, newest first."""
    return [
        RunListing(
            id=_text(line, "id"),
            state=_text(line, "state"),
            mode=_text(line, "mode"),
            app_name=_text(line, "app_name"),
            repository=_text(line, "repository"),
            ref=_text(line, "ref"),
            commit=_text(line, "commit"),
            started_by_login=_text(line, "started_by_login"),
            created_at=_text(line, "created_at"),
            finished_at=_optional_text(line, "finished_at"),
            findings=_whole(line, "findings"),
            testers=_whole(line, "testers"),
            token_name=_text(line, "token_name"),
            client_name=_optional_text(line, "client_name") or "",
        )
        for line in map(_object, _list(value))
    ]


def parse_run_page(value: object) -> RunPage:
    """A reply to `run_page`: what a run's page shows."""
    data = _object(value)
    run = _object(data.get("run"))
    place = run.get("place")
    return RunPage(
        run=RunSummary(
            id=_text(run, "id"),
            state=_text(run, "state"),
            reason=_text(run, "reason"),
            mode=_text(run, "mode"),
            app_name=_text(run, "app_name"),
            repository=_text(run, "repository"),
            ref=_text(run, "ref"),
            commit=_text(run, "commit"),
            started_by_login=_text(run, "started_by_login"),
            created_at=_text(run, "created_at"),
            started_at=_optional_text(run, "started_at"),
            finished_at=_optional_text(run, "finished_at"),
            place=None if place is None else _whole(run, "place"),
            cost_usd=_number(run, "cost_usd"),
            merge_status=_text(run, "merge_status"),
            may_stop=_bool(run, "may_stop"),
            stopping=_bool(run, "stopping"),
            max_actions=_whole(run, "max_actions"),
            token_name=_text(run, "token_name"),
            client_name=_optional_text(run, "client_name") or "",
            awaiting=_awaiting(run.get("awaiting")),
            may_approve=bool(_optional_bool(run, "may_approve")),
            spent_today_usd=_optional_text(run, "spent_today_usd"),
        ),
        testers=[_persona_line(one) for one in _list(data.get("testers"))],
        done=_whole(data, "done"),
        groups=[_group_view(one) for one in _list(data.get("groups"))],
        ungrouped=[_finding_view(one) for one in _list(data.get("ungrouped"))],
        note=_text(data, "note"),
        hosts=_hosts_view(data.get("hosts")),
    )


def parse_settings(value: object) -> SettingsView:
    """A reply to `settings`: what Settings shows an admin."""
    data = _object(value)
    return SettingsView(
        values={name: _setting(one) for name, one in _object(data.get("values")).items()},
        key=_key(data.get("key")),
        people=[_person_spend(one) for one in _list(data.get("people"))],
        personas=_texts(data.get("personas")),
        organisation=_bool(data, "organisation"),
    )


def parse_audit_page(value: object) -> AuditPage:
    """A reply to `audit_log`: up to 50 entries and whether older ones remain."""
    data = _object(value)
    return AuditPage(
        entries=[_audit_entry(one) for one in _list(data.get("entries"))],
        more=_bool(data, "more"),
    )


def _token_row(value: object) -> TokenRow:
    data = _object(value)
    return TokenRow(
        id=_whole(data, "id"),
        name=_text(data, "name"),
        scope=_text(data, "scope"),
        repositories=tuple(_texts(data.get("repositories"))),
        allowance_usd=_optional_text(data, "allowance_usd"),
        expires_at=_optional_text(data, "expires_at"),
        last_used_at=_optional_text(data, "last_used_at"),
    )


def _awaiting(value: object) -> Awaiting | None:
    if value is None:
        return None
    data = _object(value)
    return Awaiting(
        _text(data, "estimate_usd"), _text(data, "allowance_usd"), _text(data, "lapses_at")
    )


def parse_started(value: object) -> Started:
    """A reply to a start. A run that waits for approval has no place, and says what it waits
    on. An older reply with no state is a queued run."""
    data = _object(value)
    state = _optional_text(data, "state") or "queued"
    awaiting = None
    if state == "awaiting_approval":
        awaiting = Awaiting(
            _text(data, "estimate_usd"), _text(data, "allowance_usd"), _text(data, "lapses_at")
        )
    return Started(
        _text(data, "run_id"),
        _whole(data, "place"),
        state,
        awaiting,
        _optional_text(data, "reason") or "",
    )


def parse_tokens(value: object) -> TokensView:
    """A reply to `tokens`: a person's agent tokens and the bounds of a new one's allowance."""
    data = _object(value)
    return TokensView(
        tokens=tuple(_token_row(one) for one in _list(data.get("tokens"))),
        allowance_most=_text(data, "allowance_most"),
        allowance_default=_text(data, "allowance_default"),
    )


def parse_person_access(value: object) -> PersonAccess:
    """A reply to `person` or `oauth_person`: what the last check found for a person."""
    data = _object(value)
    names = _list(data.get("repositories"))
    if not all(isinstance(name, str) for name in names):
        raise OrchestratorError(_GARBLED)
    return PersonAccess(
        id=_whole(data, "id"),
        login=_text(data, "login"),
        allowed=_bool(data, "allowed"),
        admin=_bool(data, "admin"),
        checked_at=_text(data, "checked_at"),
        repositories=names,
        void_before=_optional_text(data, "void_before"),
    )


def parse_oauth_person(value: object) -> PersonAccess:
    """A reply to `oauth_person`: as `person`'s, and the hosts Settings lists as allowed
    clients, which it must carry, so that a fault never reads as an open list."""
    data = _object(value)
    hosts = data.get("allowed_clients")
    if not isinstance(hosts, list) or not all(isinstance(host, str) for host in hosts):
        raise OrchestratorError(_GARBLED)
    return replace(parse_person_access(data), allowed_clients=tuple(hosts))


def parse_client_document(value: object) -> ClientDocument:
    """A reply to `client_document`. The name and addresses must meet the rules for a client's
    metadata again, and the lifetime must be one the orchestrator gives."""
    data = _object(value)
    name = _text(data, "name")
    uris = _texts(data.get("redirect_uris"))
    max_age = _whole(data, "max_age")
    if (
        len(name) > NAME_MOST
        or not 1 <= len(uris) <= REDIRECTS_MOST
        or not all(redirect_fit(uri) for uri in uris)
        or not 300 <= max_age <= 86400
    ):
        raise OrchestratorError(_GARBLED)
    return ClientDocument(name, tuple(uris), max_age)


def parse_client_approved(value: object) -> ClientApproved:
    """A reply to `approve_client`: what the orchestrator accepted."""
    data = _object(value)
    return ClientApproved(
        scope=_text(data, "scope"),
        repositories=tuple(_texts(data.get("repositories"))),
        allowance_usd=_optional_text(data, "allowance"),
    )


def parse_token_holder(value: object) -> TokenHolder:
    """A reply to `agent_token`: whom the token speaks for, and what it reaches."""
    data = _object(value)
    return TokenHolder(
        person=_whole(data, "person"),
        login=_text(data, "login"),
        scope=_text(data, "scope"),
        limited=_bool(data, "limited"),
        repositories=tuple(_texts(data.get("repositories"))),
        allowance_usd=_optional_text(data, "allowance_usd"),
        name=_text(data, "name"),
    )


class OrchestratorClient:
    """Asks the orchestrator, over its Unix socket, to start, report on and cancel runs."""

    def __init__(self, socket_path: Path) -> None:
        self.socket_path = socket_path

    async def _call(self, op: str, **fields: Any) -> object:
        path = self.socket_path
        try:
            reader, writer = await asyncio.open_unix_connection(str(path), limit=_REPLY_LIMIT)
        except (FileNotFoundError, ConnectionRefusedError) as error:
            raise OrchestratorUnreachable(
                f"the orchestrator is not running: nothing answers at {path}"
            ) from error
        except OSError as error:
            why = error.strerror or type(error).__name__
            raise OrchestratorUnreachable(
                f"cannot reach the orchestrator at {path} ({why})"
            ) from error
        try:
            writer.write(json.dumps({"op": op, **fields}).encode() + b"\n")
            await writer.drain()
            line = await reader.readuntil(b"\n")
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as error:
            raise OrchestratorError(
                "the orchestrator closed the connection without a reply"
            ) from error
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
        return _decode(line)

    async def start(
        self,
        *,
        run_id: str,
        source: str,
        mode: str,
        personas: Sequence[str],
        brief: str,
        focus: str | None,
        model: str | None,
        cost_ceiling_usd: float | None,
    ) -> Started:
        """Ask for the run whose folder is already in its workspace, and return its place. A
        model and a cost ceiling of None, and no personas, are left to the instance."""
        result = _object(
            await self._call(
                "start",
                run_id=run_id,
                source=source,
                mode=mode,
                personas=list(personas),
                brief=brief,
                focus=focus,
                model=model,
                cost_ceiling_usd=cost_ceiling_usd,
            )
        )
        return parse_started(result)

    async def start_from_github(
        self,
        *,
        by: int,
        repository: str,
        ref: str,
        mode: str,
        brief: str,
        focus: str | None,
        personas: Sequence[str] = (),
        model: str | None = None,
        request_key: str | None = None,
        token: str | None = None,
        client: str | None = None,
        allowance: str | None = None,
        within: Sequence[str] | None = None,
    ) -> Started:
        """Ask for a run of `repository` at `ref` (empty for its default branch), started by
        the person whose GitHub id is `by`, and return its place, or what it waits on when its
        estimate is above `allowance`, the dollars the token that asks may spend without
        approval. A token's start with no allowance is judged against nothing. The orchestrator
        checks that they may read it, and downloads the files when the run leaves the queue.
        No personas are the manifest's, and no model is the instance's. A second request with
        the same `request_key` from the same person gives the first run. `token` is the name
        of the agent token that asks, `client` the name of the OAuth client that asks (never
        both), and `within` is the repositories it may reach, or None for all of the
        person's."""
        result = _object(
            await self._call(
                "start_from_github",
                by=by,
                repository=repository,
                ref=ref,
                mode=mode,
                brief=brief,
                focus=focus,
                personas=list(personas),
                model=model,
                request_key=request_key,
                token=token,
                client=client,
                allowance=allowance,
                within=_listed(within),
            )
        )
        return parse_started(result)

    async def status(self, run_id: str) -> RunStatus:
        result = _object(await self._call("status", run_id=run_id))
        place = result.get("place")
        return RunStatus(
            run_id=_text(result, "run_id"),
            state=_text(result, "state"),
            reason=_text(result, "reason"),
            mode=_text(result, "mode"),
            place=None if place is None else _whole(result, "place"),
            merge_status=_text(result, "merge_status"),
            cost_usd=_number(result, "cost_usd"),
            personas=[
                PersonaStatus(_text(p, "persona"), _text(p, "status"), _text(p, "reason"))
                for p in map(_object, _list(result.get("personas")))
            ],
        )

    async def results(self, run_id: str) -> dict[str, Any]:
        """The run's results, as `footfall.orchestrator.records.results_of` gives them."""
        return _object(await self._call("results", run_id=run_id))

    async def cancel(self, run_id: str) -> str:
        """Cancel the run, and return its state as it stands."""
        return _text(_object(await self._call("cancel", run_id=run_id)), "state")

    async def runs(self) -> list[RunLine]:
        """The newest runs, newest first."""
        return [
            RunLine(
                run_id=_text(line, "id"),
                state=_text(line, "state"),
                mode=_text(line, "mode"),
                app_name=_text(line, "app_name"),
                created_at=_text(line, "created_at"),
                finished_at=_optional_text(line, "finished_at"),
            )
            for line in map(_object, _list(await self._call("runs")))
        ]

    async def kept_days(self, by: int) -> int:
        """The days Footfall keeps a run, for the person `by`'s Runs page."""
        return _whole(_object(await self._call("kept_days", by=by)), "days")

    async def runs_for(self, by: int) -> list[RunListing]:
        """The newest runs the person `by` may see, newest first."""
        return parse_runs(await self._call("runs_for", by=by))

    async def run_page(self, by: int, run_id: str, *, within: Sequence[str] | None) -> RunPage:
        """What the run's page shows the person `by`. `within` is the repositories an agent
        token reaches, or None for every one the person can see. A run outside it is refused
        as one that is not there."""
        return parse_run_page(
            await self._call("run_page", by=by, run_id=run_id, within=_listed(within))
        )

    async def stop(self, by: int, run_id: str, *, within: Sequence[str] | None) -> str:
        """Stop the run for the person `by`, and return its state as it stands."""
        reply = await self._call("stop", by=by, run_id=run_id, within=_listed(within))
        return _text(_object(reply), "state")

    async def approve(
        self, by: int, run_id: str, *, within: Sequence[str] | None, through: str | None = None
    ) -> str:
        """Approve the run awaiting approval for the person `by`, who started it, and return
        its state: queued, or failed when a daily ceiling has been reached since. `through` is
        the name of the client that answered, or None for the run's page."""
        reply = await self._call(
            "approve", by=by, run_id=run_id, within=_listed(within), through=through
        )
        return _text(_object(reply), "state")

    async def drop(
        self, by: int, run_id: str, *, within: Sequence[str] | None, through: str | None = None
    ) -> str:
        """Decline the run awaiting approval for the person `by`, who started it, and return
        its state, which is cancelled."""
        reply = await self._call(
            "drop", by=by, run_id=run_id, within=_listed(within), through=through
        )
        return _text(_object(reply), "state")

    async def screenshot(
        self, by: int, run_id: str, path: str, *, within: Sequence[str] | None
    ) -> bytes:
        """The JPEG at `path` in the run's folder, one of its findings' screenshots, for the
        person `by`."""
        data = _object(
            await self._call("screenshot", by=by, run_id=run_id, path=path, within=_listed(within))
        )
        try:
            return base64.b64decode(_text(data, "jpeg"), validate=True)
        except ValueError as error:  # binascii.Error is one
            raise OrchestratorError(_GARBLED) from error

    async def apps(self, by: int, within: Sequence[str] | None) -> AppsView:
        """The repositories the person `by` can read, within the token's, each with whether
        it has a manifest."""
        data = _object(await self._call("apps", by=by, within=_listed(within)))
        return AppsView(
            apps=[
                AppLine(_text(line, "repository"), _optional_bool(line, "manifest"))
                for line in map(_object, _list(data.get("apps")))
            ],
            more=_whole(data, "more"),
        )

    async def personas(self, by: int) -> PersonasView:
        """The shipped personas, for the person `by`."""
        data = _object(await self._call("personas", by=by))
        return PersonasView(
            personas=[
                PersonaChoice(_text(line, "id"), _text(line, "goal"), _text(line, "device"))
                for line in map(_object, _list(data.get("personas")))
            ],
            most=_whole(data, "most"),
            default=_texts(data.get("default")),
        )

    async def run_results(
        self, by: int, run_id: str, within: Sequence[str] | None
    ) -> dict[str, Any]:
        """The run's results as `results_of` gives them, for the person `by`."""
        return _object(
            await self._call("run_results", by=by, run_id=run_id, within=_listed(within))
        )

    async def github(self) -> App:
        """Where the GitHub App stands."""
        return _app(await self._call("github"))

    async def create_app(self, code: str) -> App:
        """Turn the code GitHub gave the manifest into the App."""
        return _app(await self._call("create_app", code=code))

    async def install(self, installation_id: int) -> App:
        """Record the App's installation."""
        return _app(await self._call("install", installation_id=installation_id))

    async def sign_in(self, code: str, verifier: str, redirect_uri: str) -> SignIn:
        """Sign in the person GitHub gave `code` to, and say whether they may use this
        instance."""
        data = _object(
            await self._call("sign_in", code=code, verifier=verifier, redirect_uri=redirect_uri)
        )
        return SignIn(
            id=_whole(data, "id"),
            login=_text(data, "login"),
            allowed=_bool(data, "allowed"),
            admin=_bool(data, "admin"),
            reason=_text(data, "reason"),
        )

    async def person(self, person_id: int) -> PersonAccess:
        """What the last check found for a person."""
        return parse_person_access(await self._call("person", id=person_id))

    async def oauth_person(self, person_id: int) -> PersonAccess:
        """What `person` finds, with when the person was last refused. It records that an OAuth
        client used the person's access."""
        return parse_oauth_person(await self._call("oauth_person", id=person_id))

    async def allowed_clients(self) -> tuple[str, ...]:
        """The hosts Settings lists as allowed clients, or none, which allows any."""
        data = _object(await self._call("allowed_clients"))
        hosts = data.get("hosts")
        if not isinstance(hosts, list) or not all(isinstance(host, str) for host in hosts):
            raise OrchestratorError(_GARBLED)
        return tuple(hosts)

    async def client_document(self, url: str) -> ClientDocument:
        """The metadata document at `url`, which the orchestrator fetches. It refuses with one
        message whatever the reason."""
        return parse_client_document(await self._call("client_document", url=url))

    async def approve_client(
        self,
        by: int,
        *,
        client: str,
        returns_to: str,
        scope: str,
        repositories: Sequence[str],
        allowance: str,
    ) -> ClientApproved:
        """Check and record what the person `by` approved for an OAuth client, which returns to
        `returns_to`. Raises OrchestratorRefused with the reason for a value it cannot take."""
        return parse_client_approved(
            await self._call(
                "approve_client",
                by=by,
                client=client,
                returns_to=returns_to,
                scope=scope,
                repositories=list(repositories),
                allowance=allowance,
            )
        )

    async def revoke_client(self, by: int, *, client: str, returns_to: str) -> None:
        """Record that the person `by` revoked an OAuth client, which returned to `returns_to`."""
        await self._call("revoke_client", by=by, client=client, returns_to=returns_to)

    async def audit(self, action: str) -> None:
        """Add an event of the web process's own to the audit log. It carries no detail."""
        await self._call("audit", action=action)

    async def deliver(self, event: str, delivery: str, signature: str, body: bytes) -> bool:
        """Pass on a GitHub webhook delivery. True when the orchestrator took it, false when
        it refused the signature or has no secret to check it against."""
        data = _object(
            await self._call(
                "deliver",
                event=event,
                delivery=delivery,
                signature=signature,
                body=base64.b64encode(body).decode("ascii"),
            )
        )
        return _bool(data, "taken")

    async def settings(self, by: int) -> SettingsView:
        """What Settings shows an admin, `by` their id: each value and where it comes from, the
        key's last four characters, each person's spend, and the personas there are."""
        return parse_settings(await self._call("settings", by=by))

    async def change_settings(self, by: int, values: Mapping[str, str]) -> list[str]:
        """Set each named value from its text, blank to clear it. Returns the names changed."""
        data = _object(await self._call("change_settings", by=by, values=dict(values)))
        return _texts(data.get("changed"))

    async def set_key(self, by: int, key: str) -> str:
        """Keep the Anthropic key. Returns its last four characters."""
        return _text(_object(await self._call("set_key", by=by, key=key)), "last4")

    async def set_person_ceiling(self, by: int, person: int, usd: str) -> None:
        """Set a person's ceiling for a day in dollars, or clear it with blank text."""
        await self._call("set_person_ceiling", by=by, person=person, usd=usd)

    async def audit_log(self, by: int, before: int | None = None) -> AuditPage:
        """A page of the audit log: the 50 newest entries, or the 50 before the entry `before`."""
        return parse_audit_page(await self._call("audit_log", by=by, before=before))

    async def tokens(self, by: int) -> TokensView:
        """The agent tokens of the person `by`, and the bounds of a new one's allowance."""
        return parse_tokens(await self._call("tokens", by=by))

    async def make_token(
        self,
        by: int,
        *,
        name: str,
        scope: str,
        repositories: list[str],
        expires: str,
        allowance: str,
        digest: str,
    ) -> int:
        """Make an agent token for the person `by` from the form's values and the digest of its
        value, which never crosses the socket. Returns the token's id."""
        data = _object(
            await self._call(
                "make_token",
                by=by,
                name=name,
                scope=scope,
                repositories=list(repositories),
                expires=expires,
                allowance=allowance,
                digest=digest,
            )
        )
        return _whole(data, "id")

    async def revoke_token(self, by: int, token: int) -> None:
        """Revoke one of the person `by`'s own agent tokens."""
        await self._call("revoke_token", by=by, token=token)

    async def agent_token(self, digest: str) -> TokenHolder:
        """Whom the agent token with this digest speaks for, or OrchestratorRefused."""
        return parse_token_holder(await self._call("agent_token", digest=digest))

    async def doctor(self) -> list[Check]:
        """Run the sandbox's checks, which take up to a minute or two, and return them."""
        return [
            Check(_text(line, "name"), _bool(line, "passed"), _text(line, "detail"))
            for line in map(_object, _list(await self._call("doctor")))
        ]


# ---------------------------------------------------------------- around a request


@dataclass(frozen=True)
class _Prepared:
    """A folder checked for a run: its personas, its brief's name, and the files git lists
    to copy, or None to copy every file."""

    folder: Path
    personas: list[Persona]
    brief: str
    model: str | None
    listing: Listing | None


async def _prepare(
    folder: Path,
    *,
    persona_ids: Sequence[str],
    brief_name: str,
    model_spec: str | None,
    all_files: bool,
    untracked: bool,
) -> _Prepared:
    """Check the folder as phase 1 did, before anything is copied: no link into a checkout on
    the way there, the manifest and the brief, the personas, `--personas` or else the
    manifest's, the model, and, unless every file is copied, what git lists."""
    refuse_a_link_into(folder)
    manifest = load_manifest(folder)
    brief = load_brief(folder, manifest, brief_name)
    # Personas named by the command or the manifest are checked here; none named is left to
    # the instance's default personas, which the orchestrator chooses.
    named = list(persona_ids) or list(manifest.test.personas)
    personas = select(load_personas(load_devices()), named) if named else []
    # A fake script's path is made absolute here, once, so that the orchestrator, which runs
    # in another folder, opens the file this command checked. No model is the instance's.
    if model_spec is not None:
        if model_spec.startswith("fake:") and model_spec != "fake:":
            model_spec = "fake:" + str(Path(model_spec.removeprefix("fake:")).absolute())
        model_from_spec(model_spec)  # a spec that names nothing runnable stops the run here
    listing = None
    if not all_files:
        listing = await asyncio.to_thread(
            functools.partial(list_files, folder, untracked=untracked)
        )
        # Both were read from the folder, never through a link; neither is used unless the
        # run would copy it too.
        require_listed(manifest, brief, listing.names)
        name_untracked(listing.untracked)
    return _Prepared(folder, personas, brief.name, model_spec, listing)


async def _remove(workspace: Path) -> None:
    await asyncio.to_thread(shutil.rmtree, workspace, ignore_errors=True)


async def _to_the_end(work: asyncio.Future[Any]) -> None:
    """Wait until `work` is done, however often this task is interrupted meanwhile: what it
    does cannot be stopped, so a second interrupt must not leave it running unwatched."""
    while not work.done():
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait({work})


async def _copy(prepared: _Prepared, workspace: Path, out: Path | None) -> None:
    """Copy the folder into the workspace. Interrupted, the copy is let finish, since its
    thread cannot be stopped and would go on writing after the workspace was deleted, and then
    the workspace is deleted, even if the copy failed or the interrupt came again."""
    copying = asyncio.ensure_future(
        copy_folder(prepared.folder, workspace, prepared.listing, out=out)
    )
    try:
        await asyncio.shield(copying)
    except asyncio.CancelledError:
        await _to_the_end(copying)
        if not copying.cancelled() and (failure := copying.exception()) is not None:
            # Retrieved, so that it is not logged later; its message can quote a path.
            LOG.warning("the copy failed as it was interrupted (%s)", type(failure).__name__)
        await _to_the_end(asyncio.ensure_future(_remove(workspace)))
        raise


async def _withdraw(client: OrchestratorClient, run_id: str, workspace: Path) -> None:
    """After an interruption once `start` has been sent: cancel the run if the orchestrator
    has it, whose end or cancel deletes its workspace.

    The orchestrator may still be handling the `start` that was sent, so a first answer that
    there is no such run proves nothing. It is asked again after `RETRY_SECONDS`, and the
    workspace is deleted only when it says so a second time, or cannot be reached.
    """
    for attempt in (1, 2):
        try:
            async with asyncio.timeout(CANCEL_TIMEOUT):
                await client.cancel(run_id)
            return
        except OrchestratorUnreachable:
            break  # the orchestrator never took the run
        except OrchestratorRefused:
            if attempt == 1:
                await asyncio.sleep(RETRY_SECONDS)
        except (OrchestratorError, TimeoutError):
            return  # it may have the run; if so, the run's end deletes the workspace
    await _remove(workspace)


async def _start(
    client: OrchestratorClient,
    prepared: _Prepared,
    *,
    mode: str,
    focus: str | None,
    cost_ceiling_usd: float | None,
    workspaces: Path,
    out: Path | None,
) -> Started:
    """Copy the folder into a new run's workspace and ask the orchestrator to start the run.
    A copy that fails, or a run the orchestrator refuses, leaves no workspace behind. When
    the reply is lost, the orchestrator may have the run, so its workspace stays."""
    run_id = new_run_id()
    workspace = workspaces / run_id
    held: int | None = None
    sent = False
    try:
        # As it starts, the orchestrator deletes the workspace of every run it does not have,
        # but not a held one. Holding is quick. It is done here, not in a thread that an
        # interrupt could not stop.
        held = hold_workspace(workspace)
        await _copy(prepared, workspace, out)
        sent = True
        return await client.start(
            run_id=run_id,
            # Absolute, as phase 1 walks the tested folder's path, so that it names the same
            # folder whatever the working folder of a later command.
            source=str(prepared.folder.absolute()),
            mode=mode,
            personas=[persona.id for persona in prepared.personas],
            brief=prepared.brief,
            focus=focus,
            model=prepared.model,
            cost_ceiling_usd=cost_ceiling_usd,
        )
    except (OrchestratorRefused, OrchestratorUnreachable):
        await _remove(workspace)
        raise
    except OrchestratorError:
        raise
    except asyncio.CancelledError:
        if sent:  # until then the orchestrator knows nothing of the run, and `_copy` cleaned up
            await _withdraw(client, run_id, workspace)
        raise
    except BaseException:
        await _remove(workspace)
        raise
    finally:
        if held is not None:
            os.close(held)


async def wait_for(
    client: OrchestratorClient,
    run_id: str,
    *,
    said: Callable[[RunStatus], None] | None = None,
) -> RunStatus:
    """Look at the run every `POLL_SECONDS` until it is over, and return how it ended. `said`
    hears each state the run is seen in. Interrupted, it asks the orchestrator to cancel the
    run first."""
    seen = None
    try:
        while True:
            status = await client.status(run_id)
            if said is not None and status.state != seen:
                said(status)
            seen = status.state
            if status.state in OVER:
                return status
            await asyncio.sleep(POLL_SECONDS)
    except asyncio.CancelledError:
        with contextlib.suppress(OrchestratorError, TimeoutError):
            async with asyncio.timeout(CANCEL_TIMEOUT):
                await client.cancel(run_id)
        raise


def failure_of(reason: str) -> LocalRunError:
    """The error that tells the operator why a run failed, with the app's last output apart
    from the message, as the command line prints it."""
    message, _, tail = reason.partition(f"\n\n{APP_OUTPUT}\n")
    return LocalRunError(message, tail)


def table_of(
    results: Mapping[str, Any], checks: str | None = None
) -> tuple[str, list[PersonaReport]]:
    """Phase 1's table of a run's results, with the merge's cost and the line `checks` when
    there is one, and the reports it was made from. Raises OrchestratorError when the results
    are not shaped as `results_of` makes them."""
    try:
        reports = reports_from(results)
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise OrchestratorError(_GARBLED) from error
    merge_usd = _number(_run_of(results), "merge_cost_usd")
    if not math.isfinite(merge_usd) or merge_usd < 0:
        raise OrchestratorError(_GARBLED)
    return format_table(reports, merge_usd, checks), reports


def checks_line(results: Mapping[str, Any], run_id: str) -> str:
    """How many findings the scripted checks made in the run `run_id`, whose `results` these
    are, and the command that lists them."""
    findings = [_object(finding) for finding in _list(results.get("findings"))]
    count = sum(1 for finding in findings if finding.get("source") == "scripted")
    if not count:
        return "The scripted checks found no problems."
    problems, them = ("problem", "it") if count == 1 else ("problems", "them")
    return (
        f"The scripted checks found {count} {problems}. footfall results {run_id} --json lists "
        f"{them}."
    )


def results_table(results: Mapping[str, Any], run_id: str) -> tuple[str, list[PersonaReport]]:
    """What `footfall run --wait` and `footfall results` print of the finished run `run_id`:
    the table with the line on the scripted checks before its note, or that line alone for a
    quick run, which has no personas. Returns it with the reports the table was made from.

    Raises LocalRunError for a run that has not finished, which says how the run stands in
    place of a line that would say the checks found no problems."""
    unfinished = _unfinished(results, run_id)
    if unfinished is not None:
        raise unfinished
    line = checks_line(results, run_id)
    if _run_of(results).get("mode") == Run.Mode.QUICK:
        return line, []
    return table_of(results, line)


def _unfinished(results: Mapping[str, Any], run_id: str) -> LocalRunError | None:
    """Why the run `run_id` has no results to show yet, or for good, or None once it has
    finished. A failed run's reason keeps the app's last output apart, as `failure_of` does."""
    run = _run_of(results)
    state = _text(run, "state")
    if state == Run.State.FINISHED:
        return None
    if state not in OVER:
        return LocalRunError(
            f"run {run_id} is still {state}; its results are ready once it has finished"
        )
    count = len(_list(results.get("findings")))
    findings = "finding" if count == 1 else "findings"
    listed = f"; footfall results {run_id} --json lists its {count} {findings}" if count else ""
    if state == Run.State.CANCELLED:
        return LocalRunError(f"run {run_id} was cancelled{listed}")
    failure = failure_of(_text(run, "reason"))
    return LocalRunError(f"run {run_id} failed: {failure}{listed}", failure.log_tail)


def _run_of(results: Mapping[str, Any]) -> dict[str, Any]:
    return _object(results.get("run"))


async def submit_folder(
    client: OrchestratorClient,
    folder: Path,
    *,
    persona_ids: Sequence[str],
    brief_name: str,
    focus: str | None,
    model_spec: str | None,
    cost_ceiling_usd: float | None,
    workspaces: Path,
    results: Path,
    quick: bool = False,
    all_files: bool = False,
    untracked: bool = False,
    wait: bool = True,
    out: Path | None = None,
    stdout: TextIO | None = None,
    queued: Callable[[str], None] | None = None,
    said: Callable[[RunStatus], None] | None = None,
    checks: Callable[[str], None] | None = None,
) -> list[PersonaReport] | None:
    """Start a run of a local folder and print its id and its place in the queue.

    With `wait`, wait until the run is over, then write its results into `out`, when there is
    one, in phase 1's layout, from the run's own folder, `results / run_id`, and print phase
    1's table, then a line on the scripted checks' findings. A quick run prints that line in
    place of the table. Returns each persona's report, or None without `wait`. The line about
    the run's place is printed, unless `queued` is given, which is handed it instead. The
    line on the checks is handed to `checks` in the same way.

    Only the files git tracks are copied, unless `untracked` adds the untracked files git
    does not ignore or `all_files` copies every file; the two cannot be asked for together,
    and ValueError says so. Raises ManifestError, PersonaError, ModelSpecError or OutputError
    when the run cannot go ahead, OrchestratorError when the orchestrator refuses it or
    cannot be reached, and LocalRunError, with the app's last output when there is some,
    when the folder cannot be copied or the run does not finish.
    """
    if all_files and untracked:
        raise ValueError("untracked and all_files cannot both be asked for")
    if cost_ceiling_usd is not None and not is_amount(cost_ceiling_usd):
        raise ValueError("a run's cost ceiling must be a finite, positive number of dollars")
    if out is not None and not wait:
        raise ValueError("results can be written to a folder only once the run is waited for")
    printed = stdout or sys.stdout
    prepared = await _prepare(
        folder,
        persona_ids=persona_ids,
        brief_name=brief_name,
        model_spec=model_spec,
        all_files=all_files,
        untracked=untracked,
    )
    exported = None
    if out is not None:
        # The branch decides its whole checkout, not only the folder tested in it.
        checkout = await asyncio.to_thread(worktree_top, folder)
        exported = prepare_results(out, [p.id for p in prepared.personas], checkout)
    try:
        started = await _start(
            client,
            prepared,
            mode="quick" if quick else "full",
            focus=focus,
            cost_ceiling_usd=cost_ceiling_usd,
            workspaces=workspaces,
            out=out,
        )
        place = f"Run {started.run_id} is queued at place {started.place}."
        if queued is None:
            print(place, file=printed)
        else:
            queued(place)
        if not wait:
            return None
        await wait_for(client, started.run_id, said=said)
        found = await client.results(started.run_id)
        if exported is not None:
            if not prepared.personas:
                # The instance chose the personas, so their folders are made only now, once the
                # run says which ran. The results folder itself, and the summary and checks
                # names in it, were checked before the run.
                names = [_text(p, "persona") for p in map(_object, _list(found.get("personas")))]
                exported.add_personas(names)
            export_run(results / started.run_id, exported)
        run = _run_of(found)
        if run.get("state") != "finished":
            raise failure_of(_text(run, "reason"))
        if checks is None:
            shown, reports = results_table(found, started.run_id)
            print(shown, file=printed)
        else:
            table, reports = table_of(found)
            print(table, file=printed)
            checks(checks_line(found, started.run_id))
    except BaseException:
        if exported is not None:
            exported.tidy()
        raise
    finally:
        if exported is not None:
            exported.close()
    return reports


async def export_results(found: Mapping[str, Any], out: Path, results: Path) -> None:
    """Write a run's results into `out`, in phase 1's layout, from its own folder in
    `results`, following no link inside the tested folder's checkout on the way, as
    `footfall test` does.

    Raises LocalRunError for a run that is not over yet, which has not written all its
    results, and for one whose tested folder is not an absolute path or is no longer there,
    since then Footfall cannot tell which links are the tested branch's."""
    run = _run_of(found)
    run_id = _text(run, "id")
    state = _text(run, "state")
    if state not in OVER:
        raise LocalRunError(
            f"run {run_id} is still {state}; its results can be written once it is over"
        )
    personas = [_text(p, "persona") for p in map(_object, _list(found.get("personas")))]
    source = Path(_text(run, "source"))
    if not source.is_absolute():
        raise LocalRunError(
            f"run {run_id} names its tested folder as {shown(source)}, not an absolute "
            "path, so Footfall cannot tell which links on the way to the results are the "
            "tested branch's; it writes no results for this run"
        )
    if not await asyncio.to_thread(source.is_dir):
        raise LocalRunError(
            f"the folder run {run_id} tested, {shown(source)}, is no longer there, so "
            "Footfall cannot tell which links on the way to the results are the tested "
            "branch's; put the checkout back there to write them"
        )
    tested = await asyncio.to_thread(worktree_top, source)
    exported = prepare_results(out, personas, tested)
    try:
        export_run(results / run_id, exported)
    except BaseException:
        exported.tidy()
        raise
    finally:
        exported.close()


def results_text(found: Mapping[str, Any]) -> str:
    """The results as JSON, as they came. Every `##[` is written with its bracket escaped,
    which JSON reads the same, so that no tester's text can be read as a command by a GitHub
    Actions job."""
    text = json.dumps(found, indent=2)
    return text.replace("##[", "##\\u005b")
