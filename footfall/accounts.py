"""The GitHub App and who may use this instance, kept by the orchestrator.

The orchestrator makes every call to GitHub and holds the App's private key and client secret
in key files of its own (`footfall.keyfiles`). The database holds the rest: the App's id, slug,
client id and owner, and the installation. Nothing here logs a code, a secret, a key, a token
or a signed token; a log line names an App's slug, an owner's login, an installation's id, or
an error's class.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from asgiref.sync import sync_to_async
from django.db import transaction

from footfall import audit
from footfall.github import GitHub, GitHubRefused, GitHubUnavailable, app_token
from footfall.keyfiles import KeyFileError, read_key, write_key
from footfall.runs.models import AuditEvent, Instance

__all__ = ["APP_KEY", "CLIENT_SECRET", "TOKEN_MARGIN", "Accounts", "AccountsError"]

APP_KEY: Final = "github-app.pem"
CLIENT_SECRET: Final = "github-client-secret"  # noqa: S105  # a file name, not a secret
TOKEN_MARGIN: Final = timedelta(minutes=5)
_log = logging.getLogger(__name__)
_UNAVAILABLE: Final = "GitHub did not answer. Try again in a minute."
_KEYS: Final = "The orchestrator cannot use the GitHub App's key files. See its log."


class AccountsError(Exception):
    """A request about the App or a person that the orchestrator will not carry out. Its
    message is for the person on the page."""


def _now() -> datetime:
    return datetime.now(UTC)


def _state(instance: Instance | None) -> dict[str, Any]:
    if instance is None:
        return {
            "created": False,
            "installed": False,
            "slug": None,
            "client_id": None,
            "owner": None,
            "organisation": False,
            "settings_url": None,
        }
    owner, slug = instance.owner_login, instance.slug
    if instance.organisation:
        settings_url = f"https://github.com/organizations/{owner}/settings/apps/{slug}"
    else:
        settings_url = f"https://github.com/settings/apps/{slug}"
    return {
        "created": True,
        "installed": instance.installation_id is not None,
        "slug": slug,
        "client_id": instance.client_id,
        "owner": owner,
        "organisation": instance.organisation,
        "settings_url": settings_url,
    }


def _instance() -> Instance | None:
    return Instance.objects.first()


class Accounts:
    """Creating and installing the App, and the installation's token."""

    def __init__(self, github: GitHub, keys: Path, *, clock: Callable[[], datetime] = _now) -> None:
        self._github = github
        self._keys = keys
        self._clock = clock
        # One request at a time may create or install, so that two cannot both find the App
        # not yet made, or not yet installed.
        self._setup = asyncio.Lock()
        self._token_lock = asyncio.Lock()
        self._token: tuple[str, datetime] | None = None

    async def state(self) -> dict[str, Any]:
        """Whether the App exists and is installed, and what the page needs to show of it."""
        return _state(await sync_to_async(_instance)())

    async def create_app(self, code: str) -> dict[str, Any]:
        """Turn the manifest's one-use `code` into the App. The key and the client secret go
        to their files before the row that says the App exists is made, so that a failed write
        leaves no row. A row that fails after the files are written leaves them, for the next
        attempt to overwrite."""
        async with self._setup:
            if await sync_to_async(_instance)() is not None:
                raise AccountsError("The GitHub App exists already.")
            try:
                app = await asyncio.to_thread(self._github.convert_manifest, code)
            except GitHubUnavailable:
                raise AccountsError(_UNAVAILABLE) from None
            except GitHubRefused:
                raise AccountsError(
                    "GitHub did not accept the code. Start again from the setup page."
                ) from None
            try:
                await asyncio.to_thread(write_key, self._keys, APP_KEY, app.pem)
                await asyncio.to_thread(write_key, self._keys, CLIENT_SECRET, app.client_secret)
            except KeyFileError as error:
                _log.error("the App's key files could not be written (%s)", error)
                raise AccountsError(_KEYS) from None
            now = self._clock()

            @transaction.atomic
            def make() -> Instance:
                instance = Instance.objects.create(
                    app_id=app.id,
                    slug=app.slug,
                    client_id=app.client_id,
                    owner_id=app.owner_id,
                    owner_login=app.owner_login,
                    organisation=app.organisation,
                    created_at=now,
                )
                audit.record(
                    AuditEvent.Action.APP_CREATED,
                    at=now,
                    detail=f"{app.slug}, owned by {app.owner_login}",
                )
                return instance

            instance = await sync_to_async(make)()
            _log.info("the GitHub App %s was created for %s", app.slug, app.owner_login)
            return _state(instance)

    def _sign(self, client_id: str, now: float) -> str:
        return app_token(client_id, read_key(self._keys, APP_KEY), now)

    async def _app_jwt(self, instance: Instance) -> str:
        """The App's signed token. The key's file is read and the token signed in a thread."""
        try:
            return await asyncio.to_thread(
                self._sign, instance.client_id, self._clock().timestamp()
            )
        except (KeyFileError, ValueError) as error:
            _log.error("the App's key could not be used (%s)", type(error).__name__)
            raise AccountsError(_KEYS) from None

    async def install(self, installation_id: int) -> dict[str, Any]:
        """Record that the App is installed, as installation `installation_id`, on its owner's
        account. Refuses an installation of another App, or on another account."""
        async with self._setup:
            instance = await sync_to_async(_instance)()
            if instance is None:
                raise AccountsError("There is no GitHub App yet.")
            if instance.installation_id is not None:
                raise AccountsError("The GitHub App is installed already.")
            token = await self._app_jwt(instance)
            try:
                found = await asyncio.to_thread(self._github.installation, token, installation_id)
            except GitHubUnavailable:
                raise AccountsError(_UNAVAILABLE) from None
            except GitHubRefused:
                raise AccountsError("GitHub did not find that installation.") from None
            if found.app_id != instance.app_id:
                raise AccountsError("That installation is of another GitHub App.")
            if found.account_id != instance.owner_id:
                raise AccountsError(
                    f"That installation is not on {instance.owner_login}'s account."
                )
            now = self._clock()

            @transaction.atomic
            def record(app: Instance) -> Instance:
                app.installation_id = found.id
                app.installed_at = now
                app.save(update_fields=["installation_id", "installed_at"])
                audit.record(
                    AuditEvent.Action.APP_INSTALLED, at=now, detail=f"on {app.owner_login}"
                )
                return app

            saved = await sync_to_async(record)(instance)
            _log.info("the GitHub App was installed (installation %d)", found.id)
            return _state(saved)

    async def installation_token(self) -> str:
        """A token for the installation, new when the last has under `TOKEN_MARGIN` left. The
        client id comes from the database and the key from its file each time a new one is
        made; only the token and its expiry are kept."""
        async with self._token_lock:
            now = self._clock()
            if self._token is not None and self._token[1] - TOKEN_MARGIN > now:
                return self._token[0]
            instance = await sync_to_async(_instance)()
            if instance is None or instance.installation_id is None:
                raise AccountsError("The GitHub App is not installed yet.")
            jwt = await self._app_jwt(instance)
            try:
                self._token = await asyncio.to_thread(
                    self._github.installation_token, jwt, instance.installation_id
                )
            except GitHubUnavailable:
                raise AccountsError(_UNAVAILABLE) from None
            except GitHubRefused:
                raise AccountsError("GitHub refused the App's token. Check the App.") from None
            return self._token[0]
