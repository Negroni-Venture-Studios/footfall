"""The GitHub App and who may use this instance, kept by the orchestrator.

The orchestrator makes every call to GitHub and holds the App's private key, client secret and
webhook secret in key files of its own (`footfall.keyfiles`). The database holds the rest: the
App's id, slug, client id and owner, and the installation. Nothing here logs a code, a secret,
a key, a token or a signed token; a log line names an App's slug, an owner's login, an
installation's id, or an error's class.
"""

import asyncio
import contextlib
import functools
import logging
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet

from footfall import audit
from footfall.access import AT_ONCE, InstallationGone, Verdict, check
from footfall.agent_tokens import holds_token, revoke_all
from footfall.github import GitHub, GitHubRefused, GitHubUnavailable, Installation, app_token
from footfall.keyfiles import KeyFileError, KeyFileMissing, read_key, write_key
from footfall.runs.models import AgentToken, AuditEvent, Instance, Person, Readable
from footfall.webhook import Throttle

__all__ = [
    "APP_KEY",
    "CLIENT_SECRET",
    "OAUTH_USE_COUNTS",
    "SIGN_IN_DEADLINE",
    "TOKEN_MARGIN",
    "WEBHOOK_SECRET",
    "Accounts",
    "AccountsError",
]

APP_KEY: Final = "github-app.pem"
CLIENT_SECRET: Final = "github-client-secret"  # noqa: S105  # a file name, not a secret
WEBHOOK_SECRET: Final = "github-webhook-secret"  # noqa: S105  # a file name, not a secret
TOKEN_MARGIN: Final = timedelta(minutes=5)
# How long after an OAuth client last used a person's access the hourly check keeps asking
# GitHub about them. A refresh token lapses after the same time unused.
OAUTH_USE_COUNTS: Final = timedelta(days=30)
_OAUTH_USE_EVERY: Final = timedelta(minutes=1)  # the most often a use is recorded
SIGN_IN_DEADLINE: Final = 60.0  # seconds; read when used
_log = logging.getLogger(__name__)
_UNAVAILABLE: Final = "GitHub did not answer. Try again in a minute."
_GONE: Final = "Footfall's GitHub App is no longer installed."
_SUSPENDED: Final = "Footfall's GitHub App is suspended on GitHub."
_KEYS: Final = "The orchestrator cannot use the GitHub App's key files. See its log."
_REFUSED: Final = "GitHub refused the App's token. Check the App on GitHub."


class AccountsError(Exception):
    """A request about the App or a person that the orchestrator will not carry out. Its
    message is for the person on the page."""


_NONE_THERE: Final = (
    "there is none, so Footfall refuses GitHub's deliveries and sees a change on GitHub only at "
    "the hourly check. An App made before Footfall had a webhook has none. Delete that App on "
    "GitHub and set Footfall up again from empty volumes"
)


def _read_webhook_secret(keys: Path) -> str:
    """The webhook secret's file as it is, unchanged. Raises KeyFileMissing for a missing
    file, the KeyFileError that `read_key` raises for one it cannot use, and a KeyFileError
    for one that is empty or holds white space alone."""
    text = read_key(keys, WEBHOOK_SECRET)
    if not text.strip():
        raise KeyFileError(f"the key file {keys / WEBHOOK_SECRET} is empty")
    return text


def _now() -> datetime:
    return datetime.now(UTC)


def _settings_url(owner: str, slug: str, *, organisation: bool) -> str:
    """Where the App's owner changes or deletes it on GitHub."""
    if organisation:
        return f"https://github.com/organizations/{owner}/settings/apps/{slug}"
    return f"https://github.com/settings/apps/{slug}"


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
    return {
        "created": True,
        "installed": instance.installation_id is not None,
        "slug": instance.slug,
        "client_id": instance.client_id,
        "owner": instance.owner_login,
        "organisation": instance.organisation,
        "settings_url": _settings_url(
            instance.owner_login, instance.slug, organisation=instance.organisation
        ),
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
        self._throttle = Throttle()
        # The access check's permission calls run here, so that they number `AT_ONCE` at most
        # on any machine, whatever else the default threads are doing.
        self._pool = ThreadPoolExecutor(max_workers=AT_ONCE, thread_name_prefix="access")

    def close(self) -> None:
        """Stop the access check's threads, as the orchestrator stops. Calls still queued are
        dropped."""
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def state(self) -> dict[str, Any]:
        """Whether the App exists and is installed, and what the page needs to show of it."""
        return _state(await sync_to_async(_instance)())

    async def create_app(self, code: str) -> dict[str, Any]:
        """Turn the manifest's one-use `code` into the App. The key, the client secret and the
        webhook secret, when GitHub gave one, go to their files before the row that says the App
        exists is made, so that a failed write leaves no row. A row that fails after the files are
        written leaves them, for the next attempt to overwrite."""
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
                if app.webhook_secret is not None:
                    await asyncio.to_thread(
                        write_key, self._keys, WEBHOOK_SECRET, app.webhook_secret
                    )
            except KeyFileError as error:
                _log.error("the App's key files could not be written (%s)", error)
                # GitHub has made the App, and Footfall cannot use it: the deployer deletes it
                # before starting again, or the account keeps an App that nothing uses.
                address = _settings_url(app.owner_login, app.slug, organisation=app.organisation)
                raise AccountsError(
                    "GitHub created the App, but the orchestrator could not save its keys. "
                    "The orchestrator's log says why. "
                    f"Delete the App at {address} before you start again."
                ) from None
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
                raise AccountsError("That installation belongs to another GitHub App.")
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
        token, _ = await self._installation_token()
        return token

    async def _installation_token(self) -> tuple[str, bool]:
        """The installation's token, and whether it is new rather than kept from before.
        Raises `InstallationGone` when the installation is gone or suspended, and
        `AccountsError` for any other refusal."""
        async with self._token_lock:
            now = self._clock()
            if self._token is not None and self._token[1] - TOKEN_MARGIN > now:
                return self._token[0], False
            self._token = None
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
                status = refused.status
            else:
                return self._token[0], True
            if status == 404:
                raise InstallationGone(_GONE, deleted=True)
            if status == 403:
                # A 403 does not say why. The installation's own record says whether GitHub
                # has suspended it; when it does not say so, or cannot be read, the refusal
                # stands like any other.
                with contextlib.suppress(GitHubUnavailable, GitHubRefused):
                    await self._installation(instance.installation_id, jwt)
            raise AccountsError(_REFUSED)

    async def _drop_token(self, token: str | None = None) -> None:
        """Forget the kept installation token: only `token`, when given, so that a newer one
        fetched meanwhile is kept."""
        async with self._token_lock:
            if self._token is not None and token in (None, self._token[0]):
                self._token = None

    async def _installation(self, installation_id: int, jwt: str) -> Installation:
        """The installation as GitHub has it now. Raises `InstallationGone` when GitHub no
        longer has it, or has suspended it."""
        try:
            found = await asyncio.to_thread(self._github.installation, jwt, installation_id)
        except GitHubRefused as refused:
            if refused.status == 404:
                raise InstallationGone(_GONE, deleted=True) from None
            raise
        if found.suspended:
            raise InstallationGone(_SUSPENDED, deleted=False)
        return found

    async def _asked[T](self, ask: Callable[[str], Awaitable[T]], token: str) -> T:
        """`ask(token)`, forgetting the token if GitHub refuses it as unknown (401)."""
        try:
            return await ask(token)
        except GitHubRefused as refused:
            if refused.status == 401:
                await self._drop_token(token)
            raise

    @property
    def github(self) -> GitHub:
        """The client that this instance's calls to GitHub go through."""
        return self._github

    async def with_installation_token[T](self, ask: Callable[[str], Awaitable[T]]) -> T:
        """`ask` with the installation's token, renewed once when GitHub refuses it as
        unknown. Raises `InstallationGone` when the App is gone or suspended, and
        `AccountsError` when no token can be had."""
        return await self._with_token(ask)

    async def _with_token[T](self, ask: Callable[[str], Awaitable[T]]) -> T:
        """`ask` with the installation's token. A kept token that GitHub refuses as unknown
        (401) may be from before the App was uninstalled: `ask` runs once more with a new
        token, whose fetch raises `InstallationGone` if the App is gone. Any other refusal
        may be a suspension, which GitHub answers with a 403 that does not say so: the
        installation's own record decides whether `InstallationGone` is raised in its place."""
        token, new = await self._installation_token()
        try:
            return await self._asked(ask, token)
        except GitHubRefused as refused:
            if new or refused.status != 401:
                await self._raise_if_gone()
                raise
        token, _ = await self._installation_token()
        return await self._asked(ask, token)

    async def _raise_if_gone(self) -> None:
        """Raise `InstallationGone` when GitHub no longer has the installation or has
        suspended it. When the record cannot be read, the caller's own error stands."""
        instance = await sync_to_async(_instance)()
        if instance is None or instance.installation_id is None:
            return
        with contextlib.suppress(GitHubUnavailable, GitHubRefused):
            await self._installation(instance.installation_id, await self._app_jwt(instance))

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
                    verdict = await self._with_token(
                        lambda token: check(
                            self._github, token, instance, person_id, login, pool=self._pool
                        )
                    )
                except GitHubRefused as refused:
                    _log.warning(
                        "GitHub refused the access check at sign-in (status %s)", refused.status
                    )
                    raise AccountsError(
                        "GitHub refused the App's access check. "
                        "Ask an admin to look at the App's permissions on GitHub."
                    ) from None
        except InstallationGone as gone:
            await self._drop_token()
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

    async def revoke(self, person_id: int) -> bool:
        """End the access of the person with GitHub id `person_id`, who revoked the App's
        authorisation. True when it ended an allowed person's access; false for someone
        Footfall has not seen or has already refused. It makes no call to GitHub."""
        login = await sync_to_async(_revoke)(person_id, self._clock())
        if login is None:
            return False
        _log.info("%s revoked the GitHub App's authorisation; their access ended", login)
        return True

    async def check_open_sessions(self, *, fresh: bool = False) -> bool:
        """Ask GitHub about the installation, then again about each person with an open session
        or an unexpired agent token, one at a time, under their login now, and save what it
        says. A refusal revokes the person's agent tokens at once. With `fresh` the
        kept installation token is dropped first, so no token minted before a change on GitHub
        answers. When GitHub does not answer, or refuses the App for a reason that is not about
        the person, the rows stay as they were and the next check tries again; people already
        checked keep their new verdicts. When the installation is gone or suspended, everyone's
        access ends. True when it ran to the end, including when there is no App or installation
        to check and when the installation turned out to be gone; False when it stopped on one of
        the errors above, so that a caller can try again."""
        instance = await sync_to_async(_instance)()
        if instance is None or instance.installation_id is None:
            return True
        if fresh:
            await self._drop_token()
        now = self._clock()
        try:
            instance = await self._refresh(instance, instance.installation_id)
            people = await sync_to_async(_to_check)(now)
            for person_id, login in people:
                started = self._clock()
                current, verdict = await self._with_token(
                    functools.partial(self._ask_again, instance, person_id, login)
                )
                await sync_to_async(_save_check)(
                    person_id, current, verdict, started, self._clock()
                )
        except InstallationGone as gone:
            await self._drop_token()
            ended = await sync_to_async(_end_access)(gone, now, instance.installation_id)
            _log.warning("the GitHub App is gone (%s); %d people lost access", gone.reason, ended)
            return True
        except (GitHubUnavailable, GitHubRefused, AccountsError) as error:
            status = getattr(error, "status", None)
            _log.warning(
                "the access check stopped (%s%s); the rows are as they were",
                type(error).__name__,
                "" if status is None else f", status {status}",
            )
            return False
        return True

    async def _refresh(self, instance: Instance, installation_id: int) -> Instance:
        """Read the installation from GitHub with the App's own token. Raises
        `InstallationGone` when it is gone or suspended. An owner renamed on GitHub is saved
        under the new login, which the check of each person then uses."""
        found = await self._installation(installation_id, await self._app_jwt(instance))
        if found.account_login != instance.owner_login:
            old = instance.owner_login
            await sync_to_async(_rename_owner)(instance.pk, found.account_login)
            instance.owner_login = found.account_login
            _log.info(
                "the GitHub App's owner %s is called %s on GitHub now", old, found.account_login
            )
        return instance

    async def _ask_again(
        self, instance: Instance, person_id: int, login: str, token: str
    ) -> tuple[str, Verdict]:
        """The person's login now, which GitHub gives by their id, and the verdict under it.
        A login is only a label, and another account may have taken the old one. An account
        that GitHub no longer has is refused under the login last seen."""
        try:
            current = await asyncio.to_thread(self._github.user_by_id, token, person_id)
        except GitHubRefused as refused:
            if refused.status != 404:
                raise
            return login, Verdict(False, False, f"GitHub has no account for {login}.", ())
        verdict = await check(self._github, token, instance, person_id, current, pool=self._pool)
        return current, verdict

    async def webhook_secret(self) -> str | None:
        """The secret that signs GitHub's deliveries, or `None` when there is none to check
        against. A missing file is no secret and no log line. A file that cannot be used is no
        secret too, with an ERROR line that names the file and why, never what it holds. An
        empty file, or one of white space alone, is one that cannot be used: a signature keyed
        with nothing can be forged."""
        try:
            return await asyncio.to_thread(_read_webhook_secret, self._keys)
        except KeyFileMissing:
            return None
        except KeyFileError as error:
            held = self._throttle.let_through("secret unusable")
            if held is not None:
                more = f"; {held} more like it since the last line" if held else ""
                _log.error("the App's webhook secret could not be used (%s)%s", error, more)
            return None

    async def webhook_state(self) -> tuple[bool, str] | None:
        """Whether the orchestrator has the webhook secret, and what to tell the operator of
        it, for the doctor. `None` before the App exists. It agrees with `webhook_secret`: the
        two read the file the same way, so the doctor never calls a secret fine that refuses
        every delivery. Nothing it returns holds the secret."""
        if await sync_to_async(_instance)() is None:
            return None
        try:
            await asyncio.to_thread(_read_webhook_secret, self._keys)
        except KeyFileMissing:
            return False, _NONE_THERE
        except KeyFileError as error:
            return False, str(error)
        return True, "GitHub's deliveries are checked against it"

    async def _client_secret(self) -> str:
        try:
            return await asyncio.to_thread(read_key, self._keys, CLIENT_SECRET)
        except KeyFileError as error:
            _log.error("the App's client secret could not be read (%s)", type(error).__name__)
            raise AccountsError(_KEYS) from None

    async def audit(self, action: str) -> None:
        """Record an event of the web process's, which has no person and no detail: the
        server has checked that `action` is one it may add."""
        at = self._clock()

        def write() -> None:
            with transaction.atomic():
                audit.record(AuditEvent.Action(action), at=at)

        await sync_to_async(write)()

    async def person(self, person_id: int) -> dict[str, Any]:
        """What the last check found for `person_id`. Reads the database alone."""
        return await sync_to_async(_read_person)(person_id)

    async def oauth_person(self, person_id: int) -> dict[str, Any]:
        """What `person` answers, and `void_before`: when the person was last refused, as ISO
        8601, or None. An OAuth token or refresh token made before it is refused. It records
        that an OAuth client used an allowed person's access, at most once a minute, and
        asks GitHub nothing."""
        now = self._clock()

        def read() -> dict[str, Any]:
            answer = _read_person(person_id)
            found = Person.objects.get(github_id=person_id)
            if found.allowed and (
                found.oauth_used_at is None or now - found.oauth_used_at >= _OAUTH_USE_EVERY
            ):
                Person.objects.filter(github_id=person_id).update(oauth_used_at=now)
            answer["void_before"] = (
                None if found.oauth_void_before is None else found.oauth_void_before.isoformat()
            )
            return answer

        return await sync_to_async(read)()


def _read_person(person_id: int) -> dict[str, Any]:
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


def _void_oauth(person: Person, at: datetime) -> None:
    """Void every OAuth token the person holds that was made before `at`, which a refusal
    does, and take the person out of the hourly check's OAuth users. The caller saves."""
    person.oauth_void_before = at
    person.oauth_used_at = None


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
        _void_oauth(person, now)
        person.save(update_fields=["oauth_void_before", "oauth_used_at"])
        audit.record(
            AuditEvent.Action.SIGN_IN_REFUSED,
            at=now,
            person_id=person_id,
            login=login,
            detail=verdict.reason,
        )
        revoke_all(person_id, login, now)
    if earlier is not None and earlier != verdict.admin:
        audit.record(
            AuditEvent.Action.ROLE_CHANGED,
            at=now,
            person_id=person_id,
            login=login,
            detail=_role_change(verdict.admin),
        )


def _role_change(admin: bool) -> str:
    """The detail of a role change, at a sign-in or a check alike."""
    return "now an admin" if admin else "no longer an admin"


def _holders(now: datetime) -> QuerySet[Person]:
    """Everyone with an open session, an unexpired agent token, or a use of OAuth in the last
    30 days. The tokens are found with `Exists` and never a join, so that a person with no
    token cannot match."""
    unexpired = AgentToken.objects.filter(person=OuterRef("pk")).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=now)
    )
    return Person.objects.filter(
        Q(session_until__gt=now) | Exists(unexpired) | Q(oauth_used_at__gt=now - OAUTH_USE_COUNTS)
    )


def _to_check(now: datetime) -> list[tuple[int, str]]:
    """The ids and logins of the people the access check asks GitHub about, least recently
    checked first."""
    return list(_holders(now).order_by("checked_at", "github_id").values_list("github_id", "login"))


def _rename_owner(pk: int, login: str) -> None:
    Instance.objects.filter(pk=pk).update(owner_login=login)


@transaction.atomic
def _save_check(
    person_id: int,
    login: str,
    verdict: Verdict,
    started: datetime,
    saved: datetime | None = None,
) -> None:
    """Keep one person's login now, their new verdict, their readable repositories, and what
    it changed. A refusal revokes their agent tokens and voids their OAuth tokens. It writes
    nothing for someone who signed in again after the check began, since that sign-in is
    newer, nor for someone with no open session, no unexpired agent token, and no use of OAuth
    in the 30 days before the check began, since a revocation or another check ended their
    access after the check read its list."""
    person = Person.objects.filter(github_id=person_id).first()
    if person is None or person.checked_at > started:
        return
    used = person.oauth_used_at is not None and person.oauth_used_at > started - OAUTH_USE_COUNTS
    if person.session_until is None and not used and not holds_token(person_id, started):
        return
    lost = person.allowed and not verdict.allowed
    changed = person.admin != verdict.admin and verdict.allowed
    person.login = login
    person.allowed, person.admin = verdict.allowed, verdict.admin
    person.reason, person.checked_at = verdict.reason, started
    if not verdict.allowed:
        person.session_until = None
        # From the save, not the start: a token made while the check ran is void too.
        _void_oauth(person, saved or started)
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
    if not verdict.allowed:
        revoke_all(person_id, login, started)
    if changed:
        audit.record(
            AuditEvent.Action.ROLE_CHANGED,
            at=started,
            person_id=person_id,
            login=login,
            detail=_role_change(verdict.admin),
        )


@transaction.atomic
def _revoke(person_id: int, now: datetime) -> str | None:
    """End one allowed person's access, revoke their agent tokens, and give their login, or
    give `None` when there is no such person or they were refused already. `checked_at` is
    now, so a check that began earlier does not undo it."""
    person = Person.objects.filter(github_id=person_id).first()
    if person is None or not person.allowed:
        return None
    reason = f"{person.login} revoked the GitHub App's authorisation."
    person.allowed, person.session_until = False, None
    person.reason, person.checked_at = reason, now
    _void_oauth(person, now)
    person.save()
    Readable.objects.filter(person=person).delete()
    audit.record(
        AuditEvent.Action.ACCESS_LOST,
        at=now,
        person_id=person_id,
        login=person.login,
        detail=reason,
    )
    revoke_all(person_id, person.login, now)
    return person.login


@transaction.atomic
def _end_access(gone: InstallationGone, now: datetime, installation_id: int | None) -> int:
    """End the access of everyone with an open session, an unexpired agent token, or a use of
    OAuth in the last 30 days, revoke their tokens, void their OAuth tokens, and forget
    installation `installation_id` when it is deleted, unless it was forgotten or replaced
    already. Returns how many people lost access."""
    count = 0
    for person in _holders(now):
        person.allowed, person.session_until = False, None
        person.reason, person.checked_at = gone.reason, now
        _void_oauth(person, now)
        person.save()
        Readable.objects.filter(person=person).delete()
        audit.record(
            AuditEvent.Action.ACCESS_LOST,
            at=now,
            person_id=person.github_id,
            login=person.login,
            detail=gone.reason,
        )
        revoke_all(person.github_id, person.login, now)
        count += 1
    if gone.deleted and installation_id is not None:
        forgotten = Instance.objects.filter(installation_id=installation_id).update(
            installation_id=None, installed_at=None
        )
        if forgotten:
            audit.record(AuditEvent.Action.APP_UNINSTALLED, at=now, detail=gone.reason)
    return count
