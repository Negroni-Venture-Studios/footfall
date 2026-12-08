"""Talking to GitHub as the Footfall GitHub App.

The App proves who it is with a short-lived token that it signs with its private key.
`GitHub` makes every call the orchestrator needs, synchronously. A call either gives its
answer or raises `GitHubUnavailable` (try again later) or `GitHubRefused` (GitHub said no).
No error carries a token, a code, or a secret: each names its route's template only.
"""

import base64
import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

__all__ = [
    "API",
    "API_VERSION",
    "MOST_PAGES",
    "TIMEOUT",
    "WEB",
    "GitHub",
    "GitHubError",
    "GitHubRefused",
    "GitHubUnavailable",
    "Installation",
    "Membership",
    "NewApp",
    "app_token",
]

API: Final = "https://api.github.com"
WEB: Final = "https://github.com"
API_VERSION: Final = "2026-03-10"
TIMEOUT: Final = 10.0
MOST_PAGES: Final = 100
_PAGE_SIZE: Final = 100
_log = logging.getLogger(__name__)
_PLACE: Final = re.compile(r"\{\w+\}")
_MAX_ANSWER = 4 * 1024 * 1024  # bytes; a module variable so that a test can lower it


_BAD_KEY = "the GitHub App's private key must be an unencrypted RSA private key in PEM"


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _part(value: dict[str, Any]) -> str:
    return _encode(json.dumps(value, separators=(",", ":")).encode())


def app_token(client_id: str, private_key: str, now: float) -> str:
    """The App's RS256 token: it starts a minute ago, for clock drift, and lasts ten minutes.

    `private_key` is the PEM text GitHub gave. `now` is seconds since the epoch. A key that
    is not an unencrypted RSA private key in PEM raises `ValueError`. The message never
    quotes the key.
    """
    try:
        key = serialization.load_pem_private_key(private_key.encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise ValueError(_BAD_KEY) from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError(_BAD_KEY)
    header = _part({"alg": "RS256", "typ": "JWT"})
    claims = _part({"iat": int(now) - 60, "exp": int(now) + 540, "iss": client_id})
    signed = f"{header}.{claims}"
    signature = key.sign(signed.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{signed}.{_encode(signature)}"


class GitHubError(Exception):
    """A call to GitHub did not give an answer to use."""


class GitHubUnavailable(GitHubError):
    """GitHub did not answer, answered too slowly, or answered with something unusable.

    That includes a 5xx, a 429, a rate limit, and an answer that is not the JSON expected.
    Trying again later may work.
    """


class GitHubRefused(GitHubError):
    """GitHub answered, and the answer was no. `status` is its HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class NewApp:
    """What GitHub gives when it turns a manifest's code into an App."""

    id: int
    slug: str
    client_id: str
    client_secret: str = field(repr=False)
    pem: str = field(repr=False)
    webhook_secret: str | None = field(repr=False)
    owner_id: int
    owner_login: str
    organisation: bool
    html_url: str


@dataclass(frozen=True)
class Installation:
    """An installation as GitHub has it now: `suspended` is whether it has a `suspended_at`."""

    id: int
    app_id: int
    account_id: int
    account_login: str
    suspended: bool = False


@dataclass(frozen=True)
class Membership:
    state: str
    role: str


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError("not text")
    return value


def _optional_text(value: Any) -> str | None:
    """Text, or `None` for null or empty. Anything else is not text."""
    if value is None or value == "":
        return None
    return _text(value)


def _number(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError("not a number")
    return value


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect, since a followed one would carry the token to another host."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class GitHub:
    """A synchronous client for the calls the orchestrator makes.

    `api` and `web` are GitHub's two addresses, which a test points at its fake. Every
    token goes in an `Authorization: Bearer` header and nowhere else.
    """

    def __init__(self, api: str = API, web: str = WEB, *, timeout: float = TIMEOUT) -> None:
        self._api = api.rstrip("/")
        self._web = web.rstrip("/")
        self._timeout = timeout
        # No proxy from the environment: it could reroute a call that carries a token.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())

    def convert_manifest(self, code: str) -> NewApp:
        def parse(data: Any) -> NewApp:
            owner = data["owner"]
            return NewApp(
                id=_number(data["id"]),
                slug=_text(data["slug"]),
                client_id=_text(data["client_id"]),
                client_secret=_text(data["client_secret"]),
                pem=_text(data["pem"]),
                webhook_secret=_optional_text(data.get("webhook_secret")),
                owner_id=_number(owner["id"]),
                owner_login=_text(owner["login"]),
                organisation=owner["type"] == "Organization",
                html_url=_text(data["html_url"]),
            )

        return self._call(
            "POST", "/app-manifests/{code}/conversions", [code], parse, base=self._api
        )

    def user_token(
        self, client_id: str, client_secret: str, code: str, verifier: str, redirect_uri: str
    ) -> str:
        route = "/login/oauth/access_token"

        def parse(data: Any) -> str:
            if "error" in data:
                raise GitHubRefused(400, f"GitHub answered 400 to POST {route}")
            return _text(data["access_token"])

        form = {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
        }
        return self._call("POST", route, [], parse, base=self._web, form=form)

    def user(self, token: str) -> tuple[int, str]:
        def parse(data: Any) -> tuple[int, str]:
            return _number(data["id"]), _text(data["login"])

        return self._call("GET", "/user", [], parse, token=token)

    def user_by_id(self, token: str, person_id: int) -> str:
        """The login that GitHub's account `person_id` has now. A 404, an account GitHub no
        longer has, is refused."""

        def parse(data: Any) -> str:
            return _text(data["login"])

        return self._call("GET", "/user/{id}", [str(person_id)], parse, token=token)

    def installation(self, app_jwt: str, installation_id: int) -> Installation:
        def parse(data: Any) -> Installation:
            # GitHub gives `suspended_at` as a time, or null when the installation is not
            # suspended.
            suspended_at = data.get("suspended_at")
            return Installation(
                id=_number(data["id"]),
                app_id=_number(data["app_id"]),
                account_id=_number(data["account"]["id"]),
                account_login=_text(data["account"]["login"]),
                suspended=suspended_at is not None and _text(suspended_at) != "",
            )

        return self._call(
            "GET", "/app/installations/{id}", [str(installation_id)], parse, token=app_jwt
        )

    def installation_token(self, app_jwt: str, installation_id: int) -> tuple[str, datetime]:
        def parse(data: Any) -> tuple[str, datetime]:
            expires = datetime.fromisoformat(_text(data["expires_at"]))
            if expires.tzinfo is None:
                raise ValueError("no time zone")
            return _text(data["token"]), expires

        return self._call(
            "POST",
            "/app/installations/{id}/access_tokens",
            [str(installation_id)],
            parse,
            token=app_jwt,
        )

    def membership(self, token: str, org: str, login: str) -> Membership | None:
        def parse(data: Any) -> Membership | None:
            if data is None:
                return None
            return Membership(state=_text(data["state"]), role=_text(data["role"]))

        return self._call(
            "GET",
            "/orgs/{org}/memberships/{login}",
            [org, login],
            parse,
            token=token,
            absent_ok=True,
        )

    def on_team(self, token: str, org: str, team: str, login: str) -> bool:
        def parse(data: Any) -> bool:
            return data is not None and _text(data["state"]) == "active"

        return self._call(
            "GET",
            "/orgs/{org}/teams/{team}/memberships/{login}",
            [org, team, login],
            parse,
            token=token,
            absent_ok=True,
        )

    def repositories(self, token: str) -> list[str]:
        def parse(data: Any) -> list[str]:
            return [_text(entry["full_name"]) for entry in data["repositories"]]

        found: list[str] = []
        for page in range(1, MOST_PAGES + 1):
            names = self._call(
                "GET",
                "/installation/repositories",
                [],
                parse,
                token=token,
                query=f"per_page={_PAGE_SIZE}&page={page}",
            )
            found.extend(names)
            if len(names) < _PAGE_SIZE:
                break
        else:
            _log.warning(
                "The installation may have more repositories than Footfall reads; "
                "it read %d, the most it reads.",
                len(found),
            )
        return found

    def permission(self, token: str, repository: str, login: str) -> str:
        route = "/repos/{owner}/{name}/collaborators/{login}/permission"
        owner, slash, name = repository.partition("/")
        if not slash or "/" in name:
            raise GitHubRefused(400, f"not an owner and a name in {route}")

        def parse(data: Any) -> str:
            return "none" if data is None else _text(data["permission"])

        return self._call("GET", route, [owner, name, login], parse, token=token, absent_ok=True)

    def _call[T](
        self,
        method: str,
        route: str,
        values: list[str],
        parse: Callable[[Any], T],
        *,
        token: str | None = None,
        base: str | None = None,
        form: dict[str, str] | None = None,
        query: str = "",
        absent_ok: bool = False,
    ) -> T:
        """Make one call, and give `parse` the JSON that comes back.

        `route` is the template that errors name. Its `{...}` places take `values`, each
        escaped as one path segment. With `absent_ok`, `parse` is given `None` for a 404.
        A `form` is sent as the body, and the call then asks for JSON as the sign-in does.
        """
        if any(value in ("", ".", "..") for value in values):
            raise GitHubRefused(400, f"not a usable name in {route}")
        escaped = iter(urllib.parse.quote(value, safe="") for value in values)
        path = _PLACE.sub(lambda _: next(escaped), route)
        url = (base or self._api) + path + (f"?{query}" if query else "")
        headers = {"User-Agent": "Footfall"}
        data = None
        if form is not None:
            headers["Accept"] = "application/json"
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = urllib.parse.urlencode(form).encode()
        else:
            headers["Accept"] = "application/vnd.github+json"
            headers["X-GitHub-Api-Version"] = API_VERSION
        named = f"{method} {route}"
        if token is not None:
            if not (token.isascii() and token.isprintable()):
                raise GitHubRefused(400, f"GitHub was not given a usable token for {named}")
            headers["Authorization"] = f"Bearer {token}"
        # The addresses are the constructor's, never a caller's, so the scheme is http(s).
        request = urllib.request.Request(  # noqa: S310
            url, data=data, headers=headers, method=method
        )
        body = self._send(request, named, absent_ok)
        # Each error is raised outside the `except` that saw its cause, so that it carries
        # no `__context__`: that could hold a request's URL or the answer's body.
        try:
            result = parse(None if body is None else json.loads(body))
        except (KeyError, TypeError, ValueError, AttributeError):
            failure = GitHubUnavailable(f"GitHub's answer to {named} was not the JSON expected")
        else:
            return result
        raise failure

    def _send(self, request: urllib.request.Request, named: str, absent_ok: bool) -> bytes | None:
        """The answer's body, or `None` for a 404 that `absent_ok` allows.

        The whole answer, not each read of it, has `timeout` seconds to arrive.
        """
        deadline = time.monotonic() + self._timeout
        failure: GitHubError
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                body = b""
                while chunk := response.read1(65536):
                    body += chunk
                    if len(body) > _MAX_ANSWER:
                        failure = GitHubUnavailable(f"GitHub's answer to {named} was too large")
                        break
                    if time.monotonic() > deadline:
                        failure = GitHubUnavailable(f"GitHub was too slow to answer {named}")
                        break
                else:
                    return body
        except urllib.error.HTTPError as answer:
            status, headers = answer.code, answer.headers
            answer.close()
            if status == 404 and absent_ok:
                return None
            limited = status == 403 and (
                headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers
            )
            if status >= 500 or status == 429 or limited:
                failure = GitHubUnavailable(f"GitHub answered {status} to {named}")
            else:
                failure = GitHubRefused(status, f"GitHub answered {status} to {named}")
        except (OSError, http.client.HTTPException):
            failure = GitHubUnavailable(f"GitHub did not answer {named}")
        raise failure
