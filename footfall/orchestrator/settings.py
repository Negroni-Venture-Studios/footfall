"""The orchestrator's limits, from the environment.

Each is read once at start and refused if it cannot be used, naming the variable, as phase 1's
settings are. A limit set but empty is an error too: a limit is never the default in silence.
"""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from footfall.runner.spec import MAX_PERSONAS

_WHOLE: Final = re.compile(r"[0-9]{1,9}")
_DOLLARS: Final = re.compile(r"[0-9]+(\.[0-9]+)?")


class LimitsError(ValueError):
    """A limit in the environment that Footfall cannot use."""


@dataclass(frozen=True)
class Limits:
    personas_per_run: int
    personas_at_once: int
    queued_runs: int
    day_ceiling_usd: float
    retention_days: int


def load_limits(environ: Mapping[str, str]) -> Limits:
    """The limits, with their defaults. Raises `LimitsError`, a `ValueError`, naming the variable
    and its value for one that is not a whole number of at least 1 (the counts and the days to
    keep a run), not a finite number of dollars above 0 (the day's ceiling), or a run's persona
    limit above the number that may run at once, which would leave a full-size run waiting
    for ever."""

    def whole(name: str, default: int) -> int:
        value = environ[name] if name in environ else str(default)
        if not _WHOLE.fullmatch(value) or int(value) < 1:
            raise LimitsError(f"{name} must be a whole number from 1 to 999999999, not {value!r}")
        return int(value)

    name = "FOOTFALL_DAILY_SPEND_USD"
    text = environ.get(name, "50")
    ceiling = float(text) if _DOLLARS.fullmatch(text) else math.nan
    if not math.isfinite(ceiling) or ceiling <= 0:
        raise LimitsError(f"{name} must be a number of dollars above 0, such as 50, not {text!r}")

    limits = Limits(
        personas_per_run=whole("FOOTFALL_MAX_PERSONAS_PER_RUN", 12),
        personas_at_once=whole("FOOTFALL_MAX_PERSONAS_AT_ONCE", 12),
        queued_runs=whole("FOOTFALL_MAX_QUEUED_RUNS", 20),
        day_ceiling_usd=ceiling,
        retention_days=whole("FOOTFALL_RETENTION_DAYS", 14),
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
