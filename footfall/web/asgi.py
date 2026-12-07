"""The ASGI application Uvicorn serves.

Importing it points the default connection at the run database with `mode=rw`. Django's
SQLite backend opens every name as a URI, and SQLite makes a missing file unless it is told
not to. The web process must never make the database: a file it made would have its own
umask's mode, and the orchestrator could not write to it. Until the orchestrator has made and
migrated the file, every request that reads it fails and `/health` answers 503.
"""

import os
from typing import Final

from django.core.asgi import get_asgi_application
from django.db import connections

from footfall import db  # noqa: F401  # configures Django, as in every process

DEFAULT_DATABASE: Final = "/var/lib/footfall/footfall.sqlite3"

connections.close_all()
connections["default"].settings_dict["NAME"] = (
    f"file:{os.environ.get('FOOTFALL_DATABASE', DEFAULT_DATABASE)}?mode=rw"
)

application = get_asgi_application()
