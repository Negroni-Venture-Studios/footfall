"""The audit log: entries are written once, kept for a year, and only then pruned."""

from datetime import timedelta

import pytest
from django.db import IntegrityError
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
