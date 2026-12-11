"""The orchestrator's limits, from the environment.

Each is read once at start and refused if it cannot be used, naming the variable, as phase 1's
settings are. A limit set but empty is an error too: a limit is never the default in silence.
"""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final

from footfall.runner.spec import MAX_PERSONAS
from footfall.spend import is_cost_ceiling

# A hundred years: far past any use, and well inside what a date can hold.
MOST_RETENTION_DAYS: Final = 36500
_WHOLE: Final = re.compile(r"[0-9]{1,9}")
# Dollars as digits, with an optional fraction. Agent tokens read their allowances with it too.
DOLLARS: Final = re.compile(r"[0-9]+(\.[0-9]+)?")


class LimitsError(ValueError):
    """A limit in the environment that Footfall cannot use."""


def whole_number(text: str) -> int | None:
    """The count in `text`, or None unless it is a whole number from 1 to 999999999."""
    if not _WHOLE.fullmatch(text) or int(text) < 1:
        return None
    return int(text)


def dollars(text: str) -> float | None:
    """The amount in `text`, or None unless it is a finite number of dollars above 0."""
    amount = float(text) if DOLLARS.fullmatch(text) else math.nan
    return amount if math.isfinite(amount) and amount > 0 else None


@dataclass(frozen=True)
class Limits:
    personas_per_run: int
    personas_at_once: int
    queued_runs: int
    day_ceiling_usd: float
    retention_days: int
    run_ceiling_usd: Decimal = Decimal("12")
    # The names of the limits above that the environment set, as `Settings` names them.
    from_environment: frozenset[str] = field(default_factory=frozenset)


def load_limits(environ: Mapping[str, str]) -> Limits:
    """The limits, with their defaults. Raises `LimitsError`, a `ValueError`, naming the variable
    and its value for one that is not a whole number of at least 1 (the counts and the days to
    keep a run), not a finite number of dollars above 0 (the day's ceiling), or a run's persona
    limit above the number that may run at once, which would leave a full-size run waiting
    for ever."""

    given: set[str] = set()

    def whole(attribute: str, name: str, default: int, most: int = 999999999) -> int:
        value = environ[name] if name in environ else str(default)
        count = whole_number(value)
        if count is None or count > most:
            raise LimitsError(f"{name} must be a whole number from 1 to {most}, not {value!r}")
        if name in environ:
            given.add(attribute)
        return count

    name = "FOOTFALL_DAILY_SPEND_USD"
    text = environ.get(name, "50")
    ceiling = dollars(text)
    if ceiling is None:
        raise LimitsError(f"{name} must be a number of dollars above 0, such as 50, not {text!r}")
    if name in environ:
        given.add("day_ceiling_usd")

    name = "FOOTFALL_RUN_COST_CEILING_USD"
    text = environ.get(name, "12")
    run_ceiling = dollars(text)
    if run_ceiling is None or not is_cost_ceiling(run_ceiling):
        raise LimitsError(
            f"{name} must be dollars from 0.01 to 1000, with at most two decimal places, "
            f"such as 12, not {text!r}"
        )
    if name in environ:
        given.add("run_ceiling_usd")

    limits = Limits(
        personas_per_run=whole("personas_per_run", "FOOTFALL_MAX_PERSONAS_PER_RUN", 12),
        personas_at_once=whole("personas_at_once", "FOOTFALL_MAX_PERSONAS_AT_ONCE", 12),
        queued_runs=whole("queued_runs", "FOOTFALL_MAX_QUEUED_RUNS", 20),
        day_ceiling_usd=ceiling,
        retention_days=whole("retention_days", "FOOTFALL_RETENTION_DAYS", 14, MOST_RETENTION_DAYS),
        run_ceiling_usd=Decimal(text).quantize(Decimal("0.01")),
        from_environment=frozenset(given),
    )
    if limits.personas_per_run > MAX_PERSONAS:
        raise LimitsError(
            f"FOOTFALL_MAX_PERSONAS_PER_RUN must be at most {MAX_PERSONAS}, the most the "
            f"browsers are sized for, not {str(limits.personas_per_run)!r}"
        )
    if limits.personas_per_run > limits.personas_at_once:
        raise LimitsError(
            f"FOOTFALL_MAX_PERSONAS_PER_RUN ({limits.personas_per_run}) must not be above "
            f"FOOTFALL_MAX_PERSONAS_AT_ONCE ({limits.personas_at_once})"
        )
    return limits
