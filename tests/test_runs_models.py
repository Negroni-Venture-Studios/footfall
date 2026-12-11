"""The run database: its models, its settings, and what deleting a run takes with it."""

import re
from datetime import UTC, datetime

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction

from footfall.runs.models import (
    RUN_ID_PATTERN,
    AgentToken,
    AgentTokenRepository,
    Charge,
    Finding,
    FindingGroup,
    Person,
    Run,
    RunPersona,
    Step,
    new_run_id,
)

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
        cursor.execute("PRAGMA synchronous")
        assert cursor.fetchone() == (1,)  # NORMAL
        cursor.execute("PRAGMA busy_timeout")
        assert cursor.fetchone() == (5000,)


def test_a_run_has_no_hosts_until_they_are_saved() -> None:
    run = _run()
    assert Run.objects.get(id=run.id).hosts is None
    hosts = {"reached": ["api.example.com"], "refused": ["tracker.example.org"], "more_refused": 3}
    Run.objects.filter(id=run.id).update(hosts=hosts)
    assert Run.objects.get(id=run.id).hosts == hosts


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


def test_a_run_id_is_r_and_26_base32_letters() -> None:
    ids = {new_run_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(re.fullmatch(r"r_[a-z2-7]{26}", i) for i in ids)
    made = Run.objects.create(
        mode="quick", app_name="a", source="/s", brief="b", model="m", cost_ceiling_usd=1
    )
    assert re.fullmatch(r"r_[a-z2-7]{26}", made.id)


def test_the_persona_ids_are_read_back_as_a_list() -> None:
    _run()
    assert Run.objects.get(id=RUN_ID).persona_ids == ["low-vision", "edge-cases"]
    with connection.cursor() as cursor:
        cursor.execute("SELECT personas FROM runs_run")
        assert cursor.fetchone() == ('["low-vision", "edge-cases"]',)


def test_a_persona_is_in_a_run_once() -> None:
    run = _run()
    RunPersona.objects.create(run=run, persona="low-vision", device="phone")
    with pytest.raises(IntegrityError), transaction.atomic():
        RunPersona.objects.create(run=run, persona="low-vision", device="laptop")


def test_a_step_number_is_in_a_persona_once() -> None:
    persona = RunPersona.objects.create(run=_run(), persona="low-vision", device="phone")
    fields = {"tool": "click", "input": {}, "path_before": "/", "path_after": "/"}
    Step.objects.create(persona=persona, number=1, screenshot_before="a.png", **fields)
    with pytest.raises(IntegrityError), transaction.atomic():
        Step.objects.create(persona=persona, number=1, screenshot_before="b.png", **fields)


def test_the_run_id_pattern_matches_what_new_run_id_makes_and_nothing_else() -> None:
    assert all(RUN_ID_PATTERN.fullmatch(new_run_id()) for _ in range(50))
    assert RUN_ID_PATTERN.fullmatch(RUN_ID)
    for bad in ("", "r_abc", RUN_ID + "a", "R_" + RUN_ID[2:], "r_" + "1" * 26, RUN_ID + "\n"):
        assert not RUN_ID_PATTERN.fullmatch(bad)


def test_a_run_is_over_when_it_has_finished_failed_or_been_cancelled() -> None:
    assert set(Run.OVER) == {Run.State.FINISHED, Run.State.FAILED, Run.State.CANCELLED}
    assert not set(Run.OVER) & {Run.State.QUEUED, Run.State.RUNNING, Run.State.MERGING}


def _token(person: Person, name: str, digest: str) -> AgentToken:
    return AgentToken.objects.create(
        person=person,
        name=name,
        digest=digest,
        scope="runs",
        allowance_usd=5,
        made_at=datetime(2026, 12, 10, tzinfo=UTC),
    )


def _person(github_id: int, login: str) -> Person:
    checked = datetime(2026, 12, 10, tzinfo=UTC)
    return Person.objects.create(github_id=github_id, login=login, allowed=True, checked_at=checked)


def test_a_person_cannot_have_two_tokens_with_one_name() -> None:
    person = _person(583231, "octocat")
    _token(person, "ci-checks", "a" * 64)
    _token(_person(9919, "hubot"), "ci-checks", "c" * 64)
    with pytest.raises(IntegrityError), transaction.atomic():
        _token(person, "ci-checks", "b" * 64)


def test_two_tokens_cannot_share_a_digest() -> None:
    person = _person(583231, "octocat")
    _token(person, "ci-checks", "a" * 64)
    with pytest.raises(IntegrityError), transaction.atomic():
        _token(person, "nightly", "a" * 64)


def test_a_tokens_repositories_go_with_it() -> None:
    person = _person(583231, "octocat")
    token = _token(person, "ci-checks", "a" * 64)
    kept = _token(person, "nightly", "b" * 64)
    AgentTokenRepository.objects.create(token=token, repository="acme/shop")
    AgentTokenRepository.objects.create(token=token, repository="acme/blog")
    AgentTokenRepository.objects.create(token=kept, repository="acme/shop")
    with pytest.raises(IntegrityError), transaction.atomic():
        AgentTokenRepository.objects.create(token=token, repository="acme/shop")
    token.delete()
    assert list(AgentTokenRepository.objects.values_list("token__name", "repository")) == [
        ("nightly", "acme/shop")
    ]
    person.delete()
    assert not AgentToken.objects.exists()
    assert not AgentTokenRepository.objects.exists()
