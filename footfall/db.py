"""Opening the run database: Django is configured once, for one file, and migrated."""

import os
from pathlib import Path

import django
from django.core.management import call_command
from django.db import connections

# Importing this module configures Django, so that the models can be imported after it.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "footfall.settings")
django.setup()


def setup(database: Path) -> None:
    """Point Django at `database`, a SQLite file, and bring it up to date.

    A second call, which tests make with a file of their own, closes the open connections
    and switches to the new file.
    """
    connections.close_all()
    connection = connections["default"]
    connection.settings_dict["NAME"] = str(database)
    call_command("migrate", verbosity=0, interactive=False)
