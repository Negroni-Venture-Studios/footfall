"""The Django app for the web process."""

import logging

from django.apps import AppConfig


class WebConfig(AppConfig):
    name = "footfall.web"
    label = "web"

    def ready(self) -> None:
        """Hold the OAuth libraries' loggers at WARNING, so that nothing they log at a lower
        level can reach a log. Nothing they log at WARNING names a token, a code, or a
        verifier (checked against 3.4.2 and oauthlib 4.0.1)."""
        for name in ("oauthlib", "oauth2_provider"):
            logging.getLogger(name).setLevel(logging.WARNING)
