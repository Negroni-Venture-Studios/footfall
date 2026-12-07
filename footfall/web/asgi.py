"""The ASGI application Uvicorn serves.

Importing it points the default connection at the run database with `mode=rw`. Django's
SQLite backend opens every name as a URI, and SQLite makes a missing file unless it is told
not to. The web process must never make the database: a file it made would have its own
umask's mode, and the orchestrator could not write to it. Until the orchestrator has made and
migrated the file, every request that reads it fails and `/health` answers 503.
"""

from pathlib import Path

from django.conf import settings
from django.core.asgi import get_asgi_application
from django.db import connections

from footfall import db  # noqa: F401  # configures Django, as in every process


def read_write_uri(name: str) -> str:
    """`name`, a file's path, as a URI that opens it and never makes it. The path is
    percent-encoded, so that a `?`, `#` or `%` in it cannot change which file is opened."""
    return f"{Path(name).absolute().as_uri()}?mode=rw"


connections.close_all()
connections["default"].settings_dict["NAME"] = read_write_uri(
    str(settings.DATABASES["default"]["NAME"])
)

application = get_asgi_application()
