"""What model calls have cost: one run's spend, and the day's across every run.

A run holds itself to its own cost ceiling. The service holds every run it makes to a
second, the day's, which is shared and starts again at midnight UTC. Every persona of a
run shares one `RunSpend`, and every `RunSpend` of the service shares one `DaySpend`, all on
one event loop, so neither takes a lock. Each charge is handed to `record` as it is made, so
that the service can keep it.
"""

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Final

from footfall.tester.pricing import Usage

__all__ = [
    "MOST_DOLLARS",
    "DaySpend",
    "ModelCharge",
    "RunSpend",
    "allowance_of",
    "is_amount",
    "is_cost_ceiling",
]

MOST_DOLLARS: Final = 1000  # far beyond the default personas' worst case, $12


def is_amount(value: object) -> bool:
    """Whether the value is a finite, positive number, and not a bool."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return math.isfinite(value) and value > 0


def is_cost_ceiling(value: object) -> bool:
    """Whether the value is a run's cost ceiling: dollars from 0.01 to `MOST_DOLLARS`, with at
    most two decimal places. The command line and the orchestrator both ask this."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return is_amount(value) and value <= MOST_DOLLARS and round(value, 2) == value


_DOLLARS_TEXT: Final = re.compile(r"[0-9]+(\.[0-9]{1,2})?")


def allowance_of(text: str, most: Decimal) -> Decimal | None:
    """The amount in `text` to the cent, when it is dollars from 0 to `most` with at most two
    decimal places, else None. Nothing is rounded."""
    if not _DOLLARS_TEXT.fullmatch(text):
        return None
    amount = Decimal(text)
    if amount > most:
        return None
    return amount.quantize(Decimal("0.01"))


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class ModelCharge:
    """What one model call cost, and what it used."""

    run_id: str
    spender: str
    model: str
    usd: float
    usage: Usage
    at: datetime


class DaySpend:
    """What every run of the service has spent today, against the day's cost ceiling. A person's
    day is one too, named in its reasons by `name`: their runs share it.

    The starting amount belongs to the UTC date of the clock when this is made. The first
    use on a later UTC date starts the total again from nothing.
    """

    def __init__(
        self,
        ceiling_usd: float,
        spent_usd: float,
        *,
        name: str = "the day's spend ceiling",
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if not is_amount(ceiling_usd):
            raise ValueError("the day's cost ceiling must be a finite, positive number of dollars")
        if not name:
            raise ValueError("the ceiling's name, which its reasons begin with, cannot be empty")
        if (
            isinstance(spent_usd, bool)
            or not isinstance(spent_usd, int | float)
            or not math.isfinite(spent_usd)
            or spent_usd < 0
        ):
            raise ValueError(
                "the day's spend so far must be a finite number of dollars, not below zero"
            )
        self.ceiling_usd = float(ceiling_usd)
        self.name = name
        self._clock = clock
        self._day = self._today()
        self._spent = float(spent_usd)

    def _today(self) -> date:
        now = self._clock()
        if now.utcoffset() is None:
            raise ValueError("the day's clock must give UTC-aware times, not naive ones")
        return now.astimezone(UTC).date()

    def _roll(self) -> None:
        today = self._today()
        if today != self._day:
            self._day = today
            self._spent = 0.0

    def add(self, usd: float) -> None:
        self._roll()
        self._spent += usd

    @property
    def spent_usd(self) -> float:
        self._roll()
        return self._spent

    def reached(self) -> bool:
        return self.spent_usd >= self.ceiling_usd

    @property
    def reason(self) -> str:
        return f"{self.name} of ${self.ceiling_usd:.2f} was reached before the tester called finish"

    @property
    def reason_before_start(self) -> str:
        return f"{self.name} of ${self.ceiling_usd:.2f} had been reached before the run started"


class RunSpend:
    """What a whole run has spent on model calls, by persona, against the run's cost ceiling.

    Every persona of a run shares one, on one event loop. Each adds what each of its model
    calls cost, and asks before each turn whether the ceiling has been reached. When the run
    is given the service's `DaySpend`, and the `DaySpend` of the person who started it, each
    charge counts against both ceilings too, and any one reached ends the run. When more than
    one is, the reason names the run's own, then the person's, then the day's.
    """

    def __init__(
        self,
        ceiling_usd: float,
        *,
        run_id: str = "",
        day: DaySpend | None = None,
        person: DaySpend | None = None,
        record: Callable[[ModelCharge], None] | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if not is_amount(ceiling_usd):
            raise ValueError("a run's cost ceiling must be a finite, positive number of dollars")
        self.ceiling_usd = float(ceiling_usd)
        self.run_id = run_id
        self._day = day
        self._person = person
        self._record = record
        self._clock = clock
        self._spent: dict[str, float] = {}

    def add(self, spender: str, usd: float, model: str, usage: Usage) -> None:
        self._spent[spender] = self._spent.get(spender, 0.0) + usd
        if self._day is not None:
            self._day.add(usd)
        if self._person is not None:
            self._person.add(usd)
        if self._record is not None:
            self._record(ModelCharge(self.run_id, spender, model, usd, usage, self._clock()))

    def spent_by(self, spender: str) -> float:
        return self._spent.get(spender, 0.0)

    @property
    def spent_usd(self) -> float:
        return sum(self._spent.values())

    def _others(self) -> list[DaySpend]:
        return [spend for spend in (self._person, self._day) if spend is not None]

    def reached(self) -> bool:
        return self.spent_usd >= self.ceiling_usd or any(s.reached() for s in self._others())

    @property
    def reason(self) -> str:
        if self.spent_usd < self.ceiling_usd:
            for spend in self._others():
                if spend.reached():
                    return spend.reason
        return (
            f"the run's cost ceiling of ${self.ceiling_usd:.2f} was reached before the "
            "tester called finish"
        )
