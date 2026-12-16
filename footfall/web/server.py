"""Serving the web process under Uvicorn, and its hourly sweep of clients nobody uses."""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Final

import uvicorn
from asgiref.sync import sync_to_async

WEB_PORT: Final = 8000
ACCESS_LOG: Final = "uvicorn.access"
SWEEP_EVERY: Final = 3600.0
LOG = logging.getLogger(__name__)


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


def _swept(sweep: Callable[[], object] | None) -> None:
    """One sweep, in a thread that Django closes no connection of, so that it closes its own
    before and after. `None` is `footfall.web.clients.sweep`, imported when it first runs, as
    importing it needs Django set up."""
    from django.db import close_old_connections

    close_old_connections()
    try:
        if sweep is None:
            from footfall.web.clients import sweep as clients_sweep

            clients_sweep()
        else:
            sweep()
    finally:
        close_old_connections()


async def _sweeping(every: float, sweep: Callable[[], object] | None) -> None:
    """Sweep once now, then every `every` seconds. A sweep that fails is logged by its class
    alone, as a database's message can quote a path, and the next still runs."""
    while True:
        try:
            await sync_to_async(_swept)(sweep)
        except Exception as error:  # noqa: BLE001  # a failed sweep must not stop the server
            LOG.warning("the sweep of unused clients failed (%s)", type(error).__name__)
        await asyncio.sleep(every)


async def serve(
    config: uvicorn.Config,
    *,
    every: float = SWEEP_EVERY,
    sweep: Callable[[], object] | None = None,
) -> None:
    """Serve Uvicorn and, beside it, sweep once at the start and then every `every` seconds
    until Uvicorn stops."""
    sweeping = asyncio.create_task(_sweeping(every, sweep))
    try:
        await uvicorn.Server(config).serve()
    finally:
        sweeping.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sweeping
