"""Approving an OAuth client, in the run database: the orchestrator's half of the consent page.

The web process asks before it issues a code. The orchestrator checks what the person chose
as it checks a new agent token, records the approval in the audit log, and answers what it
accepted, which the web process keeps as the approval. Nothing here sees a token, a code, or a
verifier. The function is synchronous, for `sync_to_async`, and runs in its caller's
transaction.
"""

from datetime import datetime
from decimal import Decimal

from footfall import audit, db  # noqa: F401  # db configures Django before the models import
from footfall.agent_tokens import SCOPES, WHAT, TokenRefused, allowance_from, readable_by
from footfall.runs.models import AuditEvent, Person

__all__ = ["approve", "revoke"]


def revoke(person: Person, *, client: str, returns_to: str, now: datetime) -> None:
    """Record that `person` revoked an OAuth client. The web process deletes its tokens, codes,
    and approval after this returns, so an entry may stand for a revocation the web database
    then failed to make."""
    audit.record(
        AuditEvent.Action.CLIENT_REVOKED,
        at=now,
        person_id=person.github_id,
        login=person.login,
        detail=f"{client}, returning to {returns_to}",
    )


def approve(
    person: Person,
    *,
    client: str,
    returns_to: str,
    scope: str,
    repositories: list[str],
    allowance: str,
    cap: Decimal,
    default: Decimal,
    now: datetime,
) -> dict[str, object]:
    """Check what `person` chose for `client`, record the approval, and answer what was
    accepted: the scope, the repositories as GitHub spells them (none for every repository the
    person can read), and the allowance in dollars, which a read approval does not have.
    `cap` is the most the allowance may be, and `default` is what a blank one takes. Raises
    `TokenRefused`, and records nothing, for a value it cannot take."""
    if scope not in SCOPES:
        raise TokenRefused("Choose what the client can do.")
    readable = readable_by(person)
    for repository in repositories:
        if repository.lower() not in readable:
            raise TokenRefused(f"You cannot read {repository} on GitHub.")
    amount = allowance_from(allowance, cap, default) if scope == "runs" else None
    audit.record(
        AuditEvent.Action.CLIENT_APPROVED,
        at=now,
        person_id=person.github_id,
        login=person.login,
        detail=f"{client}, returning to {returns_to}, {WHAT[scope]}",
    )
    return {
        "scope": scope,
        "repositories": sorted({readable[name.lower()] for name in repositories}),
        "allowance": None if amount is None else f"{amount:.2f}",
    }
