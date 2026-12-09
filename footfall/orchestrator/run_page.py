"""A run's page, as the orchestrator gives it to the web process.

`page_of` reads a run's testers, groups and findings from the run database, synchronously, for
`sync_to_async`; call it inside a transaction, so that what it reads is one snapshot, and read
the personas before opening it. Each tester is named by its persona's device, language, text
size and theme, as `describe` gives them. The findings' text is the testers' own, so the page
carries the note that it is their observations.
"""

from collections import Counter
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Final, get_args

from django.db.models import Max

from footfall import db  # noqa: F401  # configures Django before the models import
from footfall.orchestrator.records import when
from footfall.personas import Persona
from footfall.runs.models import Charge, Finding, FindingGroup, Person, Run, RunPersona, Step
from footfall.tester.report import OBSERVATIONS, Severity

__all__ = ["LANGUAGES", "describe", "page_of"]

# A name for each locale of the shipped personas. Any other is shown as its tag.
LANGUAGES: Final[Mapping[str, str]] = {
    "ar-EG": "Arabic",
    "de-DE": "German",
    "en-GB": "British English",
    "en-US": "American English",
    "es-ES": "Spanish",
    "fr-FR": "French",
    "ja-JP": "Japanese",
    "ru-RU": "Russian",
    "sv-SE": "Swedish",
    "tr-TR": "Turkish",
}

_SCRIPTED: Final = "scripted"  # the source of the scripted checks' findings
_SCRIPTED_TESTER: Final = "Scripted checks"
_ENDED: Final = frozenset(
    {RunPersona.Status.FINISHED, RunPersona.Status.INCOMPLETE, RunPersona.Status.FAILED}
)
_RANK: Final = {severity: rank for rank, severity in enumerate(get_args(Severity))}


def describe(persona: Persona) -> str:
    """The persona's device, language, text size when it is not the usual one, and theme, as
    in "iPhone SE, French, 200% text, dark"."""
    parts = [persona.device, LANGUAGES.get(persona.locale, persona.locale)]
    percent = round(persona.text_scale * 100)
    if percent != 100:
        parts.append(f"{percent}% text")
    parts.append(persona.color_scheme)
    return ", ".join(parts)


def page_of(
    run: Run, *, place: int | None, may_stop: bool, personas: Mapping[str, Persona]
) -> dict[str, object]:
    """What the run's page shows, as plain JSON values. `place` is the run's place in the
    queue, which counts only while the run's row says it is queued: the queue may have let
    it go since. `may_stop` is whether the person who asks started the run or is an admin;
    nobody may stop a run that is over. `personas` are the personas there are, by id.

    The testers come in the run's order of personas. A quick run has none. A persona since
    removed from the personas file is named by its id. The groups come most severe first,
    then in the order they were made. A group's pages are its findings' pages, each once,
    leaving out a finding that names none. The findings, in each group and outside any, come
    in the order the run saved them."""

    def named(persona: str) -> str:
        found = personas.get(persona)
        return persona if found is None else describe(found)

    def tester(source: str) -> str:
        return _SCRIPTED_TESTER if source == _SCRIPTED else named(source)

    spent = sum(Charge.objects.filter(run=run).values_list("usd", flat=True), Decimal(0))
    starter = (
        None
        if run.started_by is None
        else Person.objects.filter(github_id=run.started_by).values_list("login", flat=True).first()
    )
    in_order = {persona: index for index, persona in enumerate(run.persona_ids)}
    rows = sorted(
        RunPersona.objects.filter(run=run).order_by("pk"),
        key=lambda row: in_order.get(row.persona, len(in_order)),
    )
    steps = dict(
        Step.objects.filter(persona__run=run)
        .values("persona")
        .annotate(last=Max("number"))
        .values_list("persona", "last")
    )
    findings = list(Finding.objects.filter(run=run).order_by("order", "pk"))
    made = Counter(finding.source for finding in findings)
    members: dict[int | None, list[Finding]] = {}
    for finding in findings:
        members.setdefault(finding.group_id, []).append(finding)

    def shown(finding: Finding) -> dict[str, Any]:
        return {
            "tester": tester(finding.source),
            "source": finding.source,
            "title": finding.title,
            "severity": finding.severity,
            "page": finding.page,
            "steps": list(finding.steps),
            "expected": finding.expected,
            "actual": finding.actual,
            "screenshots": list(finding.screenshots),
        }

    groups = sorted(
        FindingGroup.objects.filter(run=run).order_by("pk"),
        key=lambda group: _RANK.get(group.severity, len(_RANK)),
    )
    return {
        "run": {
            "id": run.id,
            "state": run.state,
            "reason": run.reason,
            "mode": run.mode,
            "app_name": run.app_name,
            "repository": run.repository,
            "ref": run.ref,
            "commit": run.commit,
            "started_by_login": starter or "",
            "created_at": when(run.created_at),
            "started_at": when(run.started_at),
            "finished_at": when(run.finished_at),
            "place": place if run.state == Run.State.QUEUED else None,
            "cost_usd": float(spent),
            "merge_status": run.merge_status,
            "may_stop": may_stop and run.state not in Run.OVER,
        },
        "testers": [
            {
                "persona": row.persona,
                "description": named(row.persona),
                "status": row.status,
                "step": steps.get(row.pk, 0),
                "findings": made[row.persona],
            }
            for row in rows
        ],
        "done": sum(1 for row in rows if row.status in _ENDED),
        "groups": [
            {
                "title": group.title,
                "kind": group.kind,
                "severity": group.severity,
                "pages": list(dict.fromkeys(f.page for f in members.get(group.pk, []) if f.page)),
                "findings": [shown(finding) for finding in members.get(group.pk, [])],
            }
            for group in groups
        ],
        "ungrouped": [shown(finding) for finding in members.get(None, [])],
        "note": OBSERVATIONS,
    }
