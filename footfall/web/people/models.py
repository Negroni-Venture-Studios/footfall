"""The user model of the OAuth server: a person who signed in with GitHub, keyed by GitHub's id.

Import `footfall.db` before this module: it configures Django.
"""

from typing import ClassVar

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import models


class Person(AbstractBaseUser):
    """Someone who signed in. Footfall keeps no password, so there is none to hash or reset, and
    no last login, because the orchestrator records when a person was last seen."""

    github_id = models.BigIntegerField(primary_key=True)
    login = models.CharField(max_length=39)
    password = None  # type: ignore[assignment]
    last_login = None

    USERNAME_FIELD = "github_id"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    def __str__(self) -> str:
        return self.login
