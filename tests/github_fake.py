"""A fake GitHub for the tests of the GitHub App and its sign-in.

It answers on 127.0.0.1, the one address the tests may reach. A test hands the client
`FakeGitHub.url` as both the API's address and the web site's, then fills in what the fake
should know and reads back what it was sent.
"""

import base64
import hashlib
import hmac
import json
import textwrap
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final
from urllib.parse import parse_qs, unquote, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from footfall.github import GitHub


@cache
def _private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@cache
def _private_key_pem() -> str:
    return (
        _private_key()
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )


def test_key() -> str:
    """A 2048-bit RSA private key in PEM, made once per test session."""
    return _private_key_pem()


# The name starts with `test_`, so tell pytest this is not a test if a test module imports it.
test_key.__test__ = False  # type: ignore[attr-defined]


# A hold ends before the 2 seconds `client_for` gives a request, so that a count never
# reached fails a test on the count and not on a timeout.
HOLD_LIMIT: Final = 1.5


@dataclass(frozen=True)
class Request:
    """One request the fake was sent: the path as sent, still escaped, and without its query."""

    method: str
    path: str
    query: str
    headers: dict[str, str]
    body: str


Answer = tuple[int, dict[str, str], Any]


def _unauthorised() -> Answer:
    return 401, {}, {"message": "Bad credentials"}


def _not_found() -> Answer:
    return 404, {}, {"message": "Not Found"}


@dataclass
class FakeGitHub:
    """What a test fills in, and what the fake recorded.

    `logins` maps each account's id to its login now: a sign-in sets it, and a test changes
    it to rename the account or deletes it to delete the account. `refs` maps a repository and
    a ref, as given, to a commit's SHA. `reachable` holds the `(repository, base, head)` that
    compare as `behind` (`identical` for one commit); `compared` gives another status to a
    triple, and any other triple is `diverged`. A `str` in `files` is the `type` of something
    that is not a file, such as `"dir"`; `"large"` is a file over 1 MiB, which GitHub answers
    with `encoding: "none"` and no content. A tarball is sent on a 302 to the fake's own
    `/codeload/` path, which needs no token. `fail` maps a path, as sent,
    to a status and headers that the fake answers instead, with a body that is not JSON, as a
    proxy's error page is. `hold_until` holds each answer until that many requests have been in
    flight at once, for at most `HOLD_LIMIT` seconds. When `held` is set, it holds only the
    paths that end in it. `delay` then holds every answer back, and
    `drip` sends each answer `drip_size` bytes at a time, that many seconds apart. `cut_short`
    makes a tarball's answer promise its whole length, send half of it, and close.
    `expires_at`, when set, is what every installation token says it expires at.
    """

    url: str
    apps: dict[str, dict[str, Any]] = field(default_factory=dict)
    users: dict[str, tuple[int, str]] = field(default_factory=dict)
    logins: dict[int, str] = field(default_factory=dict)
    installations: dict[int, dict[str, Any]] = field(default_factory=dict)
    members: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)
    teams: dict[tuple[str, str, str], str] = field(default_factory=dict)
    repositories: list[str] = field(default_factory=list)
    permissions: dict[tuple[str, str], str] = field(default_factory=dict)
    default_branches: dict[str, str] = field(default_factory=dict)
    refs: dict[tuple[str, str], str] = field(default_factory=dict)
    branch_list: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    tag_list: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    reachable: set[tuple[str, str, str]] = field(default_factory=set)
    compared: dict[tuple[str, str, str], str] = field(default_factory=dict)
    files: dict[tuple[str, str, str], bytes | str] = field(default_factory=dict)
    tarballs: dict[tuple[str, str], bytes] = field(default_factory=dict)
    fail: dict[str, tuple[int, dict[str, str]]] = field(default_factory=dict)
    hold_until: int = 0
    held: str = ""
    delay: float = 0.0
    drip: float = 0.0
    drip_size: int = 1
    cut_short: bool = False
    expires_at: str | None = None
    requests: list[Request] = field(default_factory=list)
    most_at_once: int = 0
    in_flight: int = field(default=0, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    gate: threading.Condition = field(init=False, repr=False)
    _installation_tokens: set[str] = field(default_factory=set, repr=False)
    _issued: int = field(default=0, repr=False)
    _minted: list[str] = field(default_factory=list, repr=False)
    _user_tokens: dict[str, tuple[int, str]] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.gate = threading.Condition(self.lock)

    def accept_installation_token(self, token: str) -> None:
        """Make `token` one that the fake takes as an installation token."""
        with self.lock:
            self._installation_tokens.add(token)

    def issued_tokens(self) -> list[str]:
        """The installation tokens the fake has handed out, in the order it did, whether or
        not it takes them still."""
        with self.lock:
            return list(self._minted)

    def revoke_installation_tokens(self) -> None:
        """Refuse every installation token handed out so far, as GitHub does once the App is
        uninstalled. A token handed out later is new, and taken."""
        with self.lock:
            self._installation_tokens.clear()

    def answer(self, request: Request) -> Answer:
        with self.lock:
            failure = self.fail.get(request.path)
            if failure is not None:
                status, headers = failure
                return status, headers, "<html>GitHub is having a moment</html>"
            return self._route(request)

    def _bearer(self, request: Request) -> str:
        headers = {name.lower(): value for name, value in request.headers.items()}
        return headers.get("authorization", "").removeprefix("Bearer ")

    def _route(self, request: Request) -> Answer:
        parts = [unquote(part) for part in request.path.split("/")[1:]]
        match request.method, parts:
            case "POST", ["app-manifests", code, "conversions"]:
                app = self.apps.get(code)
                return (201, {}, app) if app is not None else _not_found()
            case "POST", ["login", "oauth", "access_token"]:
                return self._sign_in(request)
            case "GET", ["user"]:
                user = self._user_tokens.get(self._bearer(request))
                if user is None:
                    return _unauthorised()
                return 200, {}, {"id": user[0], "login": user[1]}
            case "GET", ["app", "installations", number]:
                if not _signed_by_the_app(self._bearer(request)):
                    return _unauthorised()
                found = self.installations.get(_number(number))
                return (200, {}, found) if found is not None else _not_found()
            case "POST", ["app", "installations", number, "access_tokens"]:
                if not _signed_by_the_app(self._bearer(request)):
                    return _unauthorised()
                if _number(number) not in self.installations:
                    return _not_found()
                self._issued += 1
                token = f"ghs_fake_{self._issued}"
                self._installation_tokens.add(token)
                self._minted.append(token)
                hour = datetime.now(UTC) + timedelta(hours=1)
                expires = self.expires_at or hour.strftime("%Y-%m-%dT%H:%M:%SZ")
                return 201, {}, {"token": token, "expires_at": expires}
        if request.method == "GET" and parts[:1] == ["codeload"]:
            match parts:
                case ["codeload", owner, name, "legacy.tar.gz", commit]:
                    data = self.tarballs.get((f"{owner}/{name}", commit))
                    return (200, {}, data) if data is not None else _not_found()
            return _not_found()
        if self._bearer(request) not in self._installation_tokens:
            return _unauthorised()
        match request.method, parts:
            case "GET", ["user", number]:
                login = self.logins.get(_number(number))
                return (200, {}, {"id": _number(number), "login": login}) if login else _not_found()
            case "GET", ["orgs", org, "memberships", login]:
                member = self.members.get((org, login))
                return (200, {}, member) if member is not None else _not_found()
            case "GET", ["orgs", org, "teams", team, "memberships", login]:
                state = self.teams.get((org, team, login))
                return (200, {}, {"state": state}) if state is not None else _not_found()
            case "GET", ["installation", "repositories"]:
                return 200, {}, self._page(request.query)
            case "GET", ["repos", owner, name, "collaborators", login, "permission"]:
                permission = self.permissions.get((f"{owner}/{name}", login))
                if permission is None:
                    return _not_found()
                return 200, {}, {"permission": permission}
            case "GET", ["repos", owner, name]:
                branch = self.default_branches.get(f"{owner}/{name}")
                return (200, {}, {"default_branch": branch}) if branch else _not_found()
            case "GET", ["repos", owner, name, "commits", ref]:
                sha = self.refs.get((f"{owner}/{name}", ref))
                return (200, {}, {"sha": sha}) if sha else _not_found()
            case "GET", ["repos", owner, name, ("branches" | "tags") as kind]:
                listed = self.branch_list if kind == "branches" else self.tag_list
                return 200, {}, self._named(listed.get(f"{owner}/{name}", []), request.query)
            case "GET", ["repos", owner, name, "compare", span]:
                base, _, head = span.partition("...")
                return 200, {}, {"status": self._compare(f"{owner}/{name}", base, head)}
            case "GET", ["repos", owner, name, "contents", path]:
                ref = parse_qs(request.query).get("ref", [""])[0]
                held = self.files.get((f"{owner}/{name}", ref, path))
                if held is None:
                    return _not_found()
                if held == "large":
                    # GitHub sends a file of 1 to 100 MB only to a request for the raw or the
                    # object media type, and answers 403 to the default one.
                    accept = {k.lower(): v for k, v in request.headers.items()}.get("accept", "")
                    if "object" not in accept:
                        return 403, {}, {"message": "This API returns blobs up to 1 MB"}
                    return 200, {}, {"type": "file", "encoding": "none", "content": ""}
                if isinstance(held, str):
                    return 200, {}, {"type": held, "entries": []}
                wrapped = textwrap.fill(base64.b64encode(held).decode(), 60)
                return 200, {}, {"type": "file", "encoding": "base64", "content": wrapped + "\n"}
            case "GET", ["repos", owner, name, "tarball", commit]:
                if (f"{owner}/{name}", commit) not in self.tarballs:
                    return _not_found()
                address = f"{self.url}/codeload/{owner}/{name}/legacy.tar.gz/{commit}"
                return 302, {"Location": address}, ""
        return _not_found()

    def _compare(self, repository: str, base: str, head: str) -> str:
        triple = (repository, base, head)
        if triple in self.compared:
            return self.compared[triple]
        if triple in self.reachable:
            return "identical" if base == head else "behind"
        return "diverged"

    def _named(self, pairs: list[tuple[str, str]], query: str) -> list[dict[str, Any]]:
        asked = parse_qs(query)
        size = int(asked.get("per_page", ["30"])[0])
        page = int(asked.get("page", ["1"])[0])
        return [
            {"name": name, "commit": {"sha": sha}}
            for name, sha in pairs[(page - 1) * size :][:size]
        ]

    def _sign_in(self, request: Request) -> Answer:
        code = parse_qs(request.body).get("code", [""])[0]
        user = self.users.get(code)
        if user is None:
            return 200, {}, {"error": "bad_verification_code"}
        token = f"ghu_fake_{code}"
        self._user_tokens[token] = user
        self.logins[user[0]] = user[1]
        return 200, {}, {"access_token": token, "token_type": "bearer"}

    def _page(self, query: str) -> dict[str, Any]:
        asked = parse_qs(query)
        size = int(asked.get("per_page", ["30"])[0])
        page = int(asked.get("page", ["1"])[0])
        names = self.repositories[(page - 1) * size : page * size]
        return {
            "total_count": len(self.repositories),
            "repositories": [{"full_name": name} for name in names],
        }


def _number(text: str) -> int:
    return int(text) if text.isdigit() else -1


def _signed_by_the_app(token: str) -> bool:
    """Whether `token` is a JWT that the test key's private half signed."""
    try:
        header, claims, signature = token.split(".")
        padded = signature + "=" * (-len(signature) % 4)
        _private_key().public_key().verify(
            base64.urlsafe_b64decode(padded),
            f"{header}.{claims}".encode("ascii"),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except (ValueError, InvalidSignature):
        return False
    return True


class _Handler(BaseHTTPRequestHandler):
    server: "_Server"

    def log_message(self, format: str, *args: object) -> None:
        """Keep the test output quiet."""

    def _serve(self) -> None:
        fake = self.server.fake
        split = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode() if length else ""
        request = Request(self.command, split.path, split.query, dict(self.headers.items()), body)
        with fake.lock:
            fake.requests.append(request)
            fake.in_flight += 1
            fake.most_at_once = max(fake.most_at_once, fake.in_flight)
            fake.gate.notify_all()
        try:
            self._answer(fake, request)
        finally:
            with fake.lock:
                fake.in_flight -= 1

    def _answer(self, fake: FakeGitHub, request: Request) -> None:
        if fake.hold_until and request.path.endswith(fake.held):
            with fake.gate:
                fake.gate.wait_for(
                    lambda: fake.most_at_once >= fake.hold_until or self.server.closing.is_set(),
                    timeout=HOLD_LIMIT,
                )
        if fake.delay:
            self.server.closing.wait(fake.delay)
        status, headers, payload = fake.answer(request)
        if isinstance(payload, bytes):
            data, kind = payload, "application/x-gzip"
        elif isinstance(payload, str):
            data, kind = payload.encode(), "text/html"
        else:
            data, kind = json.dumps(payload).encode(), "application/json; charset=utf-8"
        declared = len(data)
        if fake.cut_short and isinstance(payload, bytes):
            data = data[: declared // 2]
        try:
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(declared))
            self.end_headers()
            if fake.drip:
                for index in range(0, len(data), fake.drip_size):
                    self.wfile.write(data[index : index + fake.drip_size])
                    self.wfile.flush()
                    if self.server.closing.wait(fake.drip):
                        break
            else:
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client gave up on a slow answer

    do_GET = _serve
    do_POST = _serve


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    fake: FakeGitHub
    closing: threading.Event


@contextmanager
def github_fake() -> Iterator[FakeGitHub]:
    """Run a fake GitHub on a free port of 127.0.0.1 for the length of a test."""
    server = _Server(("127.0.0.1", 0), _Handler)
    server.closing = threading.Event()
    server.fake = fake = FakeGitHub(url=f"http://127.0.0.1:{server.server_address[1]}")
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield fake
    finally:
        server.closing.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def client_for(fake: FakeGitHub, timeout: float = 2.0) -> GitHub:
    """A client whose API, web, and codeload addresses are all the fake."""
    return GitHub(fake.url, fake.url, codeload=f"{fake.url}/codeload", timeout=timeout)


def new_app(code: str, *, organisation: bool) -> dict[str, Any]:
    """What GitHub answers when it converts a manifest code into an App."""
    owner = (
        {"id": 9001, "login": "Negroni-Venture-Studios", "type": "Organization"}
        if organisation
        else {"id": 583231, "login": "octocat", "type": "User"}
    )
    return {
        "id": 4242,
        "slug": "footfall-test",
        "client_id": "Iv23liClient",
        "client_secret": "s3cret-client",
        "webhook_secret": f"hook-{code}",
        "pem": test_key(),
        "owner": owner,
        "html_url": "https://github.com/apps/footfall-test",
    }


def signature_for(secret: str, body: bytes) -> str:
    """The `X-Hub-Signature-256` header GitHub would send for this body."""
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
