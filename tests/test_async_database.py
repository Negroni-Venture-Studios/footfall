"""How `footfall.db` opens each database, and the `async_database` fixture: the async ORM
reads each test's own run database."""

import os
import stat
from pathlib import Path

import pytest
from django.db import OperationalError, connection, connections

from footfall import db
from footfall.peers import SHARED_GID
from footfall.runs.models import Run


async def make_one_run() -> None:
    await Run.objects.acreate(
        mode="quick",
        app_name="shop",
        source="/work/shop",
        brief="Look around.",
        model="a-model",
        persona_ids=[],
        cost_ceiling_usd=1,
    )


# The two tests run one after the other. The async ORM keeps one connection in a thread of its
# own, which, without the fixture, stays on the database file of the first test that used it.
@pytest.mark.parametrize("which", ["first", "second"])
async def test_the_async_orm_reads_only_this_tests_database(
    which: str, async_database: Path
) -> None:
    assert await Run.objects.acount() == 0
    await make_one_run()
    assert await Run.objects.acount() == 1
    assert str(async_database).endswith("footfall.sqlite3")
    assert connection.settings_dict["NAME"] == str(async_database)


@pytest.mark.usefixtures("no_umask")
def test_the_run_database_is_the_orchestrators_alone(tmp_path: Path) -> None:
    database = tmp_path / "footfall.sqlite3"
    db.setup(database, "runs")
    files = list(tmp_path.glob("footfall.sqlite3*"))
    assert database in files
    for path in files:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.name
    connections.close_all()
    database.chmod(0o666)
    db.setup(database, "runs")  # a file that exists is set to 0600 too
    assert stat.S_IMODE(database.stat().st_mode) == 0o600


def test_the_run_database_keeps_its_group_in_the_shared_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process in group 10003 leaves the file's group as it was: the group is for the
    socket, not the database."""
    group = os.getegid()
    monkeypatch.setattr(os, "getgroups", lambda: [group, SHARED_GID])
    database = tmp_path / "footfall.sqlite3"
    database.touch()
    database.chmod(0o660)
    db.setup(database, "runs")
    assert database.stat().st_gid == group
    assert stat.S_IMODE(database.stat().st_mode) == 0o600


def test_the_run_database_keeps_a_group_it_was_given(tmp_path: Path) -> None:
    others = [g for g in os.getgroups() if g != os.getegid()]
    if not others:
        pytest.skip("the test process is in no group but its own")
    database = tmp_path / "footfall.sqlite3"
    database.touch()
    os.chown(database, -1, others[0])
    db.setup(database, "runs")
    assert database.stat().st_gid == others[0]


@pytest.mark.parametrize("target", ["a file", "nothing"])
def test_a_link_at_the_databases_path_is_refused(tmp_path: Path, target: str) -> None:
    elsewhere = tmp_path / "elsewhere.sqlite3"
    if target == "a file":
        elsewhere.touch()
        elsewhere.chmod(0o644)
    database = tmp_path / "footfall.sqlite3"
    database.symlink_to(elsewhere)
    with pytest.raises(OperationalError, match="unable to open the database file"):
        db.setup(database, "runs")
    if target == "a file":
        assert stat.S_IMODE(elsewhere.stat().st_mode) == 0o644
        assert elsewhere.stat().st_size == 0  # never migrated
    else:
        assert not elsewhere.exists()


def test_a_file_of_another_user_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "footfall.sqlite3"
    database.touch()
    database.chmod(0o640)
    someone_else = os.geteuid() + 7351
    monkeypatch.setattr(os, "geteuid", lambda: someone_else)
    with pytest.raises(OperationalError, match="belongs to another user"):
        db.setup(database, "runs")
    assert stat.S_IMODE(database.stat().st_mode) == 0o640
    assert database.stat().st_size == 0


def test_something_other_than_a_file_is_refused(tmp_path: Path) -> None:
    database = tmp_path / "footfall.sqlite3"
    os.mkfifo(database, 0o600)
    with pytest.raises(OperationalError, match="is not a regular file"):
        db.setup(database, "runs")
    assert stat.S_ISFIFO(database.lstat().st_mode)


def test_a_database_that_cannot_be_made_private_is_an_operational_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(descriptor: int, mode: int) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "fchmod", refuse)
    with pytest.raises(OperationalError, match="Operation not permitted"):
        db.setup(tmp_path / "footfall.sqlite3", "runs")


def test_the_run_database_has_the_runs_tables_and_no_others(database: Path) -> None:
    tables = set(connection.introspection.table_names())
    assert {"django_migrations", "runs_run", "runs_charge"} <= tables
    assert {name for name in tables if not name.startswith(("runs_", "django_"))} == set()
    assert "runs_setupcode" not in tables


def test_the_web_database_has_the_web_tables_and_no_others(web_database: Path) -> None:
    tables = set(connection.introspection.table_names())
    assert {
        "django_migrations",
        "web_setupcode",
        "people_person",
        "oauth2_provider_accesstoken",
    } <= tables
    assert {
        name
        for name in tables
        if not name.startswith(("web_", "django_", "auth_", "people_", "oauth2_provider_"))
    } == set()
    assert stat.S_IMODE(web_database.stat().st_mode) == 0o600
