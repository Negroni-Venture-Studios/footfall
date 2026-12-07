"""Opening the run database: Django is configured once, for one file, and migrated."""

import os
from pathlib import Path

import django
from django.core.management import call_command
from django.db import OperationalError, connections

# Importing this module configures Django, so that the models can be imported after it.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "footfall.settings")
django.setup()


_FILE_MODE = 0o660  # the owner's and the shared group's, which the web process is in


def _share(database: Path) -> None:
    """Make the database file, if it is missing, and give it mode 0660 either way, before
    Django opens it. SQLite gives the `-wal` and `-shm` files the database file's mode when it
    makes them, so they are left alone: one the web process made could not be changed here."""
    try:
        descriptor = os.open(database, os.O_RDWR | os.O_CREAT, _FILE_MODE)
    except OSError as error:
        # Reported as the database's own failure, as SQLite would have reported it.
        raise OperationalError("unable to open the database file") from error
    try:
        os.fchmod(descriptor, _FILE_MODE)  # not the umask's choice, and not an older mode
    finally:
        os.close(descriptor)


def setup(database: Path) -> None:
    """Point Django at `database`, a SQLite file, and bring it up to date.

    A second call, which tests make with a file of their own, closes this thread's
    connection and switches to the new file. Django's connections belong to the thread that
    opened them, so call this only when no other thread holds one open. The file has mode
    0660, so that the group the orchestrator shares with the web process can use it.
    """
    connections.close_all()
    _share(database)
    connection = connections["default"]
    connection.settings_dict["NAME"] = str(database)
    call_command("migrate", verbosity=0, interactive=False)
