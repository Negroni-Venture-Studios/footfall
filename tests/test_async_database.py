"""The `async_database` fixture: the async ORM reads each test's own run database."""

import os
import stat
from pathlib import Path

import pytest
from django.db import connection

from footfall import db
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


def test_the_database_is_shared_with_the_group(tmp_path: Path) -> None:
    previous = os.umask(0o022)  # the old behaviour would make the file 0o644
    try:
        database = tmp_path / "footfall.sqlite3"
        db.setup(database)
        files = list(tmp_path.glob("footfall.sqlite3*"))
        assert database in files
        for path in files:
            assert stat.S_IMODE(path.stat().st_mode) == 0o660, path.name
        database.chmod(0o600)
        db.setup(database)  # a file that exists is set to 0660 too
        assert stat.S_IMODE(database.stat().st_mode) == 0o660
    finally:
        os.umask(previous)
