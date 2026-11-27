"""Django settings. Footfall uses Django for its models and migrations only.

There is no `SECRET_KEY`: nothing here signs or hashes anything.
"""

import os
from typing import Any, Final

INSTALLED_APPS: Final = ["footfall.runs"]
USE_TZ: Final = True
TIME_ZONE: Final = "UTC"
DEFAULT_AUTO_FIELD: Final = "django.db.models.BigAutoField"

# `footfall.db.setup` changes the file's name, so this is not Final.
# One writer at a time, taking the write lock when a transaction begins, so that two
# writers wait for each other and never fail half way through. WAL lets readers go on.
DATABASES: dict[str, dict[str, Any]] = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("FOOTFALL_DATABASE", "/var/lib/footfall/footfall.sqlite3"),
        "OPTIONS": {
            "transaction_mode": "IMMEDIATE",
            "init_command": (
                "PRAGMA journal_mode=WAL;"
                "PRAGMA synchronous=NORMAL;"
                "PRAGMA foreign_keys=ON;"
                "PRAGMA busy_timeout=5000;"
            ),
        },
    }
}
