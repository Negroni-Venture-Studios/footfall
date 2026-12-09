"""Who may see and stop which run.

A person may see a run when they are allowed on this instance and either are an admin or can
read the run's repository, as the last access check found (`Readable`). The names are compared
without regard to case, as GitHub compares them: a run keeps its repository's name as it was
typed. Only admins see a run started from a local folder. A run a person may not see answers
exactly as a run that does not exist. Only the person who started a run, or an admin, can stop
it.

`viewer` and `visible_run` read the run database, synchronously, for `sync_to_async`;
`visible_runs` gives the query that reads it, and `may_stop` reads only what it is given. The
refusals' copy is here too, so that the web process can tell them apart by their text.
"""

from typing import Final

from django.db.models import QuerySet
from django.db.models.functions import Lower

from footfall import db  # noqa: F401  # configures Django before the models import
from footfall.runs.models import Person, Readable, Run

__all__ = [
    "NOT_YOURS",
    "NO_ACCESS",
    "NO_SUCH_RUN",
    "NotAllowed",
    "may_stop",
    "viewer",
    "visible_run",
    "visible_runs",
]

NO_ACCESS: Final = "You no longer have access to Footfall. Sign in again."
NO_SUCH_RUN: Final = "There is no run {run_id}."
NOT_YOURS: Final = "Only the person who started this run, or an admin, can stop it."


class NotAllowed(Exception):
    """Footfall does not know the person, or no longer lets them in."""


def viewer(by: int) -> Person:
    """The person whose GitHub id is `by`, or NotAllowed unless they are allowed."""
    person = Person.objects.filter(github_id=by, allowed=True).first()
    if person is None:
        raise NotAllowed
    return person


def visible_runs(person: Person) -> QuerySet[Run]:
    """Every run for an admin. For anyone else, the runs of the repositories they can read,
    whatever the case of either name; a local run's repository is empty, which no repository
    on GitHub is."""
    if person.admin:
        return Run.objects.all()
    readable = Readable.objects.filter(person=person).values(name=Lower("repository"))
    return (
        Run.objects.alias(name=Lower("repository")).filter(name__in=readable).exclude(repository="")
    )


def visible_run(person: Person, run_id: str) -> Run:
    """The run, or Run.DoesNotExist when there is none or the person may not see it."""
    return visible_runs(person).get(id=run_id)


def may_stop(person: Person, run: Run) -> bool:
    """Whether the person is an admin or started the run."""
    return person.admin or run.started_by == person.github_id
