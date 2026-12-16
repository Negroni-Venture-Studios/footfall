"""The tables of the run database. A run owns everything under it, so deleting one deletes all.

Import `footfall.db` before this module, or call its `setup`: it configures Django, and the
models cannot be imported until that is done.
"""

import re
import secrets
from decimal import Decimal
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
        AWAITING_APPROVAL = "awaiting_approval"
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
    state = models.CharField(max_length=24, choices=State, default=State.QUEUED)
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
    # The GitHub id of the person who started the run; null for the command line.
    started_by = models.BigIntegerField(null=True, db_index=True)
    # The most actions each of the run's testers may take.
    max_actions = models.PositiveSmallIntegerField(default=30)
    # For a run of a repository on GitHub: `owner/name`, the branch or tag that was asked for
    # (empty for a bare commit), and the commit's full SHA. All empty for a local run.
    repository = models.CharField(max_length=140, blank=True, default="")
    ref = models.CharField(max_length=255, blank=True, default="")
    commit = models.CharField(max_length=40, blank=True, default="")
    # The hosts outside the server that the run's containers asked the egress proxy for, as
    # it recorded them: {"reached": [...], "refused": [...], "more_refused": n}. Null until the
    # run ends, and for good when they could not be read.
    hosts = models.JSONField(null=True, blank=True)
    # The name of the agent token that started the run, and the key the agent gave to make a
    # second request for the same run safe. Both are blank when there is none.
    token_name = models.CharField(max_length=64, blank=True, default="")
    # The name of the OAuth client that started the run, which a token never also did.
    client_name = models.CharField(max_length=64, blank=True, default="")
    request_key = models.CharField(max_length=64, blank=True, default="")
    # The allowance of the token that started the run, as the run was judged against it: the
    # lower of the token's and the cap's at its start. Null when no token started it.
    allowance_usd = models.DecimalField(max_digits=10, decimal_places=2, null=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["started_by", "request_key"],
                condition=~models.Q(request_key=""),
                name="one_run_per_request_key",
            )
        ]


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


class MonthSpend(models.Model):
    """What a person's runs were charged in one month, counted as the sweep deletes the runs.
    The charges on the runs still kept are not in it. Nothing deletes a total."""

    person = models.BigIntegerField()  # the GitHub id, as in `Run.started_by`
    month = models.DateField()  # the month's first day, in UTC
    usd = models.DecimalField(max_digits=14, decimal_places=6, default=Decimal(0))

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(fields=["person", "month"], name="one_total_per_month"),
        ]


class Instance(models.Model):
    """The GitHub side of this instance: its App and where it is installed. One row at most."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    app_id = models.BigIntegerField()
    slug = models.CharField(max_length=100)
    client_id = models.CharField(max_length=100)
    owner_id = models.BigIntegerField()
    owner_login = models.CharField(max_length=39)
    organisation = models.BooleanField()
    created_at = models.DateTimeField()
    installation_id = models.BigIntegerField(null=True)
    installed_at = models.DateTimeField(null=True)
    team = models.CharField(max_length=100, blank=True, default="")

    class Meta:
        constraints: ClassVar = [
            models.CheckConstraint(condition=models.Q(id=1), name="instance_is_one_row"),
        ]


class InstanceSettings(models.Model):
    """What an admin has set on the Settings page. One row at most. A null value is not set
    here, so the `FOOTFALL_` setting or the default applies. The team is in `Instance.team`."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    model = models.CharField(max_length=100, null=True)
    personas_per_run = models.PositiveIntegerField(null=True)
    personas_at_once = models.PositiveIntegerField(null=True)
    queued_runs = models.PositiveIntegerField(null=True)
    retention_days = models.PositiveIntegerField(null=True)
    max_actions = models.PositiveIntegerField(null=True)
    run_ceiling_usd = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    day_ceiling_usd = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    default_allowance_usd = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    allowance_cap_usd = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    default_personas = models.JSONField(null=True)  # a list of persona ids
    allowed_clients = models.JSONField(null=True)  # a list of host names

    class Meta:
        constraints: ClassVar = [
            models.CheckConstraint(condition=models.Q(id=1), name="instance_settings_is_one_row"),
        ]


class Person(models.Model):
    """Someone who has signed in with GitHub, and whether the instance lets them in."""

    github_id = models.BigIntegerField(primary_key=True)
    login = models.CharField(max_length=39)
    allowed = models.BooleanField(default=False)
    admin = models.BooleanField(default=False)
    reason = models.CharField(max_length=200, blank=True)
    checked_at = models.DateTimeField()
    session_until = models.DateTimeField(null=True)
    # This person's own ceiling on a day's spend; null is the instance's default for a person.
    day_ceiling_usd = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    # When an OAuth client last used this person's access, which keeps them in the hourly
    # check for 30 days. Null when none has, or since a refusal.
    oauth_used_at = models.DateTimeField(null=True)
    # A refusal's time. An OAuth token or refresh token made before it is refused for good,
    # even when the person is let back in. Null when the person has never been refused.
    oauth_void_before = models.DateTimeField(null=True)


class Readable(models.Model):
    """A repository a person can read, as `owner/name`."""

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="readable")
    repository = models.CharField(max_length=140)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(fields=["person", "repository"], name="readable_once"),
        ]


class AgentToken(models.Model):
    """An agent token a person made on the Tokens page. Only the SHA-256 digest of its value is
    kept. A token with no repositories reaches every repository its person can read."""

    class Scope(models.TextChoices):
        RUNS = "runs"  # start and read runs
        READ = "read"  # read runs only

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="agent_tokens")
    name = models.CharField(max_length=64)
    digest = models.CharField(max_length=64, unique=True)
    scope = models.CharField(max_length=8, choices=Scope)
    # The most a run it starts may cost without approval; null for a read-only token.
    allowance_usd = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    made_at = models.DateTimeField()
    expires_at = models.DateTimeField(null=True)  # null never expires
    last_used_at = models.DateTimeField(null=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(fields=["person", "name"], name="token_name_once"),
        ]


class AgentTokenRepository(models.Model):
    """A repository, as `owner/name`, that an agent token is limited to."""

    token = models.ForeignKey(AgentToken, on_delete=models.CASCADE, related_name="repositories")
    repository = models.CharField(max_length=140)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(fields=["token", "repository"], name="token_repository_once"),
        ]


class AuditEvent(models.Model):
    """One entry in the audit log. A trigger in the database keeps it append-only (see the
    migration `0003_audit_log_append_only`)."""

    class Action(models.TextChoices):
        SETUP_CODE_USED = "setup_code_used"
        SETUP_CODE_WRONG = "setup_code_wrong"
        APP_CREATED = "app_created"
        APP_INSTALLED = "app_installed"
        APP_UNINSTALLED = "app_uninstalled"
        SIGNED_IN = "signed_in"
        SIGN_IN_REFUSED = "sign_in_refused"
        ACCESS_LOST = "access_lost"
        ROLE_CHANGED = "role_changed"
        SETTING_CHANGED = "setting_changed"
        KEY_CHANGED = "key_changed"
        RUN_STARTED = "run_started"
        RUN_STOPPED = "run_stopped"
        RUN_APPROVED = "run_approved"
        RUN_DECLINED = "run_declined"
        RUN_LAPSED = "run_lapsed"
        TOKEN_MADE = "token_made"  # noqa: S105  # an audit action, not a secret
        TOKEN_REVOKED = "token_revoked"  # noqa: S105  # an audit action, not a secret
        CLIENT_APPROVED = "client_approved"
        CLIENT_REVOKED = "client_revoked"

    at = models.DateTimeField(db_index=True)
    action = models.CharField(max_length=32, choices=Action)
    person_id = models.BigIntegerField(null=True)
    login = models.CharField(max_length=39, blank=True)
    detail = models.CharField(max_length=200, blank=True)
