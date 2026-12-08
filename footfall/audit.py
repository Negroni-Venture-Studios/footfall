"""The audit log: who did what to this instance, kept for a year.

The database refuses to change an entry, or to delete one under a year old (see the migration
`0003_audit_log_append_only`). `prune` keeps a day's margin so it never meets that rule.
"""

from datetime import datetime, timedelta
from typing import Final

from footfall import db  # noqa: F401  # configures Django before the models import
from footfall.runs.models import AuditEvent

KEEP: Final = timedelta(days=366)
DETAIL_MOST: Final = 200


def record(
    action: AuditEvent.Action,
    *,
    at: datetime,
    person_id: int | None = None,
    login: str = "",
    detail: str = "",
) -> None:
    """Add an entry. A detail longer than 200 characters is cut."""
    AuditEvent.objects.create(
        at=at, action=action, person_id=person_id, login=login, detail=detail[:DETAIL_MOST]
    )


def prune(now: datetime) -> int:
    """Delete the entries older than `KEEP`. Returns how many."""
    deleted, _ = AuditEvent.objects.filter(at__lt=now - KEEP).delete()
    return deleted
