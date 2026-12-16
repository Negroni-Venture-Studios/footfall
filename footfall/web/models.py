"""The tables of the web process's own database, which only the web process opens.

Import `footfall.db` before this module, or call its `setup`: it configures Django, and the
models cannot be imported until that is done.
"""

from typing import ClassVar

from django.conf import settings
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.base_session import AbstractBaseSession
from django.db import models


class SetupCode(models.Model):
    """The one-time code that proves a deployer holds the server. Only its SHA-256 hash is kept,
    and at most one row exists."""

    code_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField()
    wrong_tries = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True)


class PersonSession(AbstractBaseSession):
    """A browser's session. `person` is the GitHub id of whoever signed in, so that every
    session of a person can be found and ended; it is null before sign-in."""

    person = models.BigIntegerField(null=True, db_index=True)

    @classmethod
    def get_session_store_class(cls) -> type[SessionBase]:
        from footfall.web.sessions import SessionStore

        return SessionStore


class ClientApproval(models.Model):
    """What a person approved for an OAuth client on the consent page. There is one row for each
    person and client, and the latest approval governs every token the client holds for that
    person. `repositories` is empty for every repository the person can read, and
    `allowance_usd` is null for a client that may only read."""

    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    application = models.ForeignKey(
        settings.OAUTH2_PROVIDER_APPLICATION_MODEL, on_delete=models.CASCADE
    )
    scope = models.CharField(max_length=16)
    repositories = models.JSONField(default=list)
    allowance_usd = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    approved_at = models.DateTimeField()
    # The host the client returns to when it was approved, empty for an app on this computer.
    returns_to = models.CharField(max_length=253, blank=True, default="")
    # When a call last used the approval, at most once a minute.
    last_used_at = models.DateTimeField(null=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=["person", "application"], name="one_approval_for_each_client"
            ),
        ]
