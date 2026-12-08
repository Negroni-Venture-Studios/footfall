"""Serving the web process under Uvicorn."""

import logging
from typing import Final

import uvicorn

WEB_PORT: Final = 8000
ACCESS_LOG: Final = "uvicorn.access"


class PathsOnly(logging.Filter):
    """Cuts the query from each address in Uvicorn's access log. GitHub sends the sign-in's
    code and state back in the query, and the setup's code too. Uvicorn passes the address,
    with its query, as one of the record's arguments: `client_addr, method, full_path,
    http_version, status_code`. No other argument holds a `?`."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                value.partition("?")[0] if isinstance(value, str) else value
                for value in record.args
            )
        return True


def log_paths_only() -> None:
    """Put `PathsOnly` on Uvicorn's access logger, once. The web process does this as it sets
    up its logging, before Uvicorn logs a request."""
    logger = logging.getLogger(ACCESS_LOG)
    if not any(isinstance(each, PathsOnly) for each in logger.filters):
        logger.addFilter(PathsOnly())


def web_config(*, host: str = "0.0.0.0", port: int = WEB_PORT) -> uvicorn.Config:  # noqa: S104
    """Uvicorn's settings for the web process. Only Caddy can reach it, so every forwarded
    header comes from Caddy and is trusted. Footfall's own logging is already set up, so
    Uvicorn adds none; its access log goes through it, after `log_paths_only`."""
    return uvicorn.Config(
        "footfall.web.asgi:application",
        host=host,
        port=port,
        proxy_headers=True,
        forwarded_allow_ips="*",
        server_header=False,
        lifespan="off",
        ws="none",
        http="h11",
        log_config=None,
        access_log=True,
    )
