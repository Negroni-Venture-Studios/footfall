"""When a run waits for approval, and the words for why it ended without one.

A full run is estimated at a dollar for each persona, which is each persona's cost ceiling. It
waits when its estimate is above the allowance of the token or client that started it, and lapses
a day after it was made if nobody approves it. Nothing here touches the database or the queue.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final

__all__ = [
    "DECLINED",
    "NOT_AWAITING",
    "NOT_YOURS_TO_APPROVE",
    "ON_ITS_PAGE",
    "PERSONA_ESTIMATE_USD",
    "UNAPPROVED",
    "WAITS",
    "estimate",
    "lapses_at",
    "waits",
]

PERSONA_ESTIMATE_USD: Final = Decimal("1.00")
WAITS: Final = timedelta(days=1)
# The reasons a run is cancelled without being approved. A page and a task say them.
DECLINED: Final = "the run was declined"
UNAPPROVED: Final = "nobody approved the run within a day"
# What the orchestrator tells someone who answers a run that is not theirs, or not waiting.
NOT_YOURS_TO_APPROVE: Final = "Only the person who started this run can approve or drop it."
NOT_AWAITING: Final = "This run is no longer waiting for approval."
# What a client is told when it answers a run that an agent token started.
ON_ITS_PAGE: Final = "A run started with an agent token is approved only on its page."


def estimate(mode: str, personas: int) -> Decimal:
    """What a run is expected to cost at most: a dollar for each persona of a full run, and
    nothing for a quick run, which uses no model."""
    return PERSONA_ESTIMATE_USD * personas if mode == "full" else Decimal("0")


def waits(mode: str, personas: int, allowance: Decimal | None) -> bool:
    """Whether a run's estimate is above its allowance. No allowance, as with a run from the
    Runs page or the command line, never waits."""
    return allowance is not None and estimate(mode, personas) > allowance


def lapses_at(created_at: datetime) -> datetime:
    """When a run made at `created_at` is cancelled if nobody has approved it."""
    return created_at + WAITS
