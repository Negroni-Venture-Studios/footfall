"""The tables of the web process's own database, which only the web process opens.

Import `footfall.db` before this module, or call its `setup`: it configures Django, and the
models cannot be imported until that is done.
"""

from django.db import models


class SetupCode(models.Model):
    """The one-time code that proves a deployer holds the server. Only its SHA-256 hash is kept,
    and at most one row exists."""

    code_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField()
    wrong_tries = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True)
