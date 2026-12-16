"""Creating and installing the GitHub App in the orchestrator."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from asgiref.sync import sync_to_async

from footfall import accounts as accounts_module
from footfall import audit
from footfall.access import InstallationGone, Verdict
from footfall.access import check as real_check
from footfall.accounts import (
    APP_KEY,
    CLIENT_SECRET,
    WEBHOOK_SECRET,
    Accounts,
    AccountsError,
    _end_access,
)
from footfall.keyfiles import read_key, write_key
from footfall.runs.models import AgentToken, AuditEvent, Instance, Person, Readable
from footfall.webhook import Throttle
from tests.github_fake import FakeGitHub, client_for, github_fake, new_app, test_key

pytestmark = pytest.mark.usefixtures("async_database")

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
OWNER = "Negroni-Venture-Studios"


def accounts(fake: FakeGitHub, tmp_path: Path, now: datetime = NOW) -> Accounts:
    return Accounts(client_for(fake), tmp_path / "keys", clock=lambda: now)


def installation(
    fake: FakeGitHub, number: int = 77, *, app: int = 4242, account: int = 9001
) -> None:
    fake.installations[number] = {
        "id": number,
        "app_id": app,
        "account": {"id": account, "login": OWNER},
    }


async def test_creating_the_app_keeps_its_secrets_in_key_files_and_the_rest_in_the_database(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        state = await accounts(fake, tmp_path).create_app("c0de")
    assert state == {
        "created": True,
        "installed": False,
        "slug": "footfall-test",
        "client_id": "Iv23liClient",
        "owner": OWNER,
        "organisation": True,
        "settings_url": f"https://github.com/organizations/{OWNER}/settings/apps/footfall-test",
    }
    assert read_key(tmp_path / "keys", APP_KEY) == test_key()
    assert read_key(tmp_path / "keys", CLIENT_SECRET) == "s3cret-client"
    assert read_key(tmp_path / "keys", WEBHOOK_SECRET) == "hook-c0de"
    row = await Instance.objects.aget()
    assert (row.app_id, row.owner_id, row.created_at) == (4242, 9001, NOW)
    event = await AuditEvent.objects.aget()
    assert (event.action, event.detail) == ("app_created", f"footfall-test, owned by {OWNER}")


async def test_the_webhook_secret_is_read_from_its_file(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        assert await subject.webhook_secret() == "hook-c0de"


async def test_an_app_without_a_webhook_secret_writes_no_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with github_fake() as fake:
        fake.apps["c0de"] = {**new_app("c0de", organisation=True), "webhook_secret": None}
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        assert await subject.webhook_secret() is None
    assert not (tmp_path / "keys" / WEBHOOK_SECRET).exists()
    assert read_key(tmp_path / "keys", APP_KEY) == test_key()
    assert read_key(tmp_path / "keys", CLIENT_SECRET) == "s3cret-client"
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_an_unusable_webhook_secret_is_no_secret_and_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        (tmp_path / "keys" / WEBHOOK_SECRET).chmod(0o644)
        assert await subject.webhook_secret() is None
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert WEBHOOK_SECRET in errors[0] and "mode 0600" in errors[0]
    assert "hook-c0de" not in caplog.text


async def test_an_empty_webhook_secret_file_is_no_secret_and_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        write_key(tmp_path / "keys", WEBHOOK_SECRET, "")
        assert await subject.webhook_secret() is None
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert WEBHOOK_SECRET in errors[0] and "is empty" in errors[0]


async def test_a_whitespace_only_webhook_secret_file_is_no_secret_and_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        write_key(tmp_path / "keys", WEBHOOK_SECRET, " \n\t ")
        assert await subject.webhook_secret() is None
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert WEBHOOK_SECRET in errors[0] and "is empty" in errors[0]


async def test_an_unusable_webhook_secret_writes_one_line_a_minute_with_a_count(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        subject = accounts(fake, tmp_path)
        now = [0.0]
        subject._throttle = Throttle(60.0, clock=lambda: now[0])
        await subject.create_app("c0de")
        (tmp_path / "keys" / WEBHOOK_SECRET).chmod(0o644)
        assert await subject.webhook_secret() is None
        now[0] = 30.0
        assert await subject.webhook_secret() is None
        assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 1
        now[0] = 60.0
        assert await subject.webhook_secret() is None
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 2
    assert errors[1].endswith("; 1 more like it since the last line")
    assert "mode 0600" in errors[1]


async def test_a_personal_app_links_to_the_personal_settings(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=False)
        state = await accounts(fake, tmp_path).create_app("c0de")
    assert state["organisation"] is False
    assert state["settings_url"] == "https://github.com/settings/apps/footfall-test"


async def test_the_state_before_any_app_says_nothing_is_created(tmp_path: Path) -> None:
    with github_fake() as fake:
        state = await accounts(fake, tmp_path).state()
    assert state == {
        "created": False,
        "installed": False,
        "slug": None,
        "client_id": None,
        "owner": None,
        "organisation": False,
        "settings_url": None,
    }


async def test_a_second_app_is_refused(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        fake.apps["other"] = new_app("other", organisation=True)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        with pytest.raises(AccountsError, match=r"^The GitHub App exists already\.$"):
            await subject.create_app("other")
        assert [r.path for r in fake.requests].count("/app-manifests/other/conversions") == 0


async def test_two_requests_at_once_make_one_app(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["a1"] = new_app("a1", organisation=True)
        fake.apps["b2"] = new_app("b2", organisation=True)
        subject = accounts(fake, tmp_path)
        results = await asyncio.gather(
            subject.create_app("a1"), subject.create_app("b2"), return_exceptions=True
        )
    assert sum(isinstance(r, AccountsError) for r in results) == 1
    assert await Instance.objects.acount() == 1


async def test_a_code_github_refuses_leaves_nothing_behind(tmp_path: Path) -> None:
    with (
        github_fake() as fake,
        pytest.raises(
            AccountsError,
            match=r"^GitHub did not accept the code\. Start again from the setup page\.$",
        ),
    ):
        await accounts(fake, tmp_path).create_app("nope")
    assert not (tmp_path / "keys").exists() or list((tmp_path / "keys").iterdir()) == []
    assert await Instance.objects.acount() == 0
    assert await AuditEvent.objects.acount() == 0


async def test_a_github_that_does_not_answer_is_a_try_again(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.fail["/app-manifests/c0de/conversions"] = (503, {})
        with pytest.raises(
            AccountsError, match=r"^GitHub did not answer\. Try again in a minute\.$"
        ):
            await accounts(fake, tmp_path).create_app("c0de")
    assert await Instance.objects.acount() == 0


async def test_creating_the_app_logs_no_secret(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        await accounts(fake, tmp_path).create_app("c0de")
    text = caplog.text + "\n".join(
        f"{record.getMessage()} {record.exc_text or ''} {record.exc_info or ''}"
        for record in caplog.records
    )
    for secret in ("c0de", "s3cret-client", "hook-c0de", "PRIVATE KEY"):
        assert secret not in text


async def test_the_installation_is_recorded_when_it_is_on_the_owners_account(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        installation(fake)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        state = await subject.install(77)
    assert state["installed"] is True
    row = await Instance.objects.aget()
    assert (row.installation_id, row.installed_at) == (77, NOW)
    events = [(e.action, e.detail) async for e in AuditEvent.objects.order_by("pk")]
    assert events[-1] == ("app_installed", f"on {OWNER}")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"account": 1234}, f"That installation is not on {OWNER}'s account."),
        ({"app": 999}, "That installation belongs to another GitHub App."),
    ],
)
async def test_an_installation_that_is_not_the_apps_or_the_owners_is_refused(
    tmp_path: Path, changes: dict[str, int], message: str
) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        installation(fake, **changes)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        with pytest.raises(AccountsError) as caught:
            await subject.install(77)
    assert str(caught.value) == message
    assert (await Instance.objects.aget()).installation_id is None
    assert [e.action async for e in AuditEvent.objects.all()] == ["app_created"]


async def test_a_second_installation_is_refused(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        installation(fake)
        installation(fake, 78)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        await subject.install(77)
        with pytest.raises(AccountsError, match=r"^The GitHub App is installed already\.$"):
            await subject.install(78)
    assert (await Instance.objects.aget()).installation_id == 77


async def test_installing_before_the_app_exists_is_refused(tmp_path: Path) -> None:
    with github_fake() as fake:
        installation(fake)
        with pytest.raises(AccountsError, match=r"^There is no GitHub App yet\.$"):
            await accounts(fake, tmp_path).install(77)


async def test_an_installation_github_does_not_know_is_refused(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        with pytest.raises(AccountsError, match="GitHub"):
            await subject.install(77)


def token_requests(fake: FakeGitHub) -> int:
    return sum(r.path.endswith("/access_tokens") for r in fake.requests)


async def test_an_installation_token_is_used_until_five_minutes_before_it_expires(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        installation(fake)
        fake.expires_at = (NOW + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        await accounts(fake, tmp_path).create_app("c0de")
        await accounts(fake, tmp_path).install(77)
        clock = [NOW]
        subject = Accounts(client_for(fake), tmp_path / "keys", clock=lambda: clock[0])
        first = await subject.installation_token()
        assert await subject.installation_token() == first
        assert token_requests(fake) == 1
        clock[0] = NOW + timedelta(minutes=54)
        assert await subject.installation_token() == first
        clock[0] = NOW + timedelta(minutes=56)
        assert await subject.installation_token() != first
        assert token_requests(fake) == 2


async def test_an_installation_token_needs_an_installed_app(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        with pytest.raises(AccountsError, match=r"^The GitHub App is not installed yet\.$"):
            await subject.installation_token()


def refuse_the_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the audit log is unwritable")

    monkeypatch.setattr(audit, "record", refuse)


async def test_a_failing_audit_write_leaves_no_app_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refuse_the_audit(monkeypatch)
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        with pytest.raises(RuntimeError, match="unwritable"):
            await accounts(fake, tmp_path).create_app("c0de")
    assert await Instance.objects.acount() == 0


async def test_a_failing_audit_write_leaves_no_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        installation(fake)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        refuse_the_audit(monkeypatch)
        with pytest.raises(RuntimeError, match="unwritable"):
            await subject.install(77)
    row = await Instance.objects.aget()
    assert (row.installation_id, row.installed_at) == (None, None)


async def test_a_key_that_cannot_be_written_leaves_no_row_and_logs_no_secret(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    (tmp_path / "keys").write_text("a file where the folder should be")
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        with pytest.raises(AccountsError) as caught:
            await accounts(fake, tmp_path).create_app("c0de")
    assert str(caught.value) == (
        "GitHub created the App, but the orchestrator could not save its keys. The "
        "orchestrator's log says why. Delete the App at "
        f"https://github.com/organizations/{OWNER}/settings/apps/footfall-test "
        "before you start again."
    )
    assert await Instance.objects.acount() == 0
    assert await AuditEvent.objects.acount() == 0
    text = caplog.text + "".join(f"{r.exc_text} {r.exc_info}" for r in caplog.records)
    assert "key files could not be written" in text
    for secret in ("c0de", "s3cret-client", "PRIVATE KEY"):
        assert secret not in text


def _not_a_key(keys: Path) -> None:
    write_key(keys, APP_KEY, "not a key")


def _missing(keys: Path) -> None:
    (keys / APP_KEY).unlink()


def _linked(keys: Path) -> None:
    real = keys.parent / "elsewhere.pem"
    real.write_text("not a key")
    (keys / APP_KEY).unlink()
    (keys / APP_KEY).symlink_to(real)


def _open_to_others(keys: Path) -> None:
    (keys / APP_KEY).chmod(0o644)


@pytest.mark.parametrize("spoil", [_not_a_key, _missing, _linked, _open_to_others])
async def test_a_key_file_that_cannot_be_read_is_the_same_message_and_no_secret(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, spoil: Callable[[Path], None]
) -> None:
    caplog.set_level(logging.DEBUG)
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        installation(fake)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        spoil(tmp_path / "keys")
        with pytest.raises(AccountsError) as caught:
            await subject.install(77)
        assert not any(r.path.startswith("/app/installations") for r in fake.requests)
    assert str(caught.value) == (
        "The orchestrator cannot use the GitHub App's key files. See its log."
    )
    text = caplog.text + "".join(f"{r.exc_text} {r.exc_info}" for r in caplog.records)
    assert "the App's key could not be used" in text
    assert "not a key" not in text
    assert "PRIVATE KEY" not in text


async def test_a_token_github_refuses_is_a_message_for_the_person(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        installation(fake)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        await subject.install(77)
        fake.fail["/app/installations/77/access_tokens"] = (401, {})
        with pytest.raises(AccountsError) as caught:
            await subject.installation_token()
    assert str(caught.value) == "GitHub refused the App's token. Check the App on GitHub."


# ---------------------------------------------------------------- signing in

VERIFIER = "v" * 43
CALLBACK = "https://footfall.example.com/auth/callback"
REPOS = (f"{OWNER}/api", f"{OWNER}/web")


async def installed(
    fake: FakeGitHub, tmp_path: Path, *, organisation: bool = True, team: str = ""
) -> Accounts:
    """An Accounts whose App is made and installed, on an organisation or on `octocat`."""
    fake.apps["c0de"] = new_app("c0de", organisation=organisation)
    fake.installations[77] = {
        "id": 77,
        "app_id": 4242,
        "account": {"id": 9001, "login": OWNER}
        if organisation
        else {"id": 583231, "login": "octocat"},
    }
    subject = accounts(fake, tmp_path)
    await subject.create_app("c0de")
    await subject.install(77)
    if team:
        await Instance.objects.aupdate(team=team)
    fake.repositories = list(REPOS)
    return subject


def paths(fake: FakeGitHub) -> list[str]:
    return [f"{request.method} {request.path}" for request in fake.requests]


async def events() -> list[str]:
    return [e.action async for e in AuditEvent.objects.order_by("id")]


async def test_signing_in_records_the_person_and_their_repositories(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path, organisation=False)
        fake.users["sign1"] = (583231, "octocat")
        for name in REPOS:
            fake.permissions[(name, "octocat")] = "write"
        before = len(fake.requests)
        result = await subject.sign_in("sign1", VERIFIER, CALLBACK)
        seen = paths(fake)[before:]
    assert result == {
        "id": 583231,
        "login": "octocat",
        "allowed": True,
        "admin": True,
        "reason": "",
    }
    person = await Person.objects.aget()
    assert (person.github_id, person.login, person.allowed, person.admin, person.reason) == (
        583231,
        "octocat",
        True,
        True,
        "",
    )
    assert (person.checked_at, person.session_until) == (NOW, NOW + timedelta(hours=12))
    assert {r.repository async for r in Readable.objects.filter(person=person)} == set(REPOS)
    assert await events() == ["app_created", "app_installed", "signed_in"]
    assert seen.count("POST /login/oauth/access_token") == 1
    assert seen.count("GET /user") == 1


async def test_a_refused_sign_in_records_the_reason_and_no_session(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        fake.users["sign1"] = (1001, "mona")
        result = await subject.sign_in("sign1", VERIFIER, CALLBACK)
    reason = f"mona is not a member of {OWNER}."
    assert result == {
        "id": 1001,
        "login": "mona",
        "allowed": False,
        "admin": False,
        "reason": reason,
    }
    person = await Person.objects.aget()
    assert (person.allowed, person.reason, person.session_until) == (False, reason, None)
    assert await Readable.objects.acount() == 0
    refusal = await AuditEvent.objects.aget(action="sign_in_refused")
    assert (refusal.person_id, refusal.login, refusal.detail) == (1001, "mona", reason)


async def test_a_refusal_drops_the_repositories_an_earlier_sign_in_found(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        fake.users["sign1"] = (1001, "mona")
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        fake.permissions[(REPOS[0], "mona")] = "read"
        assert (await subject.sign_in("sign1", VERIFIER, CALLBACK))["allowed"] is True
        assert await Readable.objects.acount() == 1
        del fake.members[(OWNER, "mona")]
        assert (await subject.sign_in("sign1", VERIFIER, CALLBACK))["allowed"] is False
    assert await Readable.objects.acount() == 0
    assert (await Person.objects.aget()).session_until is None


async def test_a_renamed_login_updates_the_same_person(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path, organisation=False)
        fake.users["one"] = (583231, "octocat")
        fake.users["two"] = (583231, "octocat-renamed")
        await subject.sign_in("one", VERIFIER, CALLBACK)
        await subject.sign_in("two", VERIFIER, CALLBACK)
    assert await Person.objects.acount() == 1
    assert (await Person.objects.aget()).login == "octocat-renamed"


async def test_a_new_role_found_at_sign_in_is_recorded(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        fake.users["one"] = (1001, "mona")
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        await subject.sign_in("one", VERIFIER, CALLBACK)
        assert not await AuditEvent.objects.filter(action="role_changed").aexists()
        await subject.sign_in("one", VERIFIER, CALLBACK)
        assert not await AuditEvent.objects.filter(action="role_changed").aexists()
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "admin"}
        await subject.sign_in("one", VERIFIER, CALLBACK)
        assert (await Person.objects.aget()).admin is True
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        await subject.sign_in("one", VERIFIER, CALLBACK)
    changes = [e async for e in AuditEvent.objects.filter(action="role_changed").order_by("id")]
    assert [(e.person_id, e.login, e.detail) for e in changes] == [
        (1001, "mona", "now an admin"),
        (1001, "mona", "no longer an admin"),
    ]


async def test_signing_in_before_the_app_is_installed_is_refused(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        subject = accounts(fake, tmp_path)
        with pytest.raises(AccountsError, match=r"^Footfall's GitHub App is not installed yet\.$"):
            await subject.sign_in("sign1", VERIFIER, CALLBACK)
        await subject.create_app("c0de")
        with pytest.raises(AccountsError, match=r"^Footfall's GitHub App is not installed yet\.$"):
            await subject.sign_in("sign1", VERIFIER, CALLBACK)
        assert not any("login/oauth" in request.path for request in fake.requests)


async def test_a_code_github_does_not_accept_is_refused(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        with pytest.raises(
            AccountsError, match=r"^GitHub did not accept the sign-in\. Try again\.$"
        ):
            await subject.sign_in("unknown", VERIFIER, CALLBACK)
    assert await Person.objects.acount() == 0


async def test_a_sign_in_github_does_not_answer_is_refused_and_changes_nothing(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        fake.users["one"] = (1001, "mona")
        fake.fail["/login/oauth/access_token"] = (503, {})
        with pytest.raises(
            AccountsError, match=r"^GitHub did not answer\. Try again in a minute\.$"
        ):
            await subject.sign_in("one", VERIFIER, CALLBACK)
    assert await Person.objects.acount() == 0
    assert await events() == ["app_created", "app_installed"]


async def test_a_permission_check_github_does_not_answer_changes_nothing(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        fake.users["one"] = (1001, "mona")
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        fake.fail[f"/repos/{REPOS[1]}/collaborators/mona/permission"] = (503, {})
        with pytest.raises(AccountsError, match="did not answer"):
            await subject.sign_in("one", VERIFIER, CALLBACK)
    assert await Person.objects.acount() == 0


async def test_a_sign_in_that_takes_too_long_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path, organisation=False)
        fake.users["one"] = (583231, "octocat")
        monkeypatch.setattr("footfall.accounts.SIGN_IN_DEADLINE", 0.2)
        fake.delay = 0.5
        with pytest.raises(
            AccountsError, match=r"^GitHub took too long to answer\. Try again in a minute\.$"
        ):
            await subject.sign_in("one", VERIFIER, CALLBACK)
    assert await Person.objects.acount() == 0


async def test_a_sign_in_logs_no_secret(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        fake.users["secret-code-1"] = (1001, "mona")
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        fake.permissions[(REPOS[0], "mona")] = "read"
        await subject.sign_in("secret-code-1", VERIFIER, CALLBACK)
        with pytest.raises(AccountsError):
            await subject.sign_in("unknown-code", VERIFIER, CALLBACK)
    text = caplog.text + "".join(f"{r.exc_text} {r.exc_info}" for r in caplog.records)
    for secret in (
        "secret-code-1",
        "unknown-code",
        VERIFIER,
        "ghu_fake_",
        "ghs_fake_",
        "s3cret-client",
        "PRIVATE KEY",
    ):
        assert secret not in text


async def test_a_persons_access_is_read_from_the_last_check(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        fake.users["one"] = (1001, "mona")
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        fake.permissions[(REPOS[1], "mona")] = "read"
        await subject.sign_in("one", VERIFIER, CALLBACK)
        before = len(fake.requests)
        answer = await subject.person(1001)
        assert len(fake.requests) == before
    assert answer == {
        "id": 1001,
        "login": "mona",
        "allowed": True,
        "admin": False,
        "checked_at": NOW.isoformat(),
        "repositories": [REPOS[1]],
    }


async def test_an_unknown_person_is_refused(tmp_path: Path) -> None:
    with github_fake() as fake, pytest.raises(AccountsError, match=r"^There is no person 5\.$"):
        await accounts(fake, tmp_path).person(5)


@pytest.mark.parametrize("path", ["/login/oauth/access_token", "/user"])
async def test_a_refusal_of_the_exchange_or_the_user_is_a_sign_in_not_accepted(
    tmp_path: Path, path: str
) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        fake.users["one"] = (1001, "mona")
        fake.fail[path] = (403, {})
        with pytest.raises(
            AccountsError, match=r"^GitHub did not accept the sign-in\. Try again\.$"
        ):
            await subject.sign_in("one", VERIFIER, CALLBACK)
    assert await Person.objects.acount() == 0


@pytest.mark.parametrize(
    ("path", "status"),
    [
        (f"/orgs/{OWNER}/memberships/mona", 401),
        ("/installation/repositories", 403),
        (f"/repos/{REPOS[0]}/collaborators/mona/permission", 403),
    ],
)
async def test_a_refusal_of_the_access_check_blames_the_apps_permissions(
    tmp_path: Path, path: str, status: int
) -> None:
    message = (
        "GitHub refused the App's access check. "
        "Ask an admin to look at the App's permissions on GitHub."
    )
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        fake.users["one"] = (1001, "mona")
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        fake.fail[path] = (status, {})
        with pytest.raises(AccountsError) as caught:
            await subject.sign_in("one", VERIFIER, CALLBACK)
    assert str(caught.value) == message
    assert await Person.objects.acount() == 0


async def test_a_save_that_fails_leaves_everything_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        fake.users["one"] = (1001, "mona")
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        fake.permissions[(REPOS[0], "mona")] = "read"
        await subject.sign_in("one", VERIFIER, CALLBACK)
        before = (
            await Person.objects.values().aget(),
            sorted([r.repository async for r in Readable.objects.all()]),
        )
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "admin"}
        fake.permissions[(REPOS[1], "mona")] = "write"
        refuse_the_audit(monkeypatch)
        with pytest.raises(RuntimeError, match="unwritable"):
            await subject.sign_in("one", VERIFIER, CALLBACK)
        fake.users["two"] = (2002, "hubot")
        fake.members[(OWNER, "hubot")] = {"state": "active", "role": "member"}
        with pytest.raises(RuntimeError, match="unwritable"):
            await subject.sign_in("two", VERIFIER, CALLBACK)
    after = (
        await Person.objects.values().aget(),
        sorted([r.repository async for r in Readable.objects.all()]),
    )
    assert after == before
    assert await Person.objects.acount() == 1


# ---------------------------------------------------------------- the hourly check

GONE = "Footfall's GitHub App is no longer installed."
SUSPENDED = "Footfall's GitHub App is suspended on GitHub."
TOKENS = "/app/installations/77/access_tokens"


async def members_signed_in(
    fake: FakeGitHub, tmp_path: Path, *people: tuple[int, str, str]
) -> tuple[Accounts, list[datetime]]:
    """An installed Accounts with a clock that can be moved, and each of `people` (id, login,
    role in the organisation) signed in with read access to the first repository."""
    fake.expires_at = (NOW + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    clock = [NOW]
    subject = await installed(fake, tmp_path)
    subject._clock = lambda: clock[0]
    for number, login, role in people:
        fake.users[login] = (number, login)
        fake.members[(OWNER, login)] = {"state": "active", "role": role}
        fake.permissions[(REPOS[0], login)] = "read"
        await subject.sign_in(login, VERIFIER, CALLBACK)
    return subject, clock


def asked_about(fake: FakeGitHub, login: str) -> list[str]:
    return [r.path for r in fake.requests if r.path.endswith(f"/{login}")]


async def test_someone_removed_from_the_organisation_loses_access_at_the_next_check(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member")
        )
        del fake.members[(OWNER, "mona")]
        clock[0] = NOW + timedelta(hours=1)
        await subject.check_open_sessions()
    mona = await Person.objects.aget(github_id=1001)
    assert (mona.allowed, mona.session_until, mona.checked_at) == (False, None, clock[0])
    assert mona.reason == f"mona is not a member of {OWNER}."
    assert not await Readable.objects.filter(person=mona).aexists()
    lost = [e async for e in AuditEvent.objects.filter(action="access_lost")]
    assert [(e.person_id, e.login, e.detail) for e in lost] == [(1001, "mona", mona.reason)]
    hubot = await Person.objects.aget(github_id=2002)
    assert (hubot.allowed, hubot.checked_at) == (True, clock[0])
    assert hubot.session_until == NOW + timedelta(hours=12)
    assert [r.repository async for r in Readable.objects.filter(person=hubot)] == [REPOS[0]]


async def test_a_revoked_authorisation_ends_the_persons_access(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member")
        )
        before = len(fake.requests)
        clock[0] = NOW + timedelta(minutes=20)
        assert await subject.revoke(1001) is True
        assert len(fake.requests) == before  # no call to GitHub
    mona = await Person.objects.aget(github_id=1001)
    reason = "mona revoked the GitHub App's authorisation."
    assert (mona.allowed, mona.session_until, mona.checked_at, mona.reason) == (
        False,
        None,
        clock[0],
        reason,
    )
    assert not await Readable.objects.filter(person=mona).aexists()
    lost = [e async for e in AuditEvent.objects.filter(action="access_lost")]
    assert [(e.person_id, e.login, e.detail) for e in lost] == [(1001, "mona", reason)]
    assert (await Person.objects.aget(github_id=2002)).allowed is True


async def test_revoking_someone_footfall_has_never_seen_does_nothing(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, _ = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        assert await subject.revoke(424242) is False
    assert (await Person.objects.aget(github_id=1001)).allowed is True
    assert await Person.objects.acount() == 1
    assert not await AuditEvent.objects.filter(action="access_lost").aexists()


async def test_revoking_someone_already_refused_records_nothing_more(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, _ = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        assert await subject.revoke(1001) is True
        assert await subject.revoke(1001) is False
    assert await AuditEvent.objects.filter(action="access_lost").acount() == 1


async def test_a_revoked_person_can_sign_in_again(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        clock[0] = NOW + timedelta(minutes=20)
        assert await subject.revoke(1001) is True
        clock[0] = NOW + timedelta(minutes=30)
        result = await subject.sign_in("mona", VERIFIER, CALLBACK)
    assert result["allowed"] is True
    mona = await Person.objects.aget(github_id=1001)
    assert (mona.allowed, mona.reason) == (True, "")
    assert mona.session_until == NOW + timedelta(minutes=30, hours=12)


async def test_a_check_that_began_before_a_revocation_does_not_undo_it(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        clock[0] = NOW + timedelta(hours=1)
        assert await subject.revoke(1001) is True
    await sync_to_async(accounts_module._save_check)(
        1001, "mona", Verdict(True, False, "", REPOS), NOW + timedelta(minutes=30)
    )
    mona = await Person.objects.aget(github_id=1001)
    assert mona.allowed is False
    assert mona.session_until is None
    assert not await Readable.objects.filter(person=mona).aexists()


async def test_a_check_cannot_restore_someone_revoked_after_it_read_the_list(
    tmp_path: Path,
) -> None:
    real = accounts_module._to_check
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        clock[0] = NOW + timedelta(hours=1)

        def read_then_revoke(now: datetime) -> list[tuple[int, str]]:
            people = real(now)
            accounts_module._revoke(1001, clock[0])
            return people

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(accounts_module, "_to_check", read_then_revoke)
            await subject.check_open_sessions()
    mona = await Person.objects.aget(github_id=1001)
    assert mona.allowed is False
    assert mona.session_until is None
    assert not await Readable.objects.filter(person=mona).aexists()
    assert await AuditEvent.objects.filter(action="access_lost").acount() == 1


async def test_a_check_returns_true_when_it_ran_to_the_end(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, _ = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        assert await subject.check_open_sessions() is True


async def test_a_check_returns_false_when_github_does_not_answer(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        fake.fail["/installation/repositories"] = (502, {})
        clock[0] = NOW + timedelta(hours=1)
        assert await subject.check_open_sessions() is False
        assert await subject.check_open_sessions(fresh=True) is False


async def test_a_check_with_no_app_to_check_returns_true(tmp_path: Path) -> None:
    with github_fake() as fake:
        assert await accounts(fake, tmp_path).check_open_sessions() is True


async def test_a_fresh_check_asks_for_a_new_installation_token(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, _ = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))

        def minted() -> int:
            return sum(1 for r in fake.requests if r.method == "POST" and r.path == TOKENS)

        before = minted()
        await subject.check_open_sessions()
        assert minted() == before  # the kept token is still good
        await subject.check_open_sessions(fresh=True)
        assert minted() == before + 1


async def test_a_check_github_does_not_answer_keeps_the_last_result(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        before = (
            await Person.objects.values().aget(),
            [r.repository async for r in Readable.objects.all()],
        )
        fake.fail["/installation/repositories"] = (502, {})
        clock[0] = NOW + timedelta(hours=1)
        with caplog.at_level(logging.WARNING):
            await subject.check_open_sessions()
    after = (
        await Person.objects.values().aget(),
        [r.repository async for r in Readable.objects.all()],
    )
    assert after == before
    assert "GitHubUnavailable" in caplog.text
    assert not await AuditEvent.objects.filter(action="access_lost").aexists()


async def test_a_refusal_that_is_not_about_the_person_keeps_the_rows_and_names_its_status(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        before = await Person.objects.values().aget()
        fake.fail[f"/orgs/{OWNER}/memberships/mona"] = (403, {})
        clock[0] = NOW + timedelta(hours=1)
        with caplog.at_level(logging.WARNING):
            await subject.check_open_sessions()
    assert await Person.objects.values().aget() == before
    assert "GitHubRefused" in caplog.text
    assert "403" in caplog.text


async def test_key_files_that_cannot_be_used_keep_the_rows_and_are_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        before = await Person.objects.values().aget()
        (tmp_path / "keys" / APP_KEY).unlink()
        clock[0] = NOW + timedelta(minutes=6)  # the cached token is due for a new one
        with caplog.at_level(logging.WARNING):
            await subject.check_open_sessions()
    assert await Person.objects.values().aget() == before
    assert "AccountsError" in caplog.text


async def test_a_check_that_fails_part_way_keeps_what_it_saved_and_stops(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member")
        )
        fake.fail[f"/orgs/{OWNER}/memberships/hubot"] = (503, {})
        del fake.members[(OWNER, "mona")]
        clock[0] = NOW + timedelta(hours=1)
        await subject.check_open_sessions()
        hubot = await Person.objects.aget(github_id=2002)
        mona = await Person.objects.aget(github_id=1001)
    # The longest-unchecked person comes first, then by id: mona is saved, hubot is not reached.
    assert (mona.allowed, hubot.allowed, hubot.checked_at) == (False, True, NOW)


@pytest.mark.parametrize(
    ("status", "reason", "deleted"), [(404, GONE, True), (403, SUSPENDED, False)]
)
async def test_an_installation_that_is_gone_ends_everyones_access(
    tmp_path: Path, status: int, reason: str, deleted: bool
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "admin")
        )
        assert await Readable.objects.acount() == 2
        fake.fail[TOKENS] = (status, {})
        if not deleted:
            fake.installations[77]["suspended_at"] = "2026-12-07T12:05:00Z"
        clock[0] = NOW + timedelta(minutes=6)  # past the token's margin: ask for another
        await subject.check_open_sessions()
        assert (await subject.state())["installed"] is not deleted
    async for person in Person.objects.all():
        assert (person.allowed, person.session_until, person.reason) == (False, None, reason)
        assert person.checked_at == clock[0]
    assert await Readable.objects.acount() == 0
    lost = [e async for e in AuditEvent.objects.filter(action="access_lost")]
    assert sorted((e.person_id, e.detail) for e in lost) == [(1001, reason), (2002, reason)]
    instance = await Instance.objects.aget()
    assert (instance.installation_id is None) is deleted
    assert (instance.installed_at is None) is deleted
    uninstalled = await AuditEvent.objects.filter(action="app_uninstalled").acount()
    assert uninstalled == (1 if deleted else 0)


async def test_signing_in_after_the_app_is_uninstalled_ends_everyones_access(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member")
        )
        fake.fail[TOKENS] = (404, {})
        clock[0] = NOW + timedelta(minutes=6)
        fake.users["again"] = (1001, "mona")
        with pytest.raises(AccountsError) as caught:
            await subject.sign_in("again", VERIFIER, CALLBACK)
    assert str(caught.value) == GONE
    async for person in Person.objects.all():
        assert (person.allowed, person.session_until, person.reason) == (False, None, GONE)
    assert await Readable.objects.acount() == 0
    assert await AuditEvent.objects.filter(action="access_lost").acount() == 2
    assert (await Instance.objects.aget()).installation_id is None
    assert await AuditEvent.objects.filter(action="app_uninstalled").acount() == 1


async def test_signing_in_to_a_suspended_app_ends_everyones_access_and_stays_recorded(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member")
        )
        fake.fail[TOKENS] = (403, {})
        fake.installations[77]["suspended_at"] = "2026-12-07T12:05:00Z"
        clock[0] = NOW + timedelta(minutes=6)
        fake.users["again"] = (1001, "mona")
        with pytest.raises(AccountsError) as caught:
            await subject.sign_in("again", VERIFIER, CALLBACK)
    assert str(caught.value) == SUSPENDED
    async for person in Person.objects.all():
        assert (person.allowed, person.session_until, person.reason) == (False, None, SUSPENDED)
    assert await Readable.objects.acount() == 0
    assert await AuditEvent.objects.filter(action="access_lost").acount() == 2
    assert (await Instance.objects.aget()).installation_id == 77
    assert not await AuditEvent.objects.filter(action="app_uninstalled").aexists()


async def test_a_check_with_no_installation_asks_github_nothing(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        subject = accounts(fake, tmp_path)
        await subject.check_open_sessions()
        await subject.create_app("c0de")
        before = len(fake.requests)
        await subject.check_open_sessions()
        assert len(fake.requests) == before


async def test_a_person_whose_session_has_ended_is_not_checked(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, _ = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member")
        )
        await Person.objects.filter(github_id=1001).aupdate(session_until=NOW)
        fake.requests.clear()
        await subject.check_open_sessions()
        assert asked_about(fake, "mona") == []
        assert asked_about(fake, "hubot") != []


async def test_a_role_change_is_recorded_once(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "admin"}
        clock[0] = NOW + timedelta(hours=1)
        await subject.check_open_sessions()
        await subject.check_open_sessions()
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        await subject.check_open_sessions()
    changes = [e async for e in AuditEvent.objects.filter(action="role_changed").order_by("id")]
    assert [(e.person_id, e.login, e.detail) for e in changes] == [
        (1001, "mona", "now an admin"),
        (1001, "mona", "no longer an admin"),
    ]


async def test_a_repository_removed_from_the_installation_disappears_from_the_list(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, _ = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        fake.permissions[(REPOS[1], "mona")] = "read"
        await subject.check_open_sessions()
        assert (await subject.person(1001))["repositories"] == sorted(REPOS)
        fake.repositories = [REPOS[1]]
        await subject.check_open_sessions()
        assert (await subject.person(1001))["repositories"] == [REPOS[1]]


async def test_a_check_overtaken_by_a_newer_sign_in_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        fake.permissions[(REPOS[1], "mona")] = "read"
        real = real_check
        calls: list[int] = []

        async def overtaken(*args: Any, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) > 1:
                return await real(*args, **kwargs)
            clock[0] = NOW + timedelta(hours=2)
            fake.users["again"] = (1001, "mona")
            await subject.sign_in("again", VERIFIER, CALLBACK)  # a newer sign-in lands first
            return Verdict(False, False, "stale refusal", ())

        monkeypatch.setattr(accounts_module, "check", overtaken)
        clock[0] = NOW + timedelta(hours=1)
        await subject.check_open_sessions()
    person = await Person.objects.aget()
    assert (person.allowed, person.reason) == (True, "")
    assert person.checked_at == NOW + timedelta(hours=2)
    assert person.session_until == NOW + timedelta(hours=14)
    assert sorted([r.repository async for r in Readable.objects.all()]) == sorted(REPOS)
    assert not await AuditEvent.objects.filter(action="access_lost").aexists()


async def test_a_check_that_starts_at_the_time_of_the_last_one_saves(tmp_path: Path) -> None:
    """The newer of the two wins, and a check as new as the sign-in is not older than it."""
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        del fake.members[(OWNER, "mona")]
        assert clock[0] == (await Person.objects.aget()).checked_at  # the clock has not moved
        await subject.check_open_sessions()
    person = await Person.objects.aget()
    assert (person.allowed, person.checked_at) == (False, NOW)
    assert await AuditEvent.objects.filter(action="access_lost").acount() == 1


async def test_a_token_github_refuses_during_a_check_is_not_kept(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        clock[0] = NOW + timedelta(minutes=1)  # the cached token is still good
        fake.fail[f"/orgs/{OWNER}/memberships/mona"] = (401, {})
        await subject.check_open_sessions()
        assert (await Person.objects.aget()).allowed is True
        del fake.fail[f"/orgs/{OWNER}/memberships/mona"]
        fake.fail[TOKENS] = (404, {})
        await subject.check_open_sessions()  # asks for a new token and finds it gone
    assert (await Person.objects.aget()).reason == GONE
    assert (await Instance.objects.aget()).installation_id is None


async def test_two_ends_for_one_installation_record_one_uninstall() -> None:
    await Instance.objects.acreate(
        app_id=1,
        slug="s",
        client_id="c",
        owner_id=9001,
        owner_login=OWNER,
        organisation=True,
        created_at=NOW,
        installation_id=77,
        installed_at=NOW,
    )
    gone = InstallationGone(GONE, deleted=True)
    await sync_to_async(_end_access)(gone, NOW, 77)
    await sync_to_async(_end_access)(gone, NOW, 77)
    assert await AuditEvent.objects.filter(action="app_uninstalled").acount() == 1


async def test_a_newer_installation_is_not_forgotten_by_an_end_for_an_older_one() -> None:
    await Instance.objects.acreate(
        app_id=1,
        slug="s",
        client_id="c",
        owner_id=9001,
        owner_login=OWNER,
        organisation=True,
        created_at=NOW,
        installation_id=78,
        installed_at=NOW,
    )
    await sync_to_async(_end_access)(InstallationGone(GONE, deleted=True), NOW, 77)
    assert (await Instance.objects.aget()).installation_id == 78
    assert not await AuditEvent.objects.filter(action="app_uninstalled").aexists()


async def test_an_admin_who_loses_access_gets_an_access_lost_entry_alone(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "admin"))
        del fake.members[(OWNER, "mona")]
        clock[0] = NOW + timedelta(hours=1)
        await subject.check_open_sessions()
    assert await AuditEvent.objects.filter(action="access_lost").acount() == 1
    assert not await AuditEvent.objects.filter(action="role_changed").aexists()


async def test_the_web_process_events_are_recorded_with_no_person(tmp_path: Path) -> None:
    with github_fake() as fake:
        await accounts(fake, tmp_path).audit("setup_code_used")
    event = await AuditEvent.objects.aget()
    assert (event.action, event.at, event.person_id, event.login, event.detail) == (
        "setup_code_used",
        NOW,
        None,
        "",
        "",
    )


# ---------------------------------------------------------------- logins and the owner


def rename(fake: FakeGitHub, number: int, old: str, new: str) -> None:
    """Rename GitHub's account `number` from `old` to `new`. Its memberships and permissions
    go with it."""
    fake.logins[number] = new
    for org, login in [key for key in fake.members if key[1] == old]:
        fake.members[(org, new)] = fake.members.pop((org, login))
    for name, login in [key for key in fake.permissions if key[1] == old]:
        fake.permissions[(name, new)] = fake.permissions.pop((name, login))


async def test_a_renamed_person_is_checked_under_their_new_login(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        rename(fake, 1001, "mona", "mona-renamed")
        fake.members[(OWNER, "mona-renamed")] = {"state": "active", "role": "admin"}
        clock[0] = NOW + timedelta(hours=1)
        await subject.check_open_sessions()
    person = await Person.objects.aget()
    assert (person.login, person.allowed, person.admin, person.checked_at) == (
        "mona-renamed",
        True,
        True,
        clock[0],
    )
    change = await AuditEvent.objects.aget(action="role_changed")
    assert (change.person_id, change.login, change.detail) == (
        1001,
        "mona-renamed",
        "now an admin",
    )


async def test_a_person_whose_old_login_is_someone_elses_now_is_checked_as_themselves(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        rename(fake, 1001, "mona", "mona-renamed")
        # Another account takes the old login: an owner of the organisation who reads both.
        fake.logins[3003] = "mona"
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "admin"}
        for name in REPOS:
            fake.permissions[(name, "mona")] = "admin"
        clock[0] = NOW + timedelta(hours=1)
        await subject.check_open_sessions()
    person = await Person.objects.aget()
    assert (person.login, person.allowed, person.admin) == ("mona-renamed", True, False)
    assert [r.repository async for r in Readable.objects.all()] == [REPOS[0]]
    assert not await AuditEvent.objects.filter(action="role_changed").aexists()


async def test_a_person_whose_account_github_no_longer_has_loses_access(tmp_path: Path) -> None:
    reason = "GitHub has no account for mona."
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member")
        )
        del fake.logins[1001]
        clock[0] = NOW + timedelta(hours=1)
        await subject.check_open_sessions()
    mona = await Person.objects.aget(github_id=1001)
    assert (mona.login, mona.allowed, mona.session_until, mona.reason) == (
        "mona",
        False,
        None,
        reason,
    )
    assert not await Readable.objects.filter(person=mona).aexists()
    lost = [e async for e in AuditEvent.objects.filter(action="access_lost")]
    assert [(e.person_id, e.login, e.detail) for e in lost] == [(1001, "mona", reason)]
    assert (await Person.objects.aget(github_id=2002)).allowed is True


async def test_a_login_github_does_not_give_keeps_the_last_result(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        before = await Person.objects.values().aget()
        fake.fail["/user/1001"] = (502, {})
        clock[0] = NOW + timedelta(hours=1)
        with caplog.at_level(logging.WARNING):
            await subject.check_open_sessions()
    assert await Person.objects.values().aget() == before
    assert "GitHubUnavailable" in caplog.text


async def test_an_organisation_renamed_on_github_is_the_owner_from_the_next_check(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    renamed = "Negroni-Studios"
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        fake.installations[77]["account"]["login"] = renamed
        fake.members[(renamed, "mona")] = fake.members.pop((OWNER, "mona"))
        clock[0] = NOW + timedelta(hours=1)
        with caplog.at_level(logging.INFO, logger="footfall.accounts"):
            await subject.check_open_sessions()
        state = await subject.state()
    assert (await Instance.objects.aget()).owner_login == renamed
    assert state["owner"] == renamed
    assert (await Person.objects.aget()).allowed is True
    messages = [record.getMessage() for record in caplog.records]
    assert f"the GitHub App's owner {OWNER} is called {renamed} on GitHub now" in messages


async def test_an_installation_github_no_longer_has_ends_everyones_access(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        del fake.installations[77]
        clock[0] = NOW + timedelta(minutes=1)  # the kept token is still in date
        await subject.check_open_sessions()
    person = await Person.objects.aget()
    assert (person.allowed, person.session_until, person.reason) == (False, None, GONE)
    assert (await Instance.objects.aget()).installation_id is None


async def test_a_suspended_installation_ends_everyones_access_with_a_token_in_hand(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        fake.installations[77]["suspended_at"] = "2026-12-07T12:30:00Z"
        clock[0] = NOW + timedelta(minutes=1)  # the kept token is still in date
        await subject.check_open_sessions()
    person = await Person.objects.aget()
    assert (person.allowed, person.session_until, person.reason) == (False, None, SUSPENDED)
    assert (await Instance.objects.aget()).installation_id == 77


async def test_a_refused_token_without_a_suspension_keeps_the_last_result(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        before = await Person.objects.values().aget()
        fake.fail[TOKENS] = (403, {})
        clock[0] = NOW + timedelta(minutes=6)  # past the token's margin: ask for another
        with caplog.at_level(logging.WARNING):
            await subject.check_open_sessions()
    assert await Person.objects.values().aget() == before
    assert not await AuditEvent.objects.filter(action="access_lost").aexists()
    assert "AccountsError" in caplog.text


async def test_signing_in_when_github_refuses_the_token_without_a_suspension_ends_nothing(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        fake.fail[TOKENS] = (403, {})
        clock[0] = NOW + timedelta(minutes=6)
        with pytest.raises(AccountsError) as caught:
            await subject.sign_in("mona", VERIFIER, CALLBACK)
    assert str(caught.value) == "GitHub refused the App's token. Check the App on GitHub."
    person = await Person.objects.aget()
    assert (person.allowed, person.session_until) == (True, NOW + timedelta(hours=12))
    assert not await AuditEvent.objects.filter(action="access_lost").aexists()


# ---------------------------------------------------------------- a kept token GitHub refuses


async def test_signing_in_with_a_kept_token_after_an_uninstall_ends_everyones_access(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member")
        )
        del fake.installations[77]
        fake.revoke_installation_tokens()
        clock[0] = NOW + timedelta(minutes=1)  # the kept token is still in date
        with pytest.raises(AccountsError) as caught:
            await subject.sign_in("mona", VERIFIER, CALLBACK)
    assert str(caught.value) == GONE
    async for person in Person.objects.all():
        assert (person.allowed, person.session_until, person.reason) == (False, None, GONE)
    assert (await Instance.objects.aget()).installation_id is None


async def test_signing_in_with_a_kept_token_after_a_suspension_ends_everyones_access(
    tmp_path: Path,
) -> None:
    # GitHub refuses a suspended installation's token with a 403, which says nothing of why.
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member")
        )
        fake.installations[77]["suspended_at"] = "2026-12-08T10:48:00Z"
        fake.fail[f"/orgs/{OWNER}/memberships/mona"] = (403, {})
        clock[0] = NOW + timedelta(minutes=1)  # the kept token is still in date
        with pytest.raises(AccountsError) as caught:
            await subject.sign_in("mona", VERIFIER, CALLBACK)
    assert str(caught.value) == SUSPENDED
    async for person in Person.objects.all():
        assert (person.allowed, person.session_until, person.reason) == (False, None, SUSPENDED)
    assert await AuditEvent.objects.filter(action="access_lost").acount() == 2
    assert (await Instance.objects.aget()).installation_id == 77


async def test_a_refused_access_check_at_sign_in_is_logged_with_its_status(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with github_fake() as fake:
        subject = await installed(fake, tmp_path)
        fake.users["one"] = (1001, "mona")
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        fake.fail["/installation/repositories"] = (403, {})
        with caplog.at_level(logging.WARNING), pytest.raises(AccountsError):
            await subject.sign_in("one", VERIFIER, CALLBACK)
    assert "GitHub refused the access check at sign-in (status 403)" in caplog.text


async def test_signing_in_with_a_kept_token_github_refuses_asks_for_a_new_one(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        fake.revoke_installation_tokens()
        clock[0] = NOW + timedelta(minutes=1)
        before = token_requests(fake)
        result = await subject.sign_in("mona", VERIFIER, CALLBACK)
        assert token_requests(fake) == before + 1
    assert result["allowed"] is True


async def test_a_check_with_a_kept_token_github_refuses_asks_for_a_new_one(
    tmp_path: Path,
) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        fake.revoke_installation_tokens()
        clock[0] = NOW + timedelta(minutes=1)
        before = token_requests(fake)
        await subject.check_open_sessions()
        assert token_requests(fake) == before + 1
    person = await Person.objects.aget()
    assert (person.allowed, person.checked_at) == (True, clock[0])


# ---------------------------------------------------------------- agent tokens


async def token_for(
    person_id: int, name: str = "ci-checks", expires_at: datetime | None = None
) -> AgentToken:
    digest = f"{person_id:032x}{sum(name.encode()):032x}"
    return await AgentToken.objects.acreate(
        person_id=person_id,
        name=name,
        digest=digest,
        scope="runs",
        allowance_usd=5,
        made_at=NOW,
        expires_at=expires_at,
    )


async def tokens_of(person_id: int) -> list[str]:
    return [t.name async for t in AgentToken.objects.filter(person_id=person_id).order_by("id")]


async def revocations() -> list[tuple[int | None, str, str]]:
    found = AuditEvent.objects.filter(action="token_revoked").order_by("id")
    return [(e.person_id, e.login, e.detail) async for e in found]


async def test_the_check_asks_about_a_token_holder_without_a_session(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        await Person.objects.filter(github_id=1001).aupdate(session_until=None)
        await token_for(1001)
        fake.permissions[(REPOS[1], "mona")] = "read"
        fake.requests.clear()
        clock[0] = NOW + timedelta(hours=1)
        await subject.check_open_sessions()
        assert asked_about(fake, "mona") != []
    mona = await Person.objects.aget(github_id=1001)
    assert (mona.allowed, mona.checked_at, mona.session_until) == (True, clock[0], None)
    assert {r.repository async for r in Readable.objects.filter(person=mona)} == set(REPOS)
    assert await tokens_of(1001) == ["ci-checks"]


async def test_the_check_skips_people_with_neither(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake,
            tmp_path,
            (1001, "mona", "member"),
            (2002, "hubot", "member"),
            (3003, "lisa", "member"),
        )
        await Person.objects.filter(github_id__in=[1001, 2002]).aupdate(session_until=None)
        await token_for(2002, expires_at=NOW + timedelta(minutes=30))
        fake.requests.clear()
        clock[0] = NOW + timedelta(hours=1)
        await subject.check_open_sessions()
        assert asked_about(fake, "mona") == []
        assert asked_about(fake, "hubot") == []
        assert asked_about(fake, "lisa") != []
    for github_id in (1001, 2002):
        assert (await Person.objects.aget(github_id=github_id)).checked_at == NOW


async def test_a_refusal_revokes_the_holders_tokens(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member")
        )
        await Person.objects.filter(github_id=1001).aupdate(session_until=None)
        await token_for(1001, "ci-checks")
        await token_for(1001, "nightly", expires_at=NOW + timedelta(days=30))
        await token_for(2002, "kept")
        del fake.members[(OWNER, "mona")]
        clock[0] = NOW + timedelta(hours=1)
        await subject.check_open_sessions()
    mona = await Person.objects.aget(github_id=1001)
    assert mona.allowed is False
    assert await tokens_of(1001) == []
    assert await tokens_of(2002) == ["kept"]
    assert (await events())[-3:] == ["access_lost", "token_revoked", "token_revoked"]
    assert await revocations() == [
        (1001, "mona", "ci-checks, when access ended"),
        (1001, "mona", "nightly, when access ended"),
    ]


async def test_a_refused_sign_in_revokes_tokens(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        await token_for(1001)
        del fake.members[(OWNER, "mona")]
        clock[0] = NOW + timedelta(minutes=20)
        fake.users["again"] = (1001, "mona")
        assert (await subject.sign_in("again", VERIFIER, CALLBACK))["allowed"] is False
    assert await tokens_of(1001) == []
    assert (await events())[-2:] == ["sign_in_refused", "token_revoked"]
    assert await revocations() == [(1001, "mona", "ci-checks, when access ended")]


async def test_revoking_the_apps_authorisation_revokes_tokens(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, _ = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member")
        )
        await token_for(1001)
        await token_for(2002, "kept")
        assert await subject.revoke(1001) is True
    assert await tokens_of(1001) == []
    assert await tokens_of(2002) == ["kept"]
    assert (await events())[-2:] == ["access_lost", "token_revoked"]


async def test_the_apps_removal_revokes_every_token(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "admin")
        )
        await Person.objects.filter(github_id=2002).aupdate(session_until=None)
        await token_for(1001)
        await token_for(2002)
        fake.fail[TOKENS] = (404, {})
        clock[0] = NOW + timedelta(minutes=6)
        await subject.check_open_sessions()
    assert not await AgentToken.objects.aexists()
    async for person in Person.objects.all():
        assert (person.allowed, person.reason) == (False, GONE)
    assert sorted(await revocations()) == [
        (1001, "mona", "ci-checks, when access ended"),
        (2002, "hubot", "ci-checks, when access ended"),
    ]


async def test_a_check_cannot_restore_a_token_holder_revoked_after_it_read_the_list(
    tmp_path: Path,
) -> None:
    real = accounts_module._to_check
    with github_fake() as fake:
        subject, clock = await members_signed_in(fake, tmp_path, (1001, "mona", "member"))
        await Person.objects.filter(github_id=1001).aupdate(session_until=None)
        await token_for(1001)
        clock[0] = NOW + timedelta(hours=1)

        def read_then_revoke(now: datetime) -> list[tuple[int, str]]:
            people = real(now)
            accounts_module._revoke(1001, clock[0])
            return people

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(accounts_module, "_to_check", read_then_revoke)
            await subject.check_open_sessions()
        assert asked_about(fake, "mona") != []
    mona = await Person.objects.aget(github_id=1001)
    assert mona.allowed is False
    assert not await Readable.objects.filter(person=mona).aexists()
    assert await AuditEvent.objects.filter(action="access_lost").acount() == 1
    assert await tokens_of(1001) == []


# ---------------------------------------------------------------- OAuth callers

LAPSED = Verdict(False, False, "mona is not a member of Negroni-Venture-Studios.", ())


async def an_oauth_user(
    person_id: int = 1001, login: str = "mona", used_days_ago: int = 29
) -> Person:
    """An allowed person with no session and no token, whose only claim on the check is that
    an OAuth client used their access `used_days_ago` days before NOW."""
    return await Person.objects.acreate(
        github_id=person_id,
        login=login,
        allowed=True,
        checked_at=NOW - timedelta(days=40),
        oauth_used_at=NOW - timedelta(days=used_days_ago),
    )


async def test_the_check_covers_people_who_used_oauth_in_the_last_30_days() -> None:
    await an_oauth_user(1001, "mona", used_days_ago=29)
    await an_oauth_user(2002, "hubot", used_days_ago=31)
    assert await sync_to_async(accounts_module._to_check)(NOW) == [(1001, "mona")]


async def test_a_check_saves_the_verdict_of_an_oauth_user() -> None:
    await an_oauth_user(1001, "mona", used_days_ago=29)
    await an_oauth_user(2002, "hubot", used_days_ago=31)
    await sync_to_async(accounts_module._save_check)(1001, "mona", LAPSED, NOW)
    await sync_to_async(accounts_module._save_check)(2002, "hubot", LAPSED, NOW)
    assert (await Person.objects.aget(github_id=1001)).allowed is False
    assert (await Person.objects.aget(github_id=2002)).allowed is True


def _by_a_check(person_id: int) -> None:
    accounts_module._save_check(person_id, "mona", LAPSED, NOW)


def _by_a_revocation(person_id: int) -> None:
    accounts_module._revoke(person_id, NOW)


def _by_the_apps_removal(person_id: int) -> None:
    _end_access(InstallationGone("gone", deleted=False), NOW, None)


def _by_a_sign_in(person_id: int) -> None:
    accounts_module._save_sign_in(person_id, "mona", LAPSED, NOW)


@pytest.mark.parametrize(
    "refuse",
    [_by_a_check, _by_a_revocation, _by_the_apps_removal, _by_a_sign_in],
    ids=["a check", "a revocation", "the App's removal", "a sign-in"],
)
async def test_each_refusal_voids_earlier_oauth_tokens(refuse: Callable[[int], None]) -> None:
    await an_oauth_user(1001, "mona", used_days_ago=2)
    await sync_to_async(refuse)(1001)
    mona = await Person.objects.aget(github_id=1001)
    assert mona.allowed is False
    assert mona.oauth_void_before == NOW
    assert mona.oauth_used_at is None


async def test_a_token_minted_between_a_checks_start_and_its_save_is_void() -> None:
    await an_oauth_user(1001, "mona", used_days_ago=2)
    saved = NOW + timedelta(minutes=2)
    await sync_to_async(accounts_module._save_check)(1001, "mona", LAPSED, NOW, saved)
    assert (await Person.objects.aget(github_id=1001)).oauth_void_before == saved


async def test_a_refusal_then_an_allowed_sign_in_leaves_oauth_void_before_set() -> None:
    await an_oauth_user(1001, "mona", used_days_ago=2)
    await sync_to_async(accounts_module._save_sign_in)(1001, "mona", LAPSED, NOW)
    back = Verdict(True, False, "", ())
    await sync_to_async(accounts_module._save_sign_in)(1001, "mona", back, NOW + timedelta(hours=1))
    mona = await Person.objects.aget(github_id=1001)
    assert (mona.allowed, mona.oauth_void_before) == (True, NOW)


async def test_oauth_person_records_use_at_most_once_a_minute(tmp_path: Path) -> None:
    await Person.objects.acreate(github_id=1001, login="mona", allowed=True, checked_at=NOW)
    clock = [NOW]
    with github_fake() as fake:
        subject = Accounts(client_for(fake), tmp_path / "keys", clock=lambda: clock[0])
        await subject.oauth_person(1001)
        clock[0] = NOW + timedelta(seconds=30)
        await subject.oauth_person(1001)
        assert (await Person.objects.aget(github_id=1001)).oauth_used_at == NOW
        clock[0] = NOW + timedelta(seconds=61)
        await subject.oauth_person(1001)
    assert (await Person.objects.aget(github_id=1001)).oauth_used_at == NOW + timedelta(seconds=61)


async def test_oauth_person_records_no_use_for_a_refused_person(tmp_path: Path) -> None:
    await Person.objects.acreate(github_id=1001, login="mona", allowed=False, checked_at=NOW)
    with github_fake() as fake:
        answer = await accounts(fake, tmp_path).oauth_person(1001)
    assert answer["allowed"] is False
    assert (await Person.objects.aget(github_id=1001)).oauth_used_at is None


async def test_oauth_person_answers_void_before(tmp_path: Path) -> None:
    await Person.objects.acreate(github_id=1001, login="mona", allowed=True, checked_at=NOW)
    await Person.objects.acreate(
        github_id=2002,
        login="hubot",
        allowed=True,
        checked_at=NOW,
        oauth_void_before=NOW - timedelta(hours=3),
    )
    with github_fake() as fake:
        subject = accounts(fake, tmp_path)
        assert (await subject.oauth_person(1001))["void_before"] is None
        answer = await subject.oauth_person(2002)
        assert answer["void_before"] == (NOW - timedelta(hours=3)).isoformat()
        assert answer["login"] == "hubot"
        assert answer == {**await subject.person(2002), "void_before": answer["void_before"]}
        with pytest.raises(AccountsError, match=r"^There is no person 5\.$"):
            await subject.oauth_person(5)
