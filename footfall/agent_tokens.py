"""Agent tokens in the run database: the orchestrator's half of the Tokens page and of the
endpoint that accepts the tokens.

The web process makes a token's value and sends only its SHA-256 digest. Nothing here sees a
value. Nothing here logs a digest. Each function is synchronous, for `sync_to_async`, and
runs in its caller's transaction. A refusal raises `TokenRefused` with the message the page
shows.

A token with no repositories of its own reaches every repository its person can read. A token
limited to some reaches only those of them its person can still read, which may be none. It
never falls back to every repository. Names are compared without regard to case, as GitHub
compares them.
"""

import re
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final

from django.db.models import Q

from footfall import audit, db  # noqa: F401  # db configures Django before the models import
from footfall.orchestrator.settings import DOLLARS
from footfall.runs.models import AgentToken, AgentTokenRepository, AuditEvent, Person, Readable

__all__ = [
    "DEFAULT_ALLOWANCE",
    "EXPIRIES",
    "NAME_PATTERN",
    "SCOPES",
    "TokenRefused",
    "drop_expired",
    "holds_token",
    "listing",
    "look_up",
    "make",
    "revoke",
    "revoke_all",
]

DEFAULT_ALLOWANCE: Final = Decimal("5.00")
NAME_PATTERN: Final = re.compile(r"[A-Za-z0-9._-]{1,64}")
SCOPES: Final = ("runs", "read")
EXPIRIES: Final = {"30": 30, "90": 90, "365": 365, "never": None}
_CENT: Final = Decimal("0.01")
_USE_EVERY: Final = timedelta(minutes=1)  # the most often a lookup records a token's use
_WHAT: Final = {"runs": "start and read runs", "read": "read runs"}
_BAD_NAME: Final = "A token's name must be 1 to 64 letters, digits, dots, hyphens, and underscores."
_NOT_THERE: Final = "There is no such token."
_NOT_VALID: Final = "That token is not valid."


class TokenRefused(Exception):
    """A token Footfall will not make, revoke, or accept, with the reason as its message."""


def _unexpired(now: datetime) -> Q:
    return Q(expires_at__isnull=True) | Q(expires_at__gt=now)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _usd(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


def _readable(person: Person) -> dict[str, str]:
    """The repositories the person can read, by their lower-cased names."""
    names = Readable.objects.filter(person=person).values_list("repository", flat=True)
    return {name.lower(): name for name in names}


def listing(person: Person, now: datetime) -> list[dict[str, object]]:
    """The person's unexpired tokens, newest first. Each shows the repositories it was made
    with, including any the person cannot read today. The token reaches none of those
    because look_up checks the person's access on every use."""
    tokens = (
        AgentToken.objects.filter(person=person)
        .filter(_unexpired(now))
        .prefetch_related("repositories")
        .order_by("-made_at", "-id")
    )
    return [
        {
            "id": token.id,
            "name": token.name,
            "scope": token.scope,
            "repositories": sorted(one.repository for one in token.repositories.all()),
            "allowance_usd": _usd(token.allowance_usd),
            "expires_at": _iso(token.expires_at),
            "last_used_at": _iso(token.last_used_at),
        }
        for token in tokens
    ]


def _cents(amount: Decimal) -> bool:
    """Whether the amount has at most two decimal places as written."""
    exponent = amount.as_tuple().exponent
    return isinstance(exponent, int) and exponent >= -2


def _allowance(text: str, cap: Decimal) -> Decimal:
    """Dollars from 0 to `cap` with at most two decimal places, or the default for blank text,
    or the cap when that is lower."""
    text = text.strip()
    if not text:
        return min(DEFAULT_ALLOWANCE, cap)
    amount = Decimal(text) if DOLLARS.fullmatch(text) else None
    # Neither check rounds. No amount can overflow the context's 28 digits before the cap
    # refuses it.
    if amount is None or not _cents(amount) or amount > cap:
        raise TokenRefused(
            f"The allowance must be dollars from 0 to {cap:.2f}, with at most two decimal "
            f"places, not {text!r}."
        )
    return amount.quantize(_CENT)


def make(
    person: Person,
    *,
    name: str,
    scope: str,
    repositories: list[str],
    expires: str,
    allowance: str,
    digest: str,
    cap: Decimal,
    now: datetime,
) -> int:
    """Make a token from the form's values and return its id. `cap` is the most its allowance
    may be. Raises `TokenRefused`, and makes nothing, for a value it cannot take."""
    if not NAME_PATTERN.fullmatch(name):
        raise TokenRefused(_BAD_NAME)
    # An expired token is hidden from the list but kept until the hourly sweep. Deleting it
    # here frees its name.
    AgentToken.objects.filter(person=person, name=name, expires_at__lte=now).delete()
    if AgentToken.objects.filter(person=person, name=name).exists():
        raise TokenRefused(f"You already have a token called {name}.")
    if scope not in SCOPES:
        raise TokenRefused("Choose what the token can do.")
    if expires not in EXPIRIES:
        raise TokenRefused("Choose when the token expires.")
    readable = _readable(person)
    for repository in repositories:
        if repository.lower() not in readable:
            raise TokenRefused(f"You cannot read {repository} on GitHub.")
    days = EXPIRIES[expires]
    token = AgentToken.objects.create(
        person=person,
        name=name,
        digest=digest,
        scope=scope,
        allowance_usd=_allowance(allowance, cap) if scope == "runs" else None,
        made_at=now,
        expires_at=None if days is None else now + timedelta(days=days),
    )
    chosen = {readable[repository.lower()] for repository in repositories}
    AgentTokenRepository.objects.bulk_create(
        AgentTokenRepository(token=token, repository=repository) for repository in sorted(chosen)
    )
    audit.record(
        AuditEvent.Action.TOKEN_MADE,
        at=now,
        person_id=person.github_id,
        login=person.login,
        detail=f"{name}, {_WHAT[scope]}",
    )
    return token.id


def revoke(person: Person, token_id: int, now: datetime) -> None:
    """Delete one of the person's own tokens. Another person's is refused as one that does not
    exist."""
    token = AgentToken.objects.filter(person=person, id=token_id).first()
    if token is None:
        raise TokenRefused(_NOT_THERE)
    token.delete()
    audit.record(
        AuditEvent.Action.TOKEN_REVOKED,
        at=now,
        person_id=person.github_id,
        login=person.login,
        detail=token.name,
    )


def revoke_all(person_id: int, login: str, now: datetime) -> int:
    """Delete every token the person holds, when their access ends, and return how many."""
    tokens = list(AgentToken.objects.filter(person_id=person_id).order_by("id"))
    for token in tokens:
        audit.record(
            AuditEvent.Action.TOKEN_REVOKED,
            at=now,
            person_id=person_id,
            login=login,
            detail=f"{token.name}, when access ended",
        )
    AgentToken.objects.filter(id__in=[token.id for token in tokens]).delete()
    return len(tokens)


def look_up(digest: str, now: datetime) -> dict[str, object]:
    """The person behind a token's digest, its name, its scope, the repositories it reaches, and its
    allowance. An unknown digest, an expired token, and a person who is not allowed get the
    same refusal. A caller then learns nothing about whose token it held. The use is
    recorded at most once a minute."""
    token = (
        AgentToken.objects.select_related("person")
        .filter(_unexpired(now), digest=digest, person__allowed=True)
        .first()
    )
    if token is None:
        raise TokenRefused(_NOT_VALID)
    readable = _readable(token.person)
    listed = [one.repository.lower() for one in token.repositories.all()]
    if listed:
        reached = [readable[name] for name in listed if name in readable]
    else:
        reached = list(readable.values())
    if token.last_used_at is None or now - token.last_used_at > _USE_EVERY:
        AgentToken.objects.filter(id=token.id).update(last_used_at=now)
    return {
        "person": token.person.github_id,
        "login": token.person.login,
        "name": token.name,
        "scope": token.scope,
        "limited": bool(listed),
        "repositories": sorted(reached),
        "allowance_usd": _usd(token.allowance_usd),
    }


def holds_token(person_id: int, now: datetime) -> bool:
    """Whether the person holds an unexpired token."""
    return AgentToken.objects.filter(_unexpired(now), person_id=person_id).exists()


def drop_expired(now: datetime) -> int:
    """Delete the tokens past their expiry, with nothing in the audit log, and give their count."""
    _, deleted = AgentToken.objects.filter(expires_at__lte=now).delete()
    return deleted.get(AgentToken._meta.label, 0)
