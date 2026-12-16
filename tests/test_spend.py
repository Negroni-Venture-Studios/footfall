"""The run's spend and the day's: the ceilings every model call is held to."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from footfall.spend import (
    MOST_DOLLARS,
    DaySpend,
    ModelCharge,
    RunSpend,
    allowance_of,
    is_cost_ceiling,
)
from footfall.tester.pricing import Usage

DAY = "the day's spend ceiling of $5.00"
PERSON = "this person's daily ceiling of $2.00"
USAGE = Usage(
    input_tokens=1200, output_tokens=310, cache_creation_input_tokens=0, cache_read_input_tokens=0
)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


NOON = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def test_the_day_stops_every_run_that_shares_it() -> None:
    day = DaySpend(5.0, 4.5, clock=Clock(NOON))
    run_a = RunSpend(12.0, day=day)
    run_b = RunSpend(12.0, day=day)
    run_a.add("largest-text", 0.3, "claude-sonnet-5-5", USAGE)
    assert not run_a.reached()
    run_b.add("low-vision", 0.3, "claude-sonnet-5-5", USAGE)
    assert run_a.reached()
    assert run_b.reached()
    assert DAY in run_a.reason
    assert DAY in run_b.reason


def test_the_day_starts_again_at_midnight_utc() -> None:
    clock = Clock(datetime(2026, 11, 27, 23, 59, 59, tzinfo=UTC))
    day = DaySpend(5.0, 5.0, clock=clock)
    assert day.reached()
    clock.now = datetime(2026, 11, 28, 0, 0, 1, tzinfo=UTC)
    assert not day.reached()
    day.add(1.25)
    clock.now += timedelta(hours=1)
    assert not day.reached()
    day.add(3.75)
    assert day.reached()


def test_each_charge_is_recorded_with_its_model_and_usage() -> None:
    charges: list[ModelCharge] = []
    at = datetime(2026, 11, 27, 9, 30, tzinfo=UTC)
    spend = RunSpend(12.0, run_id="run-41", record=charges.append, clock=lambda: at)
    spend.add("largest-text", 0.07, "claude-sonnet-5-5", USAGE)
    assert charges == [ModelCharge("run-41", "largest-text", "claude-sonnet-5-5", 0.07, USAGE, at)]
    assert spend.spent_by("largest-text") == pytest.approx(0.07)


def test_the_run_reason_names_the_run_ceiling() -> None:
    spend = RunSpend(0.5)
    assert not spend.reached()
    spend.add("largest-text", 0.6, "claude-sonnet-5-5", USAGE)
    assert spend.reached()
    assert spend.reason == (
        "the run's cost ceiling of $0.50 was reached before the tester called finish"
    )


def test_the_run_ceiling_is_named_when_both_are_reached() -> None:
    day = DaySpend(5.0, 4.9, clock=Clock(NOON))
    spend = RunSpend(0.5, day=day)
    spend.add("largest-text", 0.6, "claude-sonnet-5-5", USAGE)
    assert "the run's cost ceiling of $0.50" in spend.reason


@pytest.mark.parametrize("ceiling", [0.0, -1.0, float("nan"), float("inf"), True])
def test_the_days_ceiling_must_be_a_positive_amount(ceiling: object) -> None:
    with pytest.raises(ValueError, match="cost ceiling"):
        DaySpend(ceiling, 0.0, clock=Clock(NOON))  # type: ignore[arg-type]


@pytest.mark.parametrize("spent", [-0.01, float("nan"), float("inf")])
def test_the_days_starting_spend_must_be_a_finite_amount_not_below_zero(spent: float) -> None:
    with pytest.raises(ValueError, match="spend"):
        DaySpend(5.0, spent, clock=Clock(NOON))


def test_a_day_that_has_spent_exactly_its_ceiling_is_reached() -> None:
    assert DaySpend(5.0, 5.0, clock=Clock(NOON)).reached()
    assert not DaySpend(5.0, 4.99, clock=Clock(NOON)).reached()


def test_the_day_starts_again_at_exactly_midnight_utc() -> None:
    clock = Clock(datetime(2026, 11, 27, 23, 59, 59, 999999, tzinfo=UTC))
    day = DaySpend(5.0, 5.0, clock=clock)
    assert day.reached()
    clock.now = datetime(2026, 11, 28, 0, 0, 0, tzinfo=UTC)
    assert not day.reached()
    assert day.spent_usd == 0.0


def test_the_run_reason_names_the_run_ceiling_when_neither_is_reached() -> None:
    day = DaySpend(5.0, 1.0, clock=Clock(NOON))
    spend = RunSpend(0.5, day=day)
    assert not spend.reached()
    assert "the run's cost ceiling of $0.50" in spend.reason


def test_the_run_reason_names_the_day_only_when_the_day_alone_is_reached() -> None:
    day = DaySpend(5.0, 5.0, clock=Clock(NOON))
    assert DAY in RunSpend(12.0, day=day).reason


def test_the_day_refuses_a_clock_that_gives_a_naive_time() -> None:
    with pytest.raises(ValueError, match="UTC-aware"):
        DaySpend(5.0, 0.0, clock=lambda: datetime(2026, 11, 27, 12, 0))
    clock = Clock(NOON)
    day = DaySpend(5.0, 0.0, clock=clock)
    clock.now = datetime(2026, 11, 28, 12, 0)
    with pytest.raises(ValueError, match="UTC-aware"):
        day.reached()


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        (0.01, True),
        (12, True),
        (7.5, True),
        (1000, True),
        (0, False),
        (-3, False),
        (1000.01, False),
        (12.345, False),
        (float("nan"), False),
        (float("inf"), False),
        (True, False),
        ("12", False),
        (None, False),
    ],
)
def test_a_cost_ceiling_is_dollars_from_a_cent_to_the_most_with_two_decimals(
    value: object, ok: bool
) -> None:
    assert is_cost_ceiling(value) is ok
    assert MOST_DOLLARS == 1000


def person_spend(ceiling: float, spent: float) -> DaySpend:
    return DaySpend(ceiling, spent, clock=Clock(NOON), name="this person's daily ceiling")


def test_a_person_stops_at_their_own_daily_ceiling() -> None:
    person = person_spend(2.0, 1.5)
    run = RunSpend(12.0, day=DaySpend(100.0, 0.0, clock=Clock(NOON)), person=person)
    run.add("low-vision", 0.25, "claude-sonnet-5-5", USAGE)
    assert not run.reached()
    run.add("low-vision", 0.25, "claude-sonnet-5-5", USAGE)
    assert run.reached()
    assert PERSON in run.reason
    assert run.reason.endswith("was reached before the tester called finish")
    assert person.spent_usd == 2.0


def test_the_reason_names_the_runs_own_ceiling_then_the_persons_then_the_days() -> None:
    day = DaySpend(5.0, 5.0, clock=Clock(NOON))
    person = person_spend(2.0, 2.0)
    assert PERSON in RunSpend(12.0, day=day, person=person).reason
    assert DAY in RunSpend(12.0, day=day, person=person_spend(2.0, 1.0)).reason
    own = RunSpend(0.5, day=day, person=person)
    own.add("low-vision", 0.5, "claude-sonnet-5-5", USAGE)
    assert own.reason.startswith("the run's cost ceiling of $0.50")


def test_a_person_without_a_ceiling_reached_does_not_stop_the_run() -> None:
    run = RunSpend(12.0, person=person_spend(25.0, 24.0))
    run.add("low-vision", 0.5, "claude-sonnet-5-5", USAGE)
    assert not run.reached()


def test_a_ceiling_must_have_a_name() -> None:
    with pytest.raises(ValueError, match="name"):
        DaySpend(2.0, 0.0, name="")


def test_allowance_of_reads_dollars_from_0_to_the_most() -> None:
    most = Decimal("7.50")
    assert allowance_of("0", most) == Decimal("0.00")
    assert allowance_of("3.25", most) == Decimal("3.25")
    assert allowance_of("7.5", most) == Decimal("7.50")
    for text in ("7.51", "-1", "1.234", "1e3", "abc", ""):
        assert allowance_of(text, most) is None
