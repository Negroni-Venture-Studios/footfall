"""Serving the web process under Uvicorn."""

from typing import Final

import uvicorn

WEB_PORT: Final = 8000


def web_config(*, host: str = "0.0.0.0", port: int = WEB_PORT) -> uvicorn.Config:  # noqa: S104
    """Uvicorn's settings for the web process. Only Caddy can reach it, so every forwarded
    header comes from Caddy and is trusted. Footfall's own logging is already set up, so
    Uvicorn adds none; its access log goes through it."""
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
