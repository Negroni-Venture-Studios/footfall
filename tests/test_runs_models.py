"""The run database: its models, its settings, and what deleting a run takes with it."""

from datetime import UTC, datetime

import pytest
from django.core.management import call_command
from django.db import connection

from footfall.runs.models import Charge, Finding, FindingGroup, Run, RunPersona, Step

pytestmark = pytest.mark.usefixtures("database")

RUN_ID = "r_abcdefghijklmnopqrstuvwxyz"


def _run(**options: object) -> Run:
    return Run.objects.create(
        id=RUN_ID,
        mode="full",
        app_name="shop",
        source="/work/shop",
        brief="Buy a mug.",
        model="a-model",
        persona_ids=["low-vision", "edge-cases"],
        cost_ceiling_usd=3,
        **options,
    )


def test_a_new_run_is_queued_with_its_personas() -> None:
    run = _run()
    RunPersona.objects.create(run=run, persona="low-vision", device="phone")
    RunPersona.objects.create(run=run, persona="edge-cases", device="laptop")
    assert run.state == "queued"
    assert run.merge_status == "not run"
    assert [p.persona for p in run.personas.order_by("persona")] == ["edge-cases", "low-vision"]


def test_the_database_is_in_wal_mode() -> None:
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA journal_mode")
        assert cursor.fetchone() == ("wal",)
        cursor.execute("PRAGMA foreign_keys")
        assert cursor.fetchone() == (1,)


def test_the_migrations_match_the_models() -> None:
    call_command("makemigrations", "--check", "--dry-run")


def test_deleting_a_run_deletes_everything_it_holds() -> None:
    run = _run()
    persona = RunPersona.objects.create(run=run, persona="low-vision", device="phone")
    Step.objects.create(
        persona=persona,
        number=1,
        tool="click",
        input={},
        path_before="/",
        path_after="/",
        screenshot_before="a.png",
    )
    group = FindingGroup.objects.create(run=run, title="Pay fails", kind="bug", severity="major")
    Finding.objects.create(
        run=run,
        source="low-vision",
        device="phone",
        title="Pay fails",
        severity="major",
        page="/pay",
        steps=[],
        expected="",
        actual="",
        screenshots=[],
        group=group,
        order=0,
    )
    Charge.objects.create(
        run=run,
        spender="low-vision",
        model="a-model",
        usd=1,
        input_tokens=1,
        output_tokens=1,
        cache_read_tokens=0,
        cache_write_tokens=0,
        at=datetime.now(UTC),
    )
    run.delete()
    for model in (Run, RunPersona, Step, FindingGroup, Finding, Charge):
        assert model.objects.count() == 0
