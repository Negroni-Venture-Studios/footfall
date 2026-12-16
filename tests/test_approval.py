"""What a run costs by estimate, when it waits for approval, and when the wait lapses."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from footfall.orchestrator.approval import (
    DECLINED,
    NOT_AWAITING,
    NOT_YOURS_TO_APPROVE,
    PERSONA_ESTIMATE_USD,
    UNAPPROVED,
    WAITS,
    estimate,
    lapses_at,
    waits,
)


def test_the_estimate_is_a_dollar_for_each_persona_of_a_full_run() -> None:
    assert Decimal("1.00") == PERSONA_ESTIMATE_USD
    assert estimate("full", 7) == Decimal("7.00")
    assert estimate("quick", 12) == Decimal("0")


def test_a_run_waits_only_above_its_allowance() -> None:
    assert not waits("full", 4, Decimal("4.00"))
    assert waits("full", 5, Decimal("4.00"))
    assert not waits("full", 9, None)
    assert not waits("quick", 12, Decimal("0"))


def test_a_run_lapses_a_day_after_it_was_made() -> None:
    made = datetime(2026, 12, 11, 15, 2, tzinfo=UTC)
    assert timedelta(days=1) == WAITS
    assert lapses_at(made) == datetime(2026, 12, 12, 15, 2, tzinfo=UTC)


def test_the_reasons_and_refusals_read_as_sentences() -> None:
    assert DECLINED == "the run was declined"
    assert UNAPPROVED == "nobody approved the run within a day"
    assert NOT_YOURS_TO_APPROVE == "Only the person who started this run can approve or drop it."
    assert NOT_AWAITING == "This run is no longer waiting for approval."
