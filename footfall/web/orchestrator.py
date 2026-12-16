"""How the web process reaches the orchestrator: over its Unix socket, through the client the
command line uses. Views are synchronous, so they call these through `async_to_sync`."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from django.conf import settings

from footfall.orchestrator.client import (
    App,
    AppsView,
    AuditPage,
    ClientApproved,
    ClientDocument,
    OrchestratorClient,
    PersonAccess,
    PersonasView,
    RunListing,
    RunPage,
    SettingsView,
    SignIn,
    Started,
    TokenHolder,
    TokensView,
)


class Orchestrator(Protocol):
    async def github(self) -> App: ...
    async def create_app(self, code: str) -> App: ...
    async def install(self, installation_id: int) -> App: ...
    async def sign_in(self, code: str, verifier: str, redirect_uri: str) -> SignIn: ...
    async def person(self, person_id: int) -> PersonAccess: ...
    async def oauth_person(self, person_id: int) -> PersonAccess: ...
    async def allowed_clients(self) -> tuple[str, ...]: ...
    async def client_document(self, url: str) -> ClientDocument: ...
    async def revoke_client(self, by: int, *, client: str, returns_to: str) -> None: ...
    async def approve_client(
        self,
        by: int,
        *,
        client: str,
        returns_to: str,
        scope: str,
        repositories: Sequence[str],
        allowance: str,
    ) -> ClientApproved: ...
    async def audit(self, action: str) -> None: ...
    async def deliver(self, event: str, delivery: str, signature: str, body: bytes) -> bool: ...
    async def settings(self, by: int) -> SettingsView: ...
    async def change_settings(self, by: int, values: Mapping[str, str]) -> list[str]: ...
    async def set_key(self, by: int, key: str) -> str: ...
    async def set_person_ceiling(self, by: int, person: int, usd: str) -> None: ...
    async def audit_log(self, by: int, before: int | None = None) -> AuditPage: ...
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
    ) -> Started: ...
    async def runs_for(self, by: int) -> list[RunListing]: ...
    async def kept_days(self, by: int) -> int: ...
    async def run_page(self, by: int, run_id: str, *, within: Sequence[str] | None) -> RunPage: ...
    async def stop(self, by: int, run_id: str, *, within: Sequence[str] | None) -> str: ...
    async def approve(
        self, by: int, run_id: str, *, within: Sequence[str] | None, through: str | None = None
    ) -> str: ...
    async def drop(
        self, by: int, run_id: str, *, within: Sequence[str] | None, through: str | None = None
    ) -> str: ...
    async def screenshot(
        self, by: int, run_id: str, path: str, *, within: Sequence[str] | None
    ) -> bytes: ...
    async def apps(self, by: int, within: Sequence[str] | None) -> AppsView: ...
    async def personas(self, by: int) -> PersonasView: ...
    async def run_results(
        self, by: int, run_id: str, within: Sequence[str] | None
    ) -> dict[str, Any]: ...
    async def tokens(self, by: int) -> TokensView: ...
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
    ) -> int: ...
    async def revoke_token(self, by: int, token: int) -> None: ...
    async def agent_token(self, digest: str) -> TokenHolder: ...


def connect() -> Orchestrator:
    return OrchestratorClient(Path(settings.ORCHESTRATOR_SOCKET))
