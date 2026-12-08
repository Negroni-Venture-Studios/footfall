"""Creating and installing the GitHub App in the orchestrator."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from footfall import accounts as accounts_module
from footfall.accounts import APP_KEY, CLIENT_SECRET, Accounts, AccountsError
from footfall.keyfiles import read_key, write_key
from footfall.runs.models import AuditEvent, Instance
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
    row = await Instance.objects.aget()
    assert (row.app_id, row.owner_id, row.created_at) == (4242, 9001, NOW)
    event = await AuditEvent.objects.aget()
    assert (event.action, event.detail) == ("app_created", f"footfall-test, owned by {OWNER}")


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
    for secret in ("c0de", "s3cret-client", "PRIVATE KEY"):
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
        ({"app": 999}, "That installation is of another GitHub App."),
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

    monkeypatch.setattr(accounts_module.audit, "record", refuse)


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
        with pytest.raises(AccountsError, match="cannot use the GitHub App's key files"):
            await accounts(fake, tmp_path).create_app("c0de")
    assert await Instance.objects.acount() == 0
    assert await AuditEvent.objects.acount() == 0
    text = caplog.text + "".join(f"{r.exc_text} {r.exc_info}" for r in caplog.records)
    assert "key files could not be written" in text
    for secret in ("c0de", "s3cret-client", "PRIVATE KEY"):
        assert secret not in text


async def test_a_key_file_that_cannot_be_read_is_the_same_message_and_no_secret(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        installation(fake)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        write_key(tmp_path / "keys", APP_KEY, "not a key")
        with pytest.raises(AccountsError, match="cannot use the GitHub App's key files"):
            await subject.install(77)
    text = caplog.text + "".join(f"{r.exc_text} {r.exc_info}" for r in caplog.records)
    assert "not a key" not in text
    assert "PRIVATE KEY" not in text


async def test_a_token_github_refuses_is_a_message_for_the_person(tmp_path: Path) -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        installation(fake)
        subject = accounts(fake, tmp_path)
        await subject.create_app("c0de")
        await subject.install(77)
        fake.fail["/app/installations/77/access_tokens"] = (403, {})
        with pytest.raises(AccountsError, match="refused the App's token"):
            await subject.installation_token()
