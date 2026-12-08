"""The audit log: entries are written once, kept for a year, and only then pruned."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection
from django.utils import timezone

from footfall.audit import KEEP, prune, record
from footfall.runs.models import AuditEvent, Instance

pytestmark = pytest.mark.usefixtures("database")


def test_an_audit_entry_cannot_be_changed() -> None:
    record(AuditEvent.Action.SIGNED_IN, at=timezone.now(), person_id=583231, login="octocat")
    with pytest.raises(IntegrityError, match="append-only"):
        AuditEvent.objects.update(detail="edited")


def test_an_audit_entry_younger_than_a_year_cannot_be_deleted() -> None:
    record(AuditEvent.Action.SIGNED_IN, at=timezone.now() - timedelta(days=364))
    with pytest.raises(IntegrityError, match="for a year"):
        AuditEvent.objects.all().delete()


def test_the_prune_deletes_only_entries_older_than_a_year() -> None:
    now = timezone.now()
    record(AuditEvent.Action.SIGNED_IN, at=now - timedelta(days=367), login="old")
    record(AuditEvent.Action.SIGNED_IN, at=now - timedelta(days=200), login="kept")
    assert prune(now) == 1
    assert list(AuditEvent.objects.values_list("login", flat=True)) == ["kept"]


def test_the_prune_keeps_an_entry_inside_the_margin_day() -> None:
    now = timezone.now()
    record(AuditEvent.Action.SIGNED_IN, at=now - KEEP + timedelta(hours=1), login="margin")
    assert prune(now) == 0
    assert AuditEvent.objects.count() == 1


def test_a_long_detail_is_cut_to_200_characters() -> None:
    record(AuditEvent.Action.SIGN_IN_REFUSED, at=timezone.now(), detail="x" * 500 + "END")
    assert AuditEvent.objects.get().detail == "x" * 200


def test_there_is_at_most_one_instance() -> None:
    now = timezone.now()
    options = {
        "app_id": 7,
        "slug": "footfall-test",
        "client_id": "Iv1.abc",
        "owner_id": 583231,
        "owner_login": "octocat",
        "organisation": False,
        "created_at": now,
    }
    Instance(id=1, **options).save()
    with pytest.raises(IntegrityError):
        Instance(id=2, **options).save()


def test_an_entry_between_365_and_366_days_old_survives_the_prune_and_can_be_deleted() -> None:
    now = timezone.now()
    record(AuditEvent.Action.SIGNED_IN, at=now - timedelta(days=365.5), login="margin")
    assert prune(now) == 0
    AuditEvent.objects.all().delete()
    assert AuditEvent.objects.count() == 0


def _triggers() -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        return {name for (name,) in cursor.fetchall()}


def test_both_triggers_exist_after_every_migration() -> None:
    # A later migration that rebuilds the table drops them; this test then fails.
    assert {"runs_auditevent_append_only", "runs_auditevent_kept_a_year"} <= _triggers()


def test_migrating_back_to_0002_drops_both_triggers() -> None:
    record(AuditEvent.Action.SIGNED_IN, at=timezone.now(), login="before")
    call_command("migrate", "runs", "0002", verbosity=0, interactive=False)
    assert not {"runs_auditevent_append_only", "runs_auditevent_kept_a_year"} & _triggers()
    AuditEvent.objects.update(detail="edited")
    assert AuditEvent.objects.get().detail == "edited"
