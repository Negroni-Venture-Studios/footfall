"""Django settings, for the orchestrator's models and migrations and for the web process's.

One module serves both. Each process points the default connection at a file of its own and
migrates only its own apps there: the orchestrator the run database and `runs`, the web process
its own database and five apps: `contenttypes`, `auth`, `people`, `oauth2_provider`, and `web`.
The orchestrator and the other commands sign and hash nothing and have no `SECRET_KEY`. Only the
web process reads `FOOTFALL_SECRET_KEY`, and it is kept out of `footfall.__main__.Settings`,
whose `repr` would print it. The web settings below are ignored by the orchestrator.
"""

import os
from typing import Any, Final

from django.utils.csp import CSP

from footfall.peers import ORCHESTRATOR_SOCKET_DEFAULT

# One list serves every process. `footfall.db` says which of these each one migrates.
INSTALLED_APPS: Final = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "footfall.runs",
    "footfall.web.people",
    "oauth2_provider",
    "footfall.web",
]
# The OAuth server's users are the people who sign in, keyed by their GitHub id.
AUTH_USER_MODEL: Final = "people.Person"
USE_TZ: Final = True
TIME_ZONE: Final = "UTC"
DEFAULT_AUTO_FIELD: Final = "django.db.models.BigAutoField"

# `footfall.db.setup` changes the file's name, so this is not Final. The name here is the
# run database's; the web process points the connection at `WEB_DATABASE` instead.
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

# ---------------------------------------------------------------- the web process

# The web process's own database, which `footfall web` makes and migrates before it serves.
# `footfall.__main__` takes its default from here, so that the file it migrates is the file
# every request opens. Importing this module configures nothing.
WEB_DATABASE_DEFAULT: Final = "/var/lib/footfall/web/footfall-web.sqlite3"
WEB_DATABASE: Final = os.environ.get("FOOTFALL_WEB_DATABASE") or WEB_DATABASE_DEFAULT

DOMAIN: Final = os.environ.get("FOOTFALL_DOMAIN", "").strip().lower()

SECRET_KEY: Final = os.environ.get("FOOTFALL_SECRET_KEY", "")
DEBUG: Final = False
# Where the web process asks the orchestrator, over its Unix socket.
ORCHESTRATOR_SOCKET: Final = (
    os.environ.get("FOOTFALL_ORCHESTRATOR_SOCKET") or ORCHESTRATOR_SOCKET_DEFAULT
)
ALLOWED_HOSTS: Final = [DOMAIN] if DOMAIN else []
CSRF_TRUSTED_ORIGINS: Final = [f"https://{DOMAIN}"] if DOMAIN else []
ROOT_URLCONF: Final = "footfall.web.urls"
MIDDLEWARE: Final = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "footfall.web.middleware.PersonUser",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "footfall.web.middleware.OrchestratorDown",
]
TEMPLATES: Final = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "footfall.web.chrome.chrome",
            ]
        },
    }
]

# Caddy ends TLS and forwards the scheme.
SECURE_PROXY_SSL_HEADER: Final = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_HSTS_SECONDS: Final = 31536000
SECURE_REFERRER_POLICY: Final = "same-origin"
X_FRAME_OPTIONS: Final = "DENY"
CSRF_COOKIE_SECURE: Final = True
CSRF_COOKIE_HTTPONLY: Final = True
CSRF_FAILURE_VIEW: Final = "footfall.web.views.csrf_failure"
SESSION_COOKIE_SECURE: Final = True
# A session lasts twelve hours from sign-in. Its table is the `web` app's own, so
# `django.contrib.sessions` is not an installed app.
SESSION_ENGINE: Final = "footfall.web.sessions"
SESSION_COOKIE_NAME: Final = "__Host-footfall-session"
SESSION_COOKIE_AGE: Final = 12 * 60 * 60
SESSION_COOKIE_HTTPONLY: Final = True
SESSION_COOKIE_SAMESITE: Final = "Lax"
SECURE_CSP: Final = {
    "default-src": [CSP.NONE],
    "style-src": [CSP.SELF],
    "img-src": [CSP.SELF],
    "font-src": [CSP.SELF],
    "form-action": [CSP.SELF],
    "base-uri": [CSP.NONE],
    "frame-ancestors": [CSP.NONE],
}
