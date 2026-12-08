"""The tables of the web process's own database, which only the web process opens.

Import `footfall.db` before this module, or call its `setup`: it configures Django, and the
models cannot be imported until that is done.
"""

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
