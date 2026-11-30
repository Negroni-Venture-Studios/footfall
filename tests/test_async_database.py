"""The `async_database` fixture: the async ORM reads each test's own run database."""

from pathlib import Path

import pytest
from django.db import connection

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
