"""What Settings holds, and how each value resolves.

A value comes from Settings if an admin has set it there, else from its `FOOTFALL_` setting if
the environment has one, else from its default. `resolve` does that without touching the
database; `load` and `change` are the two that do, and are synchronous, for `sync_to_async`.
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import cache
from typing import Final, Literal

from django.db import transaction

from footfall import audit, db, spend  # noqa: F401  # configures Django before the models import
from footfall.hosts import HostError, validate_host_name
from footfall.orchestrator.settings import MOST_RETENTION_DAYS, Limits, dollars, whole_number
from footfall.personas import load_devices, load_personas
from footfall.runner.spec import MAX_PERSONAS
from footfall.runs.models import AuditEvent, Instance, InstanceSettings
from footfall.spend import MOST_DOLLARS, is_cost_ceiling
from footfall.tester.model import DEFAULT_MODEL, REQUESTABLE, ModelSpecError, model_from_spec

NAMES: Final = (
    "model",
    "personas_per_run",
    "personas_at_once",
    "queued_runs",
    "run_ceiling_usd",
    "day_ceiling_usd",
    "default_allowance_usd",
    "allowance_cap_usd",
    "team",
    "retention_days",
    "default_personas",
    "max_actions",
    "allowed_clients",
)
# The `FOOTFALL_` setting of each value that has one.
ENVIRONMENT: Final[Mapping[str, str]] = {
    "personas_per_run": "FOOTFALL_MAX_PERSONAS_PER_RUN",
    "personas_at_once": "FOOTFALL_MAX_PERSONAS_AT_ONCE",
    "queued_runs": "FOOTFALL_MAX_QUEUED_RUNS",
    "run_ceiling_usd": "FOOTFALL_RUN_COST_CEILING_USD",
    "day_ceiling_usd": "FOOTFALL_DAILY_SPEND_USD",
    "retention_days": "FOOTFALL_RETENTION_DAYS",
}
PERSON_DAY_CEILING_USD: Final = Decimal("25")
DEFAULT_ALLOWANCE_USD: Final = Decimal("5.00")
# What the orchestrator says to anyone but an admin who asks for a Settings operation.
NOT_AN_ADMIN: Final = "Only an admin can do that."
DEFAULT_ACTIONS: Final = 30
MOST_ACTIONS: Final = 200
ALLOWED_CLIENTS_MOST: Final = 20

type Source = Literal["settings", "environment", "default"]

# What the page and the audit log call each value.
LABELS: Final[Mapping[str, str]] = {
    "model": "Default model",
    "personas_per_run": "Personas in a run",
    "personas_at_once": "Personas running at once",
    "queued_runs": "Runs waiting in the queue",
    "max_actions": "Actions for each persona",
    "default_personas": "Default personas",
    "run_ceiling_usd": "Cost ceiling for a run",
    "day_ceiling_usd": "Daily ceiling for this instance",
    "default_allowance_usd": "Default allowance",
    "allowance_cap_usd": "Highest allowance",
    "team": "Team that may sign in",
    "retention_days": "Days runs are kept",
    "allowed_clients": "Allowed clients",
}
_AMOUNTS: Final = (
    "run_ceiling_usd",
    "day_ceiling_usd",
    "default_allowance_usd",
    "allowance_cap_usd",
)

_CENT: Final = Decimal("0.01")
_MOST_DOLLARS_STORED: Final = Decimal("99999999.99")  # what ten digits with two decimals hold
_SLUG: Final = re.compile(r"[a-z0-9][a-z0-9-]{0,99}")
_ACTIONS: Final = re.compile(r"[0-9]{1,3}")


class SettingsRefused(Exception):
    """A change Settings cannot take. The message is for the admin, on the page."""


@dataclass(frozen=True)
class Effective:
    """Each value as it stands, and where it came from."""

    model: str
    personas_per_run: int
    personas_at_once: int
    queued_runs: int
    run_ceiling_usd: Decimal
    day_ceiling_usd: Decimal
    default_allowance_usd: Decimal
    allowance_cap_usd: Decimal
    team: str
    retention_days: int
    default_personas: tuple[str, ...]
    max_actions: int
    allowed_clients: tuple[str, ...]
    sources: Mapping[str, Source]

    def limits(self) -> Limits:
        return Limits(
            personas_per_run=self.personas_per_run,
            personas_at_once=self.personas_at_once,
            queued_runs=self.queued_runs,
            day_ceiling_usd=float(self.day_ceiling_usd),
            retention_days=self.retention_days,
            run_ceiling_usd=self.run_ceiling_usd,
            from_environment=frozenset(
                name for name, source in self.sources.items() if source == "environment"
            ),
        )


@cache
def _every_persona() -> tuple[str, ...]:
    return tuple(load_personas(load_devices()))


def resolve(row: InstanceSettings | None, team: str, base: Limits) -> Effective:
    """The effective values: from `row` where it sets one, else from `base`, which holds the
    environment's or the default for each limit. `team` is `Instance.team`."""
    defaults: dict[str, object] = {
        "model": DEFAULT_MODEL,
        "personas_per_run": base.personas_per_run,
        "personas_at_once": base.personas_at_once,
        "queued_runs": base.queued_runs,
        "run_ceiling_usd": base.run_ceiling_usd,
        "day_ceiling_usd": Decimal(str(base.day_ceiling_usd)),
        "default_allowance_usd": DEFAULT_ALLOWANCE_USD,
        "allowance_cap_usd": base.run_ceiling_usd,
        "team": "",
        "retention_days": base.retention_days,
        "default_personas": _every_persona(),
        "max_actions": DEFAULT_ACTIONS,
        "allowed_clients": (),
    }
    values: dict[str, object] = {}
    sources: dict[str, Source] = {}
    for name in NAMES:
        stored = team or None if name == "team" else getattr(row, name, None)
        if stored is not None:
            values[name] = (
                tuple(stored) if name in ("default_personas", "allowed_clients") else stored
            )
            sources[name] = "settings"
        else:
            values[name] = (
                values["run_ceiling_usd"] if name == "allowance_cap_usd" else defaults[name]
            )
            sources[name] = "environment" if name in base.from_environment else "default"
    return Effective(sources=sources, **values)  # type: ignore[arg-type]


def _refuse(name: str, reason: str) -> SettingsRefused:
    return SettingsRefused(f"{LABELS[name]} {reason}")


def _day_ceiling(text: str) -> Decimal | None:
    """Dollars to the cent, any amount above 0 the column holds, or None for text that is not."""
    amount = dollars(text)
    cents = Decimal(text).quantize(_CENT, rounding=ROUND_HALF_UP) if amount is not None else None
    if cents is None or cents <= 0 or cents > _MOST_DOLLARS_STORED:
        return None
    return cents


def _dollars(name: str, text: str, *, run_ceiling: bool) -> Decimal:
    """Dollars to the cent. The run's ceiling has the range `is_cost_ceiling` allows and no
    more than two decimal places; the day's ceiling is any amount above 0 the column holds."""
    if run_ceiling:
        amount = dollars(text)
        if amount is None or not is_cost_ceiling(amount):
            raise _refuse(
                name,
                f"must be dollars from 0.01 to {MOST_DOLLARS}, with at most two decimal places, "
                f"not {text!r}.",
            )
        return Decimal(text).quantize(_CENT)
    cents = _day_ceiling(text)
    if cents is None:
        raise _refuse(name, f"must be a number of dollars above 0, such as 50, not {text!r}.")
    return cents


def person_ceiling(text: str) -> Decimal | None:
    """A person's ceiling for a day from the form's text: None for blank text, which clears
    it, else an amount held to the rule of the day's ceiling, or `SettingsRefused`."""
    text = text.strip()
    if not text:
        return None
    cents = _day_ceiling(text)
    if cents is None:
        raise SettingsRefused(
            f"A person's daily ceiling must be a number of dollars above 0, such as 25, "
            f"not {text!r}."
        )
    return cents


def parse(
    name: str, text: str, *, persona_ids: Collection[str], organisation: bool
) -> object | None:
    """The value for `name` from the form's text: None for blank text, which clears it, else
    a value of the type `Effective` holds, or `SettingsRefused`. A value is held to the rule
    of its `FOOTFALL_` setting where it has one."""
    text = text.strip()
    if not text:
        return None
    match name:
        case "personas_per_run" | "personas_at_once" | "queued_runs" | "retention_days":
            most = MOST_RETENTION_DAYS if name == "retention_days" else 999999999
            count = whole_number(text)
            if count is None or count > most:
                raise _refuse(name, f"must be a whole number from 1 to {most}, not {text!r}.")
            if name == "personas_per_run" and count > MAX_PERSONAS:
                raise _refuse(
                    name, f"must be at most {MAX_PERSONAS}, the most the browsers are sized for."
                )
            return count
        case "max_actions":
            actions = int(text) if _ACTIONS.fullmatch(text) else 0
            if not 1 <= actions <= MOST_ACTIONS:
                raise _refuse(
                    name, f"must be a whole number from 1 to {MOST_ACTIONS}, not {text!r}."
                )
            return actions
        case "run_ceiling_usd":
            return _dollars(name, text, run_ceiling=True)
        case "day_ceiling_usd":
            return _dollars(name, text, run_ceiling=False)
        case "default_allowance_usd" | "allowance_cap_usd":
            amount = spend.allowance_of(text, Decimal(MOST_DOLLARS))
            if amount is None:
                raise _refuse(
                    name,
                    f"must be dollars from 0 to {MOST_DOLLARS}, with at most two decimal "
                    f"places, not {text!r}.",
                )
            return amount
        case "model":
            if text.startswith("fake:"):
                raise _refuse(name, "must be a Claude model, not a script.")
            try:
                model_from_spec(text)
            except ModelSpecError as error:
                raise _refuse(
                    name, f"must be one of {', '.join(REQUESTABLE)}, not {text!r}."
                ) from error
            return text
        case "team":
            if not organisation:
                raise SettingsRefused("Only an organisation's instance has a team.")
            if not _SLUG.fullmatch(text):
                raise _refuse(
                    name,
                    "must be the slug of a GitHub team: lower case letters, digits, and "
                    "hyphens, at most 100 characters.",
                )
            return text
        case "allowed_clients":
            return _hosts(name, text) or None
        case "default_personas":
            ids = [one.strip() for one in text.split(",")]
            for one in ids:
                if one not in persona_ids:
                    raise _refuse(name, f"holds {one!r}, which is not a persona.")
            for one in ids:
                if ids.count(one) > 1:
                    raise _refuse(name, f"lists {one!r} twice.")
            return ids
    raise KeyError(name)


def _hosts(name: str, text: str) -> list[str]:
    """The host names in `text`, one on each line or separated by commas, each in the form
    `validate_host_name` gives, or `SettingsRefused`."""
    hosts: list[str] = []
    for piece in text.replace(",", " ").split():
        try:
            host = validate_host_name(piece)
        except HostError as error:
            raise _refuse(name, f"holds {piece!r}, which is not a host name.") from error
        if host in hosts:
            raise _refuse(name, f"lists {host!r} twice.")
        hosts.append(host)
    if len(hosts) > ALLOWED_CLIENTS_MOST:
        raise _refuse(name, f"must list at most {ALLOWED_CLIENTS_MOST} hosts.")
    return hosts


def _check_together(found: Effective) -> None:
    """Refuse values that cannot hold together, naming both."""
    if found.personas_per_run > found.personas_at_once:
        raise SettingsRefused(
            f"Personas in a run ({found.personas_per_run}) must not be above personas running "
            f"at once ({found.personas_at_once}), or a full-size run would wait for ever."
        )
    if (
        found.sources["default_personas"] == "settings"
        and len(found.default_personas) > found.personas_per_run
    ):
        raise SettingsRefused(
            f"The default personas ({len(found.default_personas)}) must not be more than "
            f"personas in a run ({found.personas_per_run})."
        )


def _row() -> tuple[InstanceSettings | None, str, bool]:
    row = InstanceSettings.objects.filter(pk=1).first()
    instance = Instance.objects.filter(pk=1).first()
    if instance is None:
        return row, "", False
    return row, instance.team, instance.organisation


def load(base: Limits) -> Effective:
    """The effective values, from the database. `base` is `load_limits(environ)`."""
    row, team, _ = _row()
    return resolve(row, team, base)


def allowed_clients() -> tuple[str, ...]:
    """The hosts Settings lists as allowed to connect clients now, or none, which allows any.
    Synchronous, for `sync_to_async`."""
    stored = InstanceSettings.objects.filter(pk=1).values_list("allowed_clients", flat=True).first()
    return tuple(stored or ())


def _show(name: str, value: object) -> str:
    match value:
        case Decimal() if name in _AMOUNTS:
            return f"${value:.2f}"
        case Decimal():
            return format(value.normalize(), "f")
        case tuple() | list():
            return ", ".join(value)
        case "":
            return "none"
    return str(value)


def change(
    by: int, login: str, texts: Mapping[str, str], base: Limits, *, now: datetime
) -> list[str]:
    """Apply the form's `texts`, a text for each name it carries: a value sets it, blank text
    clears it. Everything is checked first, and nothing is saved if anything is refused. One
    audit entry is made for each value that changes, in the name of the admin `by`, `login`.
    Returns the names changed."""
    with transaction.atomic():
        row, team, organisation = _row()
        before = resolve(row, team, base)
        persona_ids = _every_persona()
        stored = row or InstanceSettings(id=1)
        wanted: dict[str, object | None] = {}
        for name, text in texts.items():
            if name not in NAMES:
                raise KeyError(name)
            wanted[name] = parse(name, text, persona_ids=persona_ids, organisation=organisation)

        changed: list[str] = []
        new_team = team
        for name in NAMES:
            if name not in wanted:
                continue
            value = wanted[name]
            if name == "team":
                if (value or "") != team:
                    changed.append(name)
                    new_team = str(value or "")
                continue
            if value != getattr(stored, name):
                changed.append(name)
                setattr(stored, name, value)

        after = resolve(stored, new_team, base)
        _check_together(after)
        if not changed:
            return []

        if any(name != "team" for name in changed):
            stored.save()
        if "team" in changed:
            Instance.objects.filter(pk=1).update(team=new_team)
        for name in changed:
            audit.record(
                AuditEvent.Action.SETTING_CHANGED,
                at=now,
                person_id=by,
                login=login,
                detail=_detail(name, before, after),
            )
        return changed


def _list_change(before: tuple[str, ...], after: tuple[str, ...]) -> str:
    added = [one for one in after if one not in before]
    removed = [one for one in before if one not in after]
    parts = [
        f"{word} {', '.join(ids)}" for word, ids in (("added", added), ("removed", removed)) if ids
    ]
    return "; ".join(parts) or "reordered"


def _describe(name: str, before: Effective, after: Effective) -> str:
    new = getattr(after, name)
    if name == "default_personas" and (
        set(new) == set(_every_persona()) or after.sources[name] == "default"
    ):
        return "back to every persona"
    match after.sources[name]:
        case "settings" if name == "default_personas":
            return _list_change(before.default_personas, after.default_personas)
        case "settings" if name == "allowed_clients":
            return _list_change(before.allowed_clients, after.allowed_clients)
        case "default" if name == "allowed_clients":
            return "back to any client"
        case "settings":
            return f"{_show(name, getattr(before, name))} to {_show(name, new)}"
        case "environment":
            return f"back to {_show(name, new)} from {ENVIRONMENT[name]}"
        case "default":
            return f"back to the default, {_show(name, new)}"


def _detail(name: str, before: Effective, after: Effective) -> str:
    """The audit entry's detail, never past the log's limit: a value too long to fit is cut
    with an ellipsis, as a last resort."""
    detail = f"{LABELS[name]}: {_describe(name, before, after)}"
    if len(detail) > audit.DETAIL_MOST:
        return detail[: audit.DETAIL_MOST - 3] + "..."
    return detail
