"""The probe that `footfall doctor` runs as an app in a test container.

It uses Python's standard library alone, since the app image has nothing else. Before it
listens it tries four connections, each for at most five seconds, and records whether each was
"reached" or "refused". It then serves the four results as JSON on every address at the port
named in its first argument. Through the egress proxy, a host on port 443 counts as reached
only once a TLS handshake with it has finished through the tunnel.

    python3 doctor_probe.py <port>

It prints no environment variable's value.
"""

import json
import os
import socket
import ssl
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
    """Whether a run reaches `host:port` through the egress proxy, named by HTTPS_PROXY. The
    proxy must answer the CONNECT with a 200 status line. On port 443 a TLS handshake with
    `host`, its certificate checked, must then finish through the tunnel: the proxy answers 200
    before it decides, and decides on the handshake's first message."""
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
            status = _status(s)
            if status != b"200":
                return REFUSED
            if port == 443:
                context = ssl.create_default_context()
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                with context.wrap_socket(s, server_hostname=host):
                    pass  # the handshake finished
    except (OSError, ValueError):  # ssl.SSLError is an OSError
        return REFUSED
    return REACHED


def _status(s: socket.socket) -> bytes:
    """The status code of the proxy's reply, read a byte at a time up to the blank line after
    its headers, so that nothing meant for the tunnel is taken with them."""
    head = b""
    while not head.endswith(b"\r\n\r\n"):
        byte = s.recv(1)
        if not byte or len(head) >= 4096:
            return b""
        head += byte
    words = head.split(b"\r\n", 1)[0].split()
    return words[1] if len(words) >= 2 else b""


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
