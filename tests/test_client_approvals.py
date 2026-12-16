"""Approving an OAuth client: what the orchestrator checks and records when a person says yes."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from footfall.agent_tokens import TokenRefused
from footfall.client_approvals import approve, revoke
from footfall.runs.models import AuditEvent, Person, Readable

pytestmark = pytest.mark.usefixtures("database")

NOW = datetime(2026, 12, 16, 9, 30, tzinfo=UTC)
CAP = Decimal("7.50")
DEFAULT = Decimal("3.25")
OCTOCAT = 583231


def _person() -> Person:
    person = Person.objects.create(github_id=OCTOCAT, login="octocat", allowed=True, checked_at=NOW)
    for repository in ("acme/shop", "acme/api"):
        Readable.objects.create(person=person, repository=repository)
    return person


def _approve(person: Person, **options: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "client": "Claude",
        "returns_to": "claude.ai",
        "scope": "runs",
        "repositories": [],
        "allowance": "",
        "cap": CAP,
        "default": DEFAULT,
        "now": NOW,
    }
    fields.update(options)
    return approve(person, **fields)  # type: ignore[arg-type]


def _audit() -> list[tuple[str, int | None, str, str]]:
    return list(
        AuditEvent.objects.order_by("id").values_list("action", "person_id", "login", "detail")
    )


def test_an_approval_is_recorded_with_where_the_client_returns() -> None:
    answer = _approve(_person(), repositories=["ACME/shop"])
    assert answer == {"scope": "runs", "repositories": ["acme/shop"], "allowance": "3.25"}
    assert _audit() == [
        (
            "client_approved",
            OCTOCAT,
            "octocat",
            "Claude, returning to claude.ai, start and read runs",
        )
    ]


def test_a_read_approval_has_no_allowance() -> None:
    answer = _approve(_person(), scope="read", allowance="6.00")
    assert answer == {"scope": "read", "repositories": [], "allowance": None}
    assert _audit()[0][3] == "Claude, returning to claude.ai, read runs"


def test_an_approval_refuses_a_repository_the_person_cannot_read() -> None:
    with pytest.raises(TokenRefused) as refused:
        _approve(_person(), repositories=["acme/shop", "acme/secret"])
    assert str(refused.value) == "You cannot read acme/secret on GitHub."
    assert _audit() == []


def test_an_approval_refuses_an_allowance_above_the_cap() -> None:
    person = _person()
    with pytest.raises(TokenRefused) as refused:
        _approve(person, allowance="7.51")
    assert str(refused.value) == (
        "The allowance must be dollars from 0 to 7.50, with at most two decimal places, not '7.51'."
    )
    assert _audit() == []
    assert _approve(person, allowance="7.50")["allowance"] == "7.50"


def test_an_approval_refuses_an_unknown_scope() -> None:
    with pytest.raises(TokenRefused) as refused:
        _approve(_person(), scope="admin")
    assert str(refused.value) == "Choose what the client can do."
    assert _audit() == []


def test_a_revocation_names_the_client_and_where_it_returned() -> None:
    person = _person()
    revoke(person, client="Claude", returns_to="claude.ai", now=NOW)
    assert _audit() == [
        ("client_revoked", OCTOCAT, "octocat", "Claude, returning to claude.ai"),
    ]
