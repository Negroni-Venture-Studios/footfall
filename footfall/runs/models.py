"""The tables of the run database. A run owns everything under it, so deleting one deletes all.

Import `footfall.db` before this module, or call its `setup`: it configures Django, and the
models cannot be imported until that is done.
"""

import re
import secrets
from typing import ClassVar, Final

from django.db import models

_BASE32: Final = "abcdefghijklmnopqrstuvwxyz234567"
RUN_ID_PATTERN: Final = re.compile(r"r_[a-z2-7]{26}")  # what `new_run_id` makes


def new_run_id() -> str:
    """`r_` and 26 base32 letters."""
    return "r_" + "".join(secrets.choice(_BASE32) for _ in range(26))


class Run(models.Model):
    class State(models.TextChoices):
        QUEUED = "queued"
        PREPARING = "preparing"
        CHECKING = "checking"
        RUNNING = "running"
        MERGING = "merging"
        FINISHED = "finished"
        FAILED = "failed"
        CANCELLED = "cancelled"

    # The states a run does not leave.
    OVER: ClassVar = (State.FINISHED, State.FAILED, State.CANCELLED)

    class Mode(models.TextChoices):
        FULL = "full"
        QUICK = "quick"

    class MergeStatus(models.TextChoices):
        MERGED = "merged"
        SKIPPED = "skipped"
        FAILED = "failed"
        NOT_RUN = "not run"

    id = models.CharField(primary_key=True, max_length=28, default=new_run_id, editable=False)
    state = models.CharField(max_length=16, choices=State, default=State.QUEUED)
    mode = models.CharField(max_length=8, choices=Mode)
    app_name = models.TextField()
    source = models.TextField()
    brief = models.TextField()
    focus = models.TextField(null=True, blank=True)
    model = models.TextField()
    # The column is `personas`, as the design names it; the attribute cannot be, because the
    # `RunPersona` rows are `run.personas`.
    persona_ids = models.JSONField(db_column="personas", default=list)
    cost_ceiling_usd = models.DecimalField(max_digits=10, decimal_places=4)
    reason = models.TextField(blank=True, default="")
    summary = models.TextField(blank=True, default="")
    merge_status = models.CharField(max_length=8, choices=MergeStatus, default=MergeStatus.NOT_RUN)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)


class RunPersona(models.Model):
    class Status(models.TextChoices):
        WAITING = "waiting"
        RUNNING = "running"
        FINISHED = "finished"
        INCOMPLETE = "incomplete"
        FAILED = "failed"

    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="personas")
    persona = models.TextField()
    device = models.TextField()
    status = models.CharField(max_length=10, choices=Status, default=Status.WAITING)
    reason = models.TextField(blank=True, default="")
    score = models.IntegerField(null=True, blank=True)
    goal_reached = models.TextField(null=True, blank=True)
    summary = models.TextField(blank=True, default="")
    actions = models.IntegerField(default=0)
    cost_usd = models.DecimalField(max_digits=10, decimal_places=4, default=0)
    seconds = models.FloatField(default=0)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["run", "persona"], name="one_row_per_persona")
        ]


class FindingGroup(models.Model):
    class Kind(models.TextChoices):
        BUG = "bug"
        ACCESSIBILITY = "accessibility"
        USABILITY = "usability"
        ARTEFACT = "likely test artefact"

    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="groups")
    title = models.TextField()
    kind = models.CharField(max_length=24, choices=Kind)
    severity = models.CharField(max_length=8)


class Finding(models.Model):
    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="findings")
    source = models.TextField()
    device = models.TextField()
    title = models.TextField()
    severity = models.CharField(max_length=8)
    page = models.TextField()
    steps = models.JSONField(default=list)
    expected = models.TextField(blank=True, default="")
    actual = models.TextField(blank=True, default="")
    screenshots = models.JSONField(default=list)
    group = models.ForeignKey(
        FindingGroup, null=True, blank=True, on_delete=models.SET_NULL, related_name="findings"
    )
    order = models.IntegerField()


class Step(models.Model):
    """One action of one persona; the fields are those of `footfall.tester.trace.Step`."""

    persona = models.ForeignKey(RunPersona, on_delete=models.CASCADE, related_name="steps")
    number = models.IntegerField()
    tool = models.TextField()
    input = models.JSONField()
    target_role = models.TextField(null=True, blank=True)
    target_name = models.TextField(null=True, blank=True)
    x = models.IntegerField(null=True, blank=True)
    y = models.IntegerField(null=True, blank=True)
    path_before = models.TextField()
    path_after = models.TextField()
    screenshot_before = models.TextField()
    screenshot_after = models.TextField(null=True, blank=True)
    error = models.TextField(null=True, blank=True)
    events = models.JSONField(default=list)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["persona", "number"], name="one_row_per_step")
        ]


class Charge(models.Model):
    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="charges")
    spender = models.TextField()
    model = models.TextField()
    usd = models.DecimalField(max_digits=10, decimal_places=6)
    input_tokens = models.IntegerField()
    output_tokens = models.IntegerField()
    cache_read_tokens = models.IntegerField()
    cache_write_tokens = models.IntegerField()
    at = models.DateTimeField(db_index=True)


class SetupCode(models.Model):
    """The one-time code that proves a deployer holds the server. Only its SHA-256 hash is kept,
    and at most one row exists."""

    code_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField()
    wrong_tries = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True)

    def __repr__(self) -> str:
        return f"<SetupCode created_at={self.created_at!r} wrong_tries={self.wrong_tries}>"
