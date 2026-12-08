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
from django.conf import settings
from django.db import transaction

from footfall import audit
from footfall.access import InstallationGone, Verdict, check
from footfall.github import GitHub, GitHubRefused, GitHubUnavailable, app_token
from footfall.keyfiles import KeyFileError, read_key, write_key
from footfall.runs.models import AuditEvent, Instance, Person, Readable

__all__ = [
    "APP_KEY",
    "CLIENT_SECRET",
    "SIGN_IN_DEADLINE",
    "TOKEN_MARGIN",
    "Accounts",
    "AccountsError",
]

APP_KEY: Final = "github-app.pem"
CLIENT_SECRET: Final = "github-client-secret"  # noqa: S105  # a file name, not a secret
TOKEN_MARGIN: Final = timedelta(minutes=5)
SIGN_IN_DEADLINE: Final = 60.0  # seconds; read when used
_log = logging.getLogger(__name__)
_UNAVAILABLE: Final = "GitHub did not answer. Try again in a minute."
_GONE: Final = "Footfall's GitHub App is no longer installed."
_SUSPENDED: Final = "Footfall's GitHub App is suspended on GitHub."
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
    """Creating and installing the App, the installation's token, and who signs in."""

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
            except GitHubRefused as refused:
                if refused.status in (403, 404):
                    self._token = None
                    gone = refused.status == 404
                    raise InstallationGone(_GONE if gone else _SUSPENDED, deleted=gone) from None
                raise AccountsError("GitHub refused the App's token. Check the App.") from None
            return self._token[0]

    async def sign_in(self, code: str, verifier: str, redirect_uri: str) -> dict[str, Any]:
        """Sign in the person GitHub gave `code` to: who they are, whether this instance lets
        them in, and which repositories they can read. The user token lives in this call's
        variables only and is dropped when it ends. A person who is refused is recorded and
        answered, not raised."""
        instance = await sync_to_async(_instance)()
        if instance is None or instance.installation_id is None:
            raise AccountsError("Footfall's GitHub App is not installed yet.")
        try:
            async with asyncio.timeout(SIGN_IN_DEADLINE):
                try:
                    secret = await self._client_secret()
                    token = await asyncio.to_thread(
                        self._github.user_token,
                        instance.client_id,
                        secret,
                        code,
                        verifier,
                        redirect_uri,
                    )
                    person_id, login = await asyncio.to_thread(self._github.user, token)
                except GitHubRefused:
                    raise AccountsError("GitHub did not accept the sign-in. Try again.") from None
                try:
                    verdict = await check(
                        self._github,
                        await self.installation_token(),
                        instance,
                        person_id,
                        login,
                    )
                except GitHubRefused:
                    raise AccountsError(
                        "GitHub refused the App's access check. "
                        "Ask an admin to look at the App's permissions on GitHub."
                    ) from None
        except InstallationGone as gone:
            await sync_to_async(_end_access)(gone, self._clock(), instance.installation_id)
            raise AccountsError(gone.reason) from None
        except GitHubUnavailable:
            raise AccountsError(_UNAVAILABLE) from None
        except TimeoutError:
            raise AccountsError("GitHub took too long to answer. Try again in a minute.") from None
        now = self._clock()
        await sync_to_async(_save_sign_in)(person_id, login, verdict, now)
        _log.info("%s signed in: %s", login, "allowed" if verdict.allowed else "refused")
        return {
            "id": person_id,
            "login": login,
            "allowed": verdict.allowed,
            "admin": verdict.admin,
            "reason": verdict.reason,
        }

    async def check_open_sessions(self) -> None:
        """Ask GitHub again about each person whose session is open, one at a time, and save
        what it says. When GitHub does not answer, or refuses the App for a reason that is not
        about the person, the rows stay as they were and the next hour tries again; people
        already checked keep their new verdicts. When the installation is gone, everyone's
        access ends."""
        instance = await sync_to_async(_instance)()
        if instance is None or instance.installation_id is None:
            return
        now = self._clock()
        try:
            token = await self.installation_token()
            people = await sync_to_async(_open_sessions)(now)
            for person_id, login in people:
                started = self._clock()
                verdict = await check(self._github, token, instance, person_id, login)
                await sync_to_async(_save_check)(person_id, login, verdict, started)
        except InstallationGone as gone:
            ended = await sync_to_async(_end_access)(gone, now, instance.installation_id)
            _log.warning("the GitHub App is gone (%s); %d people lost access", gone.reason, ended)
        except (GitHubUnavailable, GitHubRefused, AccountsError) as error:
            status = getattr(error, "status", None)
            if status == 401:
                self._token = None  # perhaps the App is gone; the next hour asks for a new one
            _log.warning(
                "the hourly access check stopped (%s%s); the rows are as they were",
                type(error).__name__,
                "" if status is None else f", status {status}",
            )

    async def _client_secret(self) -> str:
        try:
            return await asyncio.to_thread(read_key, self._keys, CLIENT_SECRET)
        except KeyFileError as error:
            _log.error("the App's client secret could not be read (%s)", type(error).__name__)
            raise AccountsError(_KEYS) from None

    async def audit(self, action: str, detail: str) -> None:
        """Record an event of the web process's, which has no person: the server has checked
        that `action` is one it may add."""
        at = self._clock()

        def write() -> None:
            with transaction.atomic():
                audit.record(AuditEvent.Action(action), at=at, detail=detail)

        await sync_to_async(write)()

    async def person(self, person_id: int) -> dict[str, Any]:
        """What the last check found for `person_id`. Reads the database alone."""

        def read() -> dict[str, Any]:
            try:
                found = Person.objects.get(github_id=person_id)
            except Person.DoesNotExist:
                raise AccountsError(f"There is no person {person_id}.") from None
            return {
                "id": found.github_id,
                "login": found.login,
                "allowed": found.allowed,
                "admin": found.admin,
                "checked_at": found.checked_at.isoformat(),
                "repositories": sorted(found.readable.values_list("repository", flat=True)),
            }

        return await sync_to_async(read)()


@transaction.atomic
def _save_sign_in(person_id: int, login: str, verdict: Verdict, now: datetime) -> None:
    """Keep the person, the repositories they can read, and the audit entries, together."""
    earlier = Person.objects.filter(github_id=person_id).values_list("admin", flat=True).first()
    session = now + timedelta(seconds=settings.SESSION_COOKIE_AGE) if verdict.allowed else None
    person, _ = Person.objects.update_or_create(
        github_id=person_id,
        defaults={
            "login": login,
            "allowed": verdict.allowed,
            "admin": verdict.admin,
            "reason": verdict.reason,
            "checked_at": now,
            "session_until": session,
        },
    )
    Readable.objects.filter(person=person).delete()
    Readable.objects.bulk_create(
        Readable(person=person, repository=name) for name in verdict.repositories
    )
    if verdict.allowed:
        audit.record(AuditEvent.Action.SIGNED_IN, at=now, person_id=person_id, login=login)
    else:
        audit.record(
            AuditEvent.Action.SIGN_IN_REFUSED,
            at=now,
            person_id=person_id,
            login=login,
            detail=verdict.reason,
        )
    if earlier is not None and earlier != verdict.admin:
        now_admin = "an admin" if verdict.admin else "not an admin"
        audit.record(
            AuditEvent.Action.ROLE_CHANGED,
            at=now,
            person_id=person_id,
            login=login,
            detail=f"{login} is {now_admin}",
        )


def _open_sessions(now: datetime) -> list[tuple[int, str]]:
    return list(
        Person.objects.filter(session_until__gt=now)
        .order_by("checked_at", "github_id")
        .values_list("github_id", "login")
    )


@transaction.atomic
def _save_check(person_id: int, login: str, verdict: Verdict, started: datetime) -> None:
    """Keep one person's new verdict, their readable repositories, and what it changed, unless
    they signed in again after the check began: that sign-in is newer."""
    person = Person.objects.filter(github_id=person_id).first()
    if person is None or person.checked_at > started:
        return
    lost = person.allowed and not verdict.allowed
    changed = person.admin != verdict.admin and verdict.allowed
    person.allowed, person.admin = verdict.allowed, verdict.admin
    person.reason, person.checked_at = verdict.reason, started
    if not verdict.allowed:
        person.session_until = None
    person.save()
    Readable.objects.filter(person=person).delete()
    Readable.objects.bulk_create(
        Readable(person=person, repository=name) for name in verdict.repositories
    )
    if lost:
        audit.record(
            AuditEvent.Action.ACCESS_LOST,
            at=started,
            person_id=person_id,
            login=login,
            detail=verdict.reason,
        )
    if changed:
        audit.record(
            AuditEvent.Action.ROLE_CHANGED,
            at=started,
            person_id=person_id,
            login=login,
            detail="now an admin" if verdict.admin else "no longer an admin",
        )


@transaction.atomic
def _end_access(gone: InstallationGone, now: datetime, installation_id: int | None) -> int:
    """End the access of everyone with an open session, and forget installation
    `installation_id` when it is deleted, unless it was forgotten or replaced already. Returns
    how many people lost access."""
    count = 0
    for person in Person.objects.filter(session_until__gt=now):
        person.allowed, person.session_until = False, None
        person.reason, person.checked_at = gone.reason, now
        person.save()
        Readable.objects.filter(person=person).delete()
        audit.record(
            AuditEvent.Action.ACCESS_LOST,
            at=now,
            person_id=person.github_id,
            login=person.login,
            detail=gone.reason,
        )
        count += 1
    if gone.deleted and installation_id is not None:
        forgotten = Instance.objects.filter(installation_id=installation_id).update(
            installation_id=None, installed_at=None
        )
        if forgotten:
            audit.record(AuditEvent.Action.APP_UNINSTALLED, at=now, detail=gone.reason)
    return count
