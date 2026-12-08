"""A stand-in for the orchestrator, for the web process's tests: it answers the seven calls the
web process makes from state a test sets, and records each call."""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from footfall.orchestrator.client import (
    App,
    OrchestratorError,
    OrchestratorRefused,
    OrchestratorUnreachable,
    PersonAccess,
    SignIn,
)

NO_APP = App(
    created=False,
    installed=False,
    slug=None,
    client_id=None,
    owner=None,
    organisation=False,
    settings_url=None,
)


@dataclass
class FakeOrchestrator:
    """`down` makes every call raise `OrchestratorUnreachable`, and `dropped` makes it raise
    the error of an orchestrator that closes the connection mid-request; `refusals[operation]`
    makes that operation raise `OrchestratorRefused` with the message."""

    app: App = NO_APP
    creates: App | None = None  # what `create_app` returns, and then what `github` reports
    people: dict[int, PersonAccess] = field(default_factory=dict)
    sign_ins: dict[str, SignIn] = field(default_factory=dict)
    refusals: dict[str, str] = field(default_factory=dict)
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

    async def audit(self, action: str) -> None:
        self._call("audit", action=action)

    async def deliver(self, event: str, delivery: str, signature: str, body: bytes) -> bool:
        self._call("deliver", event=event, delivery=delivery, signature=signature, body=body)
        if self.stalls:
            await asyncio.Event().wait()
        return self.taken
