"""The one-time code a deployer types on the first-run page to prove they hold the server.

`footfall setup-code`, in the web container, issues a code and keeps only its SHA-256 hash in
the web process's own database. The web process checks what was typed against it. The code
works once within 24 hours and stops working after ten wrong tries. Nothing here logs the
code or puts it in a message.
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta
from enum import Enum
from typing import Final

from django.db import transaction

from footfall.web.models import SetupCode

__all__ = ["ALPHABET", "LENGTH", "LIFETIME", "MOST_WRONG", "Outcome", "check", "issue"]

ALPHABET: Final = "23456789ABCDEFGHJKMNPQRSTVWXYZ"  # no 0, 1, I, L, O or U
LENGTH: Final = 12
LIFETIME: Final = timedelta(hours=24)
MOST_WRONG: Final = 10
_GROUP: Final = 4


class Outcome(Enum):
    ACCEPTED = "accepted"
    WRONG = "wrong"
    CLOSED = "closed"  # no code, a used or old one, or too many wrong tries


def _hash(characters: str) -> str:
    return hashlib.sha256(characters.encode()).hexdigest()


def issue(now: datetime) -> str:
    """Replace any earlier code with a new one, keep its hash, and return it in groups of
    four joined by hyphens."""
    characters = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    with transaction.atomic():
        SetupCode.objects.all().delete()
        SetupCode.objects.create(code_hash=_hash(characters), created_at=now)
    return "-".join(characters[i : i + _GROUP] for i in range(0, LENGTH, _GROUP))


def check(typed: str, now: datetime) -> Outcome:
    """Compare what was typed with the code. `now` must be timezone-aware. The database
    opens a transaction as a writer, so two tries at once cannot both read the same count
    of wrong tries."""
    cleaned = "".join(c for c in typed.upper() if not c.isspace() and c != "-")
    with transaction.atomic():
        row = SetupCode.objects.first()
        if (
            row is None
            or row.used_at is not None
            or now - row.created_at >= LIFETIME
            or row.wrong_tries >= MOST_WRONG
        ):
            return Outcome.CLOSED
        if hmac.compare_digest(_hash(cleaned), row.code_hash):
            row.used_at = now
            row.save(update_fields=["used_at"])
            return Outcome.ACCEPTED
        row.wrong_tries += 1
        row.save(update_fields=["wrong_tries"])
        return Outcome.WRONG
