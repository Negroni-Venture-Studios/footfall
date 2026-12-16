"""Opening a database: Django is configured once, and each process points it at a file of its
own and migrates its own app there. The orchestrator keeps the run database and the `runs`
app; the web process keeps its own database and five apps: the contenttypes and auth tables
that Django's user model needs, `people`, the OAuth server's `oauth2_provider`, and `web`."""

import os
import stat
from pathlib import Path
from typing import Final, Literal

import django
from django.core.management import call_command
from django.db import OperationalError, connections

# Importing this module configures Django, so that the models can be imported after it.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "footfall.settings")
django.setup()

type App = Literal["runs", "web"]

# What the web process migrates into its own database, in this order. The orchestrator
# migrates `runs` alone.
WEB_APPS: Final = ("contenttypes", "auth", "people", "oauth2_provider", "web")

_FILE_MODE: Final = 0o600  # the owner's alone
# No link is followed at the path's last step, and a FIFO put in the file's place cannot hold
# the open: it is refused once it is open.
_OPEN: Final = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK


def _own(database: Path) -> None:
    """Make the database file, if it is missing, with mode 0600, before Django opens it. Refuse
    a link, anything that is not a regular file, and a file of another user. A file that is
    there is given mode 0600 and keeps its group. SQLite gives the `-wal` and `-shm` files the
    database file's mode when it makes them. Any failure is reported as the database's own,
    as SQLite would have reported it."""
    try:
        descriptor = os.open(database, _OPEN, _FILE_MODE)
    except OSError as error:
        raise OperationalError(f"unable to open the database file: {error.strerror}") from error
    try:
        found = os.fstat(descriptor)
        if not stat.S_ISREG(found.st_mode):
            raise OperationalError("the database file is not a regular file")
        if found.st_uid != os.geteuid():
            raise OperationalError("the database file belongs to another user")
        os.fchmod(descriptor, _FILE_MODE)  # not the umask's choice, and not an older mode
    except OSError as error:
        raise OperationalError(f"unable to open the database file: {error.strerror}") from error
    finally:
        os.close(descriptor)


def setup(database: Path, app: App) -> None:
    """Point Django at `database`, a SQLite file, and bring `app`'s tables in it up to date:
    the `runs` table for the orchestrator, and those of `WEB_APPS` for the web process. The
    other process's tables are never made there.

    A second call, which tests make with a file of their own, closes this thread's
    connection and switches to the new file. Django's connections belong to the thread that
    opened them, so call this only when no other thread holds one open. The file has mode
    0600 and belongs to this process's user alone.
    """
    connections.close_all()
    _own(database)
    connections["default"].settings_dict["NAME"] = str(database)
    for label in WEB_APPS if app == "web" else (app,):
        call_command("migrate", label, verbosity=0, interactive=False)


def read_write_uri(database: Path) -> str:
    """`database`, a file's path, as a URI that opens it read-write and never makes it.
    Django's SQLite backend opens every name as a URI, and SQLite makes a missing file unless
    it is told not to. The path is percent-encoded, so that a `?`, `#` or `%` in it cannot
    change which file is opened."""
    return f"{database.absolute().as_uri()}?mode=rw"


def use(database: Path) -> None:
    """Point Django at `database`, which `setup` has already made and migrated, without ever
    making it. This thread's connections are closed first, so call it outside an event loop."""
    connections.close_all()
    connections["default"].settings_dict["NAME"] = read_write_uri(database)
