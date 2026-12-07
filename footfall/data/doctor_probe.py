"""The probe that `footfall doctor` runs as an app in a test container.

It uses Python's standard library alone, since the app image has nothing else. Before it
listens it tries four connections, each for at most five seconds, and records whether each was
"reached" or "refused". It then serves the four results as JSON on every address at the port
named in its first argument.

    python3 doctor_probe.py <port>

It prints no environment variable's value.
"""

import json
import os
import socket
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Final

TIMEOUT: Final = 5.0
REACHED: Final = "reached"
REFUSED: Final = "refused"


def direct(host: str, port: int) -> str:
    """Whether a plain TCP connection to `host:port` opens."""
    try:
        socket.create_connection((host, port), timeout=TIMEOUT).close()
    except OSError:
        return REFUSED
    return REACHED


def through_proxy(host: str, port: int) -> str:
    """Whether the egress proxy, named by HTTPS_PROXY, answers a CONNECT to `host:port` with
    a 200 status line."""
    try:
        parts = urllib.parse.urlsplit(os.environ.get("HTTPS_PROXY", ""))
        proxy_host, proxy_port = parts.hostname, parts.port or 3128
    except ValueError:
        return REFUSED
    if not proxy_host:
        return REFUSED  # an empty host would connect to this machine, not to a proxy
    try:
        with socket.create_connection((proxy_host, proxy_port), TIMEOUT) as s:
            s.settimeout(TIMEOUT)
            s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
            line = s.makefile("rb").readline(512).split()
    except (OSError, ValueError):
        return REFUSED
    return REACHED if len(line) >= 2 and line[1] == b"200" else REFUSED


def results() -> dict[str, str]:
    return {
        "direct_internet": direct("1.1.1.1", 443),
        "direct_metadata": direct("169.254.169.254", 80),
        "proxy_allowed": through_proxy("example.com", 443),
        "proxy_metadata": through_proxy("169.254.169.254", 80),
    }


def serve(port: int, body: bytes) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # the name http.server looks for
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    HTTPServer(("0.0.0.0", port), Handler).serve_forever()  # noqa: S104  # the sandbox's network


if __name__ == "__main__":
    serve(int(sys.argv[1]), json.dumps(results(), sort_keys=True).encode())
