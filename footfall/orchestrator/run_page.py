"""A run's page, as the orchestrator gives it to the web process, and its screenshots.

`page_of` reads a run's testers, groups and findings from the run database, synchronously, for
`sync_to_async`; call it inside a transaction, so that what it reads is one snapshot, and read
the personas before opening it. Each tester is named by its persona's device, language, text
size and theme, as `describe` gives them. The findings' text is the testers' own, so the page
carries the note that it is their observations. The run's hosts go as the run saved them.
Nothing here checks a saved name as a host name. The code under test chose each refused name.
A saved name may also hold a redaction.

`check_listed` and `read_screenshot` serve one of a run's screenshots from its folder of
results, which the web process cannot open. The path comes from a person's request.
`check_listed` asks the database whether one of the run's findings lists it. `read_screenshot`
then reads it only when it leads into the run's folder and is a file of at most
MOST_SCREENSHOT bytes, which it opens by walking the path a name at a time, never through a
link, `.` or `..`. Each check stands on its own: the walk cannot leave the run's folder by
itself, and the check of where the path leads refuses a path out of it before the walk begins.

`is_screenshot_path` gives the form of a screenshot's path. The socket refuses a path of any
other form, and the web process answers one as not found without asking the orchestrator.
"""

import os
import re
import stat
from collections import Counter
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, get_args

from django.db.models import Max

from footfall import db  # noqa: F401  # configures Django before the models import
from footfall.orchestrator import approval
from footfall.orchestrator.records import when
from footfall.personas import Persona
from footfall.runs.models import Charge, Finding, FindingGroup, Person, Run, RunPersona, Step
from footfall.tester.report import OBSERVATIONS, Severity

__all__ = [
    "LANGUAGES",
    "MOST_SCREENSHOT",
    "NO_SUCH_SCREENSHOT",
    "SCREENSHOT_PATH_MOST",
    "NoSuchScreenshot",
    "check_listed",
    "describe",
    "is_screenshot_path",
    "page_of",
    "read_screenshot",
]

NO_SUCH_SCREENSHOT: Final = "Run {run_id} has no such screenshot."
MOST_SCREENSHOT: Final = 4 * 1024**2
SCREENSHOT_PATH_MOST: Final = 255
# One name in a screenshot's path in its run's folder. `read_screenshot` checks each part again
# as it walks.
_SCREENSHOT_NAME: Final = re.compile(r"[A-Za-z0-9._-]+")
_EXTENSION: Final = ".jpg"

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
_FOLDER: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# O_NONBLOCK so that a pipe does not wait for a writer; it changes nothing for a file.
_FILE: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
# Parts that name nothing in a folder: . and .., and the empty part of a path that starts
# with / or has // in it.
_NOT_NAMES: Final = frozenset({"", ".", ".."})


class NoSuchScreenshot(Exception):
    """The run has no screenshot at that path that the orchestrator will send."""


def is_screenshot_path(value: object) -> bool:
    """Whether `value` has the form of a screenshot's path: names of letters, digits, `-`, `.`
    and `_`, none of them `.` or `..`, joined by `/`, ending `.jpg`, of at most
    SCREENSHOT_PATH_MOST characters."""
    if not isinstance(value, str) or len(value) > SCREENSHOT_PATH_MOST:
        return False
    # Split and check each part, which takes time in proportion to the length, where one
    # pattern for the whole path backtracks over the dots.
    parts = value.split("/")
    return (
        len(parts[-1]) > len(_EXTENSION)
        and parts[-1].endswith(_EXTENSION)
        and all(part not in _NOT_NAMES and _SCREENSHOT_NAME.fullmatch(part) for part in parts)
    )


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
    run: Run,
    *,
    place: int | None,
    may_stop: bool,
    stopping: bool,
    personas: Mapping[str, Persona],
    may_approve: bool = False,
    spent_today: Decimal | None = None,
) -> dict[str, object]:
    """What the run's page shows, as plain JSON values. `place` is the run's place in the
    queue, which counts only while the run's row says it is queued: the queue may have let
    it go since. `may_stop` is whether the person who asks started the run or is an admin.
    `stopping` is whether someone has asked the run to stop, which counts only until it is
    over. Nobody may stop a run that is over or already stopping. `personas` are the personas
    there are, by id. `may_approve` is whether the person who asks started a run that awaits
    approval, who then answers it on its page and does not stop it, and `spent_today` is what
    they have spent today, given only to them.

    The testers come in the run's order of personas. A quick run has none. A persona since
    removed from the personas file is named by its id. The groups come most severe first,
    then in the order they were made. A group's pages are its findings' pages, each once,
    leaving out a finding that names none. The findings, in each group and outside any, come
    in the order the run saved them. `hosts` is the run's record of the hosts its containers
    reached and the names the egress proxy refused them, as saved. It is None until the run
    ends, and for good when Footfall could not read them."""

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
    awaiting = None
    if run.state == Run.State.AWAITING_APPROVAL:
        awaiting = {
            "estimate_usd": f"{approval.estimate(run.mode, len(run.persona_ids)):.2f}",
            "allowance_usd": f"{run.allowance_usd or Decimal(0):.2f}",
            "lapses_at": approval.lapses_at(run.created_at).isoformat(),
        }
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
            "may_stop": may_stop and not may_approve and not stopping and run.state not in Run.OVER,
            "awaiting": awaiting,
            "may_approve": may_approve,
            "spent_today_usd": None if spent_today is None else f"{spent_today:.2f}",
            "stopping": stopping and run.state not in Run.OVER,
            "max_actions": run.max_actions,
            "token_name": run.token_name,
            "client_name": run.client_name,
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
        "hosts": run.hosts,
    }


def check_listed(run: Run, path: str) -> None:
    """Raise NoSuchScreenshot unless one of the run's findings lists `path` as a screenshot.
    It reads the database, so it runs under `sync_to_async`."""
    listed = Finding.objects.filter(run=run).values_list("screenshots", flat=True)
    if not any(path in shots for shots in listed):
        raise NoSuchScreenshot


def read_screenshot(folder: Path, path: str) -> bytes:
    """The screenshot at `path` in a run's folder, `results / run.id`. It reads only the disk,
    so it runs in a thread of its own and not on the one the database's calls share. Raises
    NoSuchScreenshot unless the path resolves to somewhere inside the run's folder, every
    part of it is a name and none of them under that folder is a link, and it is a regular
    file of at most MOST_SCREENSHOT bytes."""
    try:
        inside = folder.resolve() in (folder / path).resolve().parents
    except (OSError, RuntimeError):  # RuntimeError: a loop of links
        raise NoSuchScreenshot from None
    if not inside:
        raise NoSuchScreenshot
    try:
        return _read(folder, path)
    except OSError:
        raise NoSuchScreenshot from None


def _read(folder: Path, path: str) -> bytes:
    """Open the run's folder, then each part of `path` in turn by its name in the folder
    opened before it, never following a link, and read the file at the end. A part that is
    empty, `.` or `..` raises NoSuchScreenshot before anything is opened, so that the walk
    stays in the run's folder on its own. A link anywhere raises OSError."""
    *folders, name = parts = path.split("/")
    if not _NOT_NAMES.isdisjoint(parts):
        raise NoSuchScreenshot
    fd = os.open(folder, _FOLDER)
    try:
        for part in folders:
            inner = os.open(part, _FOLDER, dir_fd=fd)
            os.close(fd)
            fd = inner
        file = os.open(name, _FILE, dir_fd=fd)
    finally:
        os.close(fd)
    with os.fdopen(file, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise NoSuchScreenshot
        data = handle.read(MOST_SCREENSHOT + 1)
    if len(data) > MOST_SCREENSHOT:
        raise NoSuchScreenshot
    return data
