"""How the web process reaches the orchestrator: over its Unix socket, through the client the
command line uses. Views are synchronous, so they call these through `async_to_sync`."""

from pathlib import Path
from typing import Protocol

from django.conf import settings

from footfall.orchestrator.client import App, OrchestratorClient, PersonAccess, SignIn


class Orchestrator(Protocol):
    async def github(self) -> App: ...
    async def create_app(self, code: str) -> App: ...
    async def install(self, installation_id: int) -> App: ...
    async def sign_in(self, code: str, verifier: str, redirect_uri: str) -> SignIn: ...
    async def person(self, person_id: int) -> PersonAccess: ...
    async def audit(self, action: str, detail: str = "") -> None: ...


def connect() -> Orchestrator:
    return OrchestratorClient(Path(settings.ORCHESTRATOR_SOCKET))
