"""A stand-in for the orchestrator, for the web process's tests: it answers the calls
the web process makes from state a test sets, and records each call."""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from footfall.orchestrator.client import (
    App,
    AppsView,
    AuditPage,
    ClientApproved,
    ClientDocument,
    OrchestratorError,
    OrchestratorRefused,
    OrchestratorUnreachable,
    PersonAccess,
    PersonasView,
    RunListing,
    RunPage,
    SettingsView,
    SignIn,
    Started,
    TokenHolder,
    TokenRow,
    TokensView,
)
from footfall.orchestrator.run_page import NO_SUCH_SCREENSHOT
from footfall.orchestrator.server import _CLIENT as SERVER_CLIENT
from footfall.orchestrator.server import _RETURNS_TO as SERVER_RETURNS_TO
from footfall.orchestrator.server import UNUSABLE_DOCUMENT
from footfall.orchestrator.visible import NO_SUCH_RUN

NO_APP = App(
    created=False,
    installed=False,
    slug=None,
    client_id=None,
    owner=None,
    organisation=False,
    settings_url=None,
)
FIRST_IN_QUEUE = Started("r_" + "a" * 26, 1)


def _listed(within: Sequence[str] | None) -> list[str] | None:
    return None if within is None else list(within)


@dataclass
class FakeOrchestrator:
    """`down` makes every call raise `OrchestratorUnreachable`, and `dropped` makes it raise
    the error of an orchestrator that closes the connection mid-request; `refusals[operation]`
    makes that operation raise `OrchestratorRefused` with the message. A run or a screenshot
    it does not hold is refused as the orchestrator refuses one that is not there."""

    app: App = NO_APP
    creates: App | None = None  # what `create_app` returns, and then what `github` reports
    people: dict[int, PersonAccess] = field(default_factory=dict)
    allowed: tuple[str, ...] = ()  # what `allowed_clients` gives
    documents: dict[str, ClientDocument] = field(default_factory=dict)  # by address
    sign_ins: dict[str, SignIn] = field(default_factory=dict)
    refusals: dict[str, str] = field(default_factory=dict)
    settings_view: SettingsView | None = None  # what `settings` gives
    changes: list[str] = field(default_factory=list)  # what `change_settings` says it changed
    last4: str = "wxyz"  # what `set_key` gives
    audit_pages: dict[int | None, AuditPage] = field(default_factory=dict)  # by `before`
    started: Started = FIRST_IN_QUEUE  # what `start_from_github` gives
    runs: list[RunListing] = field(default_factory=list)  # what `runs_for` gives
    kept: int = 14  # what `kept_days` gives
    pages: dict[str, RunPage] = field(default_factory=dict)  # what `run_page` gives, by run id
    screenshots: dict[tuple[str, str], bytes] = field(default_factory=dict)  # by run id and path
    tokens_made: dict[int, TokenRow] = field(default_factory=dict)  # what `tokens` lists, by id
    allowance_most: str = "12.00"  # what `tokens` gives as the most a new allowance may be
    allowance_default: str = "5.00"  # what `tokens` gives as a new allowance's default
    apps_view: AppsView = field(default_factory=lambda: AppsView([], 0))  # what `apps` gives
    personas_view: PersonasView = field(  # what `personas` gives
        default_factory=lambda: PersonasView([], 12, [])
    )
    results: dict[str, dict[str, Any]] = field(default_factory=dict)  # what `run_results` gives
    holders: dict[str, TokenHolder] = field(default_factory=dict)  # what `agent_token` gives
    approved: ClientApproved | None = (
        None  # what `approve_client` gives; None takes what it is told
    )
    taken: bool = True  # what `deliver` gives: whether the orchestrator took the delivery
    stalls: bool = False  # makes `deliver` wait for ever, as an orchestrator that never answers
    down: bool = False
    dropped: bool = False
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def _call(self, operation: str, **fields: Any) -> None:
        self.calls.append((operation, fields))
        if self.down:
            raise OrchestratorUnreachable("the orchestrator is not running: nothing answers")
        if self.dropped:
            raise OrchestratorError("the orchestrator closed the connection without a reply")
        if operation in self.refusals:
            raise OrchestratorRefused(self.refusals[operation])

    async def github(self) -> App:
        self._call("github")
        return self.app

    async def create_app(self, code: str) -> App:
        self._call("create_app", code=code)
        if self.creates is not None:
            self.app = self.creates
        return self.app

    async def install(self, installation_id: int) -> App:
        self._call("install", installation_id=installation_id)
        return self.app

    async def sign_in(self, code: str, verifier: str, redirect_uri: str) -> SignIn:
        self._call("sign_in", code=code, verifier=verifier, redirect_uri=redirect_uri)
        return self.sign_ins[code]

    async def person(self, person_id: int) -> PersonAccess:
        self._call("person", id=person_id)
        return self.people[person_id]

    async def oauth_person(self, person_id: int) -> PersonAccess:
        self._call("oauth_person", id=person_id)
        return replace(self.people[person_id], allowed_clients=self.allowed)

    async def allowed_clients(self) -> tuple[str, ...]:
        self._call("allowed_clients")
        return self.allowed

    async def client_document(self, url: str) -> ClientDocument:
        self._call("client_document", url=url)
        if url not in self.documents:
            raise OrchestratorRefused(UNUSABLE_DOCUMENT)
        return self.documents[url]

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
        self._call(
            "approve_client",
            by=by,
            client=client,
            returns_to=returns_to,
            scope=scope,
            repositories=list(repositories),
            allowance=allowance,
        )
        if self.approved is not None:
            return self.approved
        kept = (allowance or self.allowance_default) if scope == "runs" else None
        return ClientApproved(scope, tuple(name.lower() for name in repositories), kept)

    async def revoke_client(self, by: int, *, client: str, returns_to: str) -> None:
        self._call("revoke_client", by=by, client=client, returns_to=returns_to)
        # What the orchestrator's operation checks of its fields.
        for name, value, (fits, rule) in (
            ("client", client, SERVER_CLIENT),
            ("returns_to", returns_to, SERVER_RETURNS_TO),
        ):
            if not fits(value):
                raise OrchestratorRefused(f"{name} {rule}")

    async def audit(self, action: str) -> None:
        self._call("audit", action=action)

    async def deliver(self, event: str, delivery: str, signature: str, body: bytes) -> bool:
        self._call("deliver", event=event, delivery=delivery, signature=signature, body=body)
        if self.stalls:
            await asyncio.Event().wait()
        return self.taken

    async def settings(self, by: int) -> SettingsView:
        self._call("settings", by=by)
        assert self.settings_view is not None, "a test must set settings_view"
        return self.settings_view

    async def change_settings(self, by: int, values: Mapping[str, str]) -> list[str]:
        self._call("change_settings", by=by, values=dict(values))
        return self.changes

    async def set_key(self, by: int, key: str) -> str:
        self._call("set_key", by=by, key=key)
        return self.last4

    async def set_person_ceiling(self, by: int, person: int, usd: str) -> None:
        self._call("set_person_ceiling", by=by, person=person, usd=usd)

    async def audit_log(self, by: int, before: int | None = None) -> AuditPage:
        self._call("audit_log", by=by, before=before)
        return self.audit_pages.get(before, AuditPage(entries=[], more=False))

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
        self._call(
            "start_from_github",
            by=by,
            repository=repository,
            ref=ref,
            mode=mode,
            brief=brief,
            focus=focus,
        )
        self.calls[-1][1].update(
            personas=list(personas),
            model=model,
            request_key=request_key,
            token=token,
            client=client,
            allowance=allowance,
            within=None if within is None else list(within),
        )
        return self.started

    async def runs_for(self, by: int) -> list[RunListing]:
        self._call("runs_for", by=by)
        return self.runs

    async def kept_days(self, by: int) -> int:
        self._call("kept_days", by=by)
        return self.kept

    async def run_page(self, by: int, run_id: str, *, within: Sequence[str] | None) -> RunPage:
        self._call("run_page", by=by, run_id=run_id, within=_listed(within))
        if run_id not in self.pages:
            raise OrchestratorRefused(NO_SUCH_RUN.format(run_id=run_id))
        return self.pages[run_id]

    async def stop(self, by: int, run_id: str, *, within: Sequence[str] | None) -> str:
        self._call("stop", by=by, run_id=run_id, within=_listed(within))
        return "cancelled"

    async def approve(
        self, by: int, run_id: str, *, within: Sequence[str] | None, through: str | None = None
    ) -> str:
        self._call("approve", by=by, run_id=run_id, within=_listed(within), through=through)
        return "queued"

    async def drop(
        self, by: int, run_id: str, *, within: Sequence[str] | None, through: str | None = None
    ) -> str:
        self._call("drop", by=by, run_id=run_id, within=_listed(within), through=through)
        return "cancelled"

    async def screenshot(
        self, by: int, run_id: str, path: str, *, within: Sequence[str] | None
    ) -> bytes:
        self._call("screenshot", by=by, run_id=run_id, path=path, within=_listed(within))
        if (run_id, path) not in self.screenshots:
            raise OrchestratorRefused(NO_SUCH_SCREENSHOT.format(run_id=run_id))
        return self.screenshots[(run_id, path)]

    async def apps(self, by: int, within: Sequence[str] | None) -> AppsView:
        self._call("apps", by=by, within=_listed(within))
        return self.apps_view

    async def personas(self, by: int) -> PersonasView:
        self._call("personas", by=by)
        return self.personas_view

    async def run_results(
        self, by: int, run_id: str, within: Sequence[str] | None
    ) -> dict[str, Any]:
        self._call("run_results", by=by, run_id=run_id, within=_listed(within))
        if run_id not in self.results:
            raise OrchestratorRefused(NO_SUCH_RUN.format(run_id=run_id))
        return self.results[run_id]

    async def tokens(self, by: int) -> TokensView:
        self._call("tokens", by=by)
        listed = sorted(self.tokens_made.values(), key=lambda row: row.id, reverse=True)
        return TokensView(tuple(listed), self.allowance_most, self.allowance_default)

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
        self._call(
            "make_token",
            by=by,
            name=name,
            scope=scope,
            repositories=list(repositories),
            expires=expires,
            allowance=allowance,
            digest=digest,
        )
        made = max(self.tokens_made, default=0) + 1
        self.tokens_made[made] = TokenRow(
            id=made,
            name=name,
            scope=scope,
            repositories=tuple(sorted(repositories)),
            allowance_usd=None if scope == "read" else (allowance or self.allowance_default),
            expires_at=None,
            last_used_at=None,
        )
        return made

    async def revoke_token(self, by: int, token: int) -> None:
        self._call("revoke_token", by=by, token=token)
        if self.tokens_made.pop(token, None) is None:
            raise OrchestratorRefused("There is no such token.")

    async def agent_token(self, digest: str) -> TokenHolder:
        self._call("agent_token", digest=digest)
        if digest not in self.holders:
            raise OrchestratorRefused("That token is not valid.")
        return self.holders[digest]
