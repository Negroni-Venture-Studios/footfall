"""The ASGI application Uvicorn serves.

Importing it points the default connection at the web process's own database with `mode=rw`,
so that a request never makes the file: `footfall web` has made and migrated it, with its
mode and owner checked, before the server loads this module. The server loads it inside its
event loop, where Django refuses to close a connection, so only the name changes here. The
requests run in a thread of their own, which opens the file by this name.
"""

from pathlib import Path

from django.conf import settings
from django.core.asgi import get_asgi_application
from django.db import connections

from footfall import db

connections["default"].settings_dict["NAME"] = db.read_write_uri(Path(settings.WEB_DATABASE))

application = get_asgi_application()
