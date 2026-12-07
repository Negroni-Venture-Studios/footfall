"""Opening the run database: Django is configured once, for one file, and migrated."""

import os
from pathlib import Path

import django
from django.core.management import call_command
from django.db import OperationalError, connections

from footfall.peers import shared_group

# Importing this module configures Django, so that the models can be imported after it.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "footfall.settings")
django.setup()


_FILE_MODE = 0o660  # the owner's and the shared group's, which the web process is in


def _share(database: Path) -> None:
    """Make the database file, if it is missing, and give it mode 0660 and, when this process
    is in the shared group, that group, before Django opens it. SQLite gives the `-wal` and
    `-shm` files the database file's mode when it makes them, and the folder's group when the
    folder is setgid, so they are left alone: one the web process made could not be changed
    here. Any failure is reported as the database's own, as SQLite would have reported it."""
    group = shared_group()
    try:
        descriptor = os.open(database, os.O_RDWR | os.O_CREAT, _FILE_MODE)
        try:
            if group is not None:
                os.fchown(descriptor, -1, group)
            os.fchmod(descriptor, _FILE_MODE)  # not the umask's choice, and not an older mode
        finally:
            os.close(descriptor)
    except OSError as error:
        raise OperationalError(f"unable to share the database file: {error.strerror}") from error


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
