"""Talking to GitHub as the Footfall GitHub App.

The App proves who it is with a short-lived token that it signs with its private key.
`GitHub` makes every call the orchestrator needs, synchronously. A call either gives its
answer or raises `GitHubUnavailable` (try again later) or `GitHubRefused` (GitHub said no).
No error carries a token, a code, or a secret: each names its route's template only.
"""

import base64
import contextlib
import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, BinaryIO, Final, cast

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

__all__ = [
    "API",
    "API_VERSION",
    "CODELOAD",
    "MOST_PAGES",
    "REPOSITORY_PATTERN",
    "TARBALL_DEADLINE",
    "TARBALL_READ_TIMEOUT",
    "TIMEOUT",
    "WEB",
    "AnswerTooLarge",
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
CODELOAD: Final = "https://codeload.github.com"
API_VERSION: Final = "2026-03-10"
TIMEOUT: Final = 10.0
# A tarball is large, so each of its reads waits longer than an API call does, and the whole
# download has a longer deadline. Module variables, so that a test can lower them.
TARBALL_READ_TIMEOUT = 30.0  # seconds that one read of the tarball waits
TARBALL_DEADLINE = 300.0  # seconds from the first request to the last read
MOST_PAGES: Final = 100
# A repository's owner and name. The name is not `.` or `..`, which no repository has and
# `GitHub._call` refuses.
REPOSITORY_PATTERN: Final = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}"
)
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


class AnswerTooLarge(GitHubUnavailable):
    """GitHub's answer was longer than Footfall reads."""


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


def _sha(value: Any) -> str:
    """A full commit SHA: 40 lower-case hex digits."""
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{40}", value) is None:
        raise TypeError("not a commit SHA")
    return value


def _owner_and_name(repository: str, route: str) -> tuple[str, str]:
    owner, slash, name = repository.partition("/")
    if not slash or "/" in name:
        raise GitHubRefused(400, f"not an owner and a name in {route}")
    return owner, name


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

    `api`, `web`, and `codeload` are GitHub's three addresses, which a test points at its
    fake. Every token goes in an `Authorization: Bearer` header and nowhere else.
    """

    def __init__(
        self,
        api: str = API,
        web: str = WEB,
        *,
        codeload: str = CODELOAD,
        timeout: float = TIMEOUT,
    ) -> None:
        self._api = api.rstrip("/")
        self._web = web.rstrip("/")
        self._codeload = codeload.rstrip("/")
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
        owner, name = _owner_and_name(repository, route)

        def parse(data: Any) -> str:
            return "none" if data is None else _text(data["permission"])

        return self._call("GET", route, [owner, name, login], parse, token=token, absent_ok=True)

    def default_branch(self, token: str, repository: str) -> str | None:
        """The repository's default branch, or `None` where the App cannot see it."""
        route = "/repos/{owner}/{name}"
        owner, name = _owner_and_name(repository, route)

        def parse(data: Any) -> str | None:
            return None if data is None else _text(data["default_branch"])

        return self._call("GET", route, [owner, name], parse, token=token, absent_ok=True)

    def commit(self, token: str, repository: str, ref: str) -> str | None:
        """The 40-hex SHA that `ref` names, or `None` where GitHub has no such commit.

        `ref` is a branch, a tag, a full ref such as `refs/heads/x`, or a SHA. GitHub answers
        404 or 422 for a name it does not know, and 409 for an empty repository.
        """
        route = "/repos/{owner}/{name}/commits/{ref}"
        owner, name = _owner_and_name(repository, route)

        def parse(data: Any) -> str | None:
            return None if data is None else _sha(data["sha"])

        try:
            return self._call("GET", route, [owner, name, ref], parse, token=token, absent_ok=True)
        except GitHubRefused as refused:
            if refused.status not in (409, 422):
                raise
        return None

    def branches(
        self, token: str, repository: str, *, most_pages: int | None = None
    ) -> list[tuple[str, str]]:
        """Each branch's name and its head commit's SHA, from at most `most_pages` pages of
        100 (`MOST_PAGES` unless given)."""
        return self._named(token, repository, "/repos/{owner}/{name}/branches", most_pages)

    def tags(
        self, token: str, repository: str, *, most_pages: int | None = None
    ) -> list[tuple[str, str]]:
        """Each tag's name and its commit's SHA, from at most `most_pages` pages of 100
        (`MOST_PAGES` unless given)."""
        return self._named(token, repository, "/repos/{owner}/{name}/tags", most_pages)

    def _named(
        self, token: str, repository: str, route: str, most_pages: int | None
    ) -> list[tuple[str, str]]:
        owner, name = _owner_and_name(repository, route)

        def parse(data: Any) -> list[tuple[str, str]]:
            return [(_text(entry["name"]), _sha(entry["commit"]["sha"])) for entry in data]

        found: list[tuple[str, str]] = []
        for page in range(1, (MOST_PAGES if most_pages is None else most_pages) + 1):
            entries = self._call(
                "GET",
                route,
                [owner, name],
                parse,
                token=token,
                query=f"per_page={_PAGE_SIZE}&page={page}",
            )
            found.extend(entries)
            if len(entries) < _PAGE_SIZE:
                break
        else:
            _log.warning(
                "The repository may have more of %s than Footfall reads; "
                "it read %d, the most it was asked to read.",
                route.rsplit("/", 1)[1],
                len(found),
            )
        return found

    def reaches(self, token: str, repository: str, base: str, head: str) -> bool:
        """Whether `head` is on `base`'s history: `head` is behind `base`, or the same commit.

        An answer too large to read has commits that `base` lacks, so it is not.
        """
        route = "/repos/{owner}/{name}/compare/{base}...{head}"
        owner, name = _owner_and_name(repository, route)

        def parse(data: Any) -> bool:
            return data is not None and _text(data["status"]) in ("behind", "identical")

        try:
            return self._call(
                "GET",
                route,
                [owner, name, base, head],
                parse,
                token=token,
                query="per_page=1",
                absent_ok=True,
            )
        except AnswerTooLarge:
            return False

    def file(self, token: str, repository: str, path: str, ref: str) -> bytes | None:
        """The file at `path` as it is at `ref`, or `None` for a 404 and for what is not a file.

        The contents API answers a symlink to a file in the repository with that file's
        content, so such a symlink reads as the file here. The object media type is asked for
        because GitHub answers 403 to a file of 1 to 100 MB without it, and a file over 1 MiB
        then comes with no content, which is `AnswerTooLarge`.
        """
        return self._contents(token, repository, path, urllib.parse.urlencode({"ref": ref}))

    def has_file(self, token: str, repository: str, path: str) -> bool:
        """Whether there is a file at `path` on the repository's default branch, which the
        contents API answers when it is given no ref. A 404 and a folder are false."""
        return self._contents(token, repository, path, "") is not None

    def _contents(self, token: str, repository: str, path: str, query: str) -> bytes | None:
        route = "/repos/{owner}/{name}/contents/{path}"
        owner, name = _owner_and_name(repository, route)

        def parse(data: Any) -> bytes | None:
            if not isinstance(data, dict) or _text(data["type"]) != "file":
                return None
            if _text(data["encoding"]) == "none":
                # GitHub leaves the content out of a file over 1 MiB.
                raise AnswerTooLarge(f"The file in GET {route} is too large for GitHub to send")
            if _text(data["encoding"]) != "base64":
                raise ValueError("not base64")
            return base64.b64decode(_text(data["content"]), validate=False)

        return self._call(
            "GET",
            route,
            [owner, name, path],
            parse,
            token=token,
            query=query,
            absent_ok=True,
            accept="application/vnd.github.object+json",
        )

    @contextlib.contextmanager
    def open_tarball(self, token: str, repository: str, commit: str) -> Iterator[BinaryIO]:
        """The commit's files as a gzipped tarball, streamed.

        GitHub answers with a redirect to its codeload host. The redirect is followed once, to
        that host only, and without the token. A read waits at most `TARBALL_READ_TIMEOUT`
        seconds, and a read after `TARBALL_DEADLINE` seconds from the first request raises
        `GitHubUnavailable`. The address that the redirect names may carry a token of its own
        for a private repository, so no error, log line, or exception's cause ever holds it.
        """
        route = "/repos/{owner}/{name}/tarball/{commit}"
        owner, name = _owner_and_name(repository, route)
        deadline = time.monotonic() + TARBALL_DEADLINE
        named = f"GET {route}"
        escaped = [urllib.parse.quote(part, safe="") for part in (owner, name, commit)]
        if any(part in ("", ".", "..") for part in escaped):
            raise GitHubRefused(400, f"not a usable name in {route}")
        if not (token.isascii() and token.isprintable()):
            raise GitHubRefused(400, f"GitHub was not given a usable token for {named}")
        first = urllib.request.Request(  # noqa: S310
            self._api + "/repos/{}/{}/tarball/{}".format(*escaped),
            headers={
                "User-Agent": "Footfall",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "Authorization": f"Bearer {token}",
            },
            method="GET",
        )
        location = self._redirect(first, named)
        if time.monotonic() > deadline:
            raise GitHubUnavailable(f"GitHub was too slow to answer {named}")
        response = self._download(location, f"{named} on codeload")
        try:
            yield cast(BinaryIO, _Deadlined(response, deadline, named))
        finally:
            response.close()

    def _redirect(self, request: urllib.request.Request, named: str) -> str:
        """Where GitHub redirects `request`, if it is to the codeload host."""
        failure: GitHubError
        try:
            with self._opener.open(request, timeout=self._timeout):
                failure = GitHubUnavailable(f"GitHub's answer to {named} was not a redirect")
        except urllib.error.HTTPError as answer:
            status, headers = answer.code, answer.headers
            location = headers.get("Location") or ""
            answer.close()
            if status == 302 and location.startswith(self._codeload + "/"):
                return location
            if status == 302:
                failure = GitHubRefused(
                    302, f"GitHub redirected {named} to an address not followed"
                )
            else:
                failure = _failure(status, headers, named)
        except (OSError, http.client.HTTPException):
            failure = GitHubUnavailable(f"GitHub did not answer {named}")
        raise failure

    def _download(self, location: str, named: str) -> http.client.HTTPResponse:
        """The 200 answer at `location`, which is asked for with no token."""
        request = urllib.request.Request(  # noqa: S310
            location, headers={"User-Agent": "Footfall"}, method="GET"
        )
        failure: GitHubError
        try:
            response = self._opener.open(request, timeout=TARBALL_READ_TIMEOUT)
        except urllib.error.HTTPError as answer:
            status, headers = answer.code, answer.headers
            answer.close()
            failure = _failure(status, headers, named)
        except (OSError, ValueError, http.client.HTTPException):
            # A ValueError is an address that http.client cannot encode.
            failure = GitHubUnavailable(f"GitHub did not answer {named}")
        else:
            if response.status == 200:
                return cast(http.client.HTTPResponse, response)
            response.close()
            failure = GitHubRefused(
                response.status, f"GitHub answered {response.status} to {named}"
            )
        raise failure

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
        accept: str | None = None,
    ) -> T:
        """Make one call, and give `parse` the JSON that comes back.

        `route` is the template that errors name. Its `{...}` places take `values`, each
        escaped as one path segment. With `absent_ok`, `parse` is given `None` for a 404.
        A `form` is sent as the body, and the call then asks for JSON as the sign-in does.
        `accept` replaces the default media type of a call without a form.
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
            headers["Accept"] = accept or "application/vnd.github+json"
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
                        failure = AnswerTooLarge(f"GitHub's answer to {named} was too large")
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
            failure = _failure(status, headers, named)
        except (OSError, http.client.HTTPException):
            failure = GitHubUnavailable(f"GitHub did not answer {named}")
        raise failure


def _failure(status: int, headers: Any, named: str) -> GitHubError:
    """The error for an HTTP error `status`: a 5xx, a 429 or a rate limit may pass by itself."""
    limited = status == 403 and (
        headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers
    )
    if status >= 500 or status == 429 or limited:
        return GitHubUnavailable(f"GitHub answered {status} to {named}")
    return GitHubRefused(status, f"GitHub answered {status} to {named}")


class _Deadlined:
    """A tarball's answer, whose every read checks the download's deadline.

    It supports `read`, `read1`, `readable`, and `close`, which is all that `tarfile`'s
    stream mode and `gzip` use. A read with a size gives what one read of the socket gives,
    which may be fewer bytes than asked: a read that waited for every byte could outlast the
    deadline on a slow server. A read with no size, or a negative one, reads to the end, with
    the deadline checked between its reads. A read that fails, or that finishes after the
    deadline, raises `GitHubUnavailable`. The error is raised outside the `except` that saw
    the cause, so it carries no address.
    """

    def __init__(self, response: http.client.HTTPResponse, deadline: float, named: str) -> None:
        self._response = response
        self._deadline = deadline
        self._named = named

    def readable(self) -> bool:
        return True

    def read(self, size: int | None = -1) -> bytes:
        if size is not None and size >= 0:
            return self.read1(size)
        body = b""
        while chunk := self.read1(65536):
            body += chunk
        return body

    def read1(self, size: int = -1) -> bytes:
        return self._once(self._response.read1, 65536 if size < 0 else size)

    def close(self) -> None:
        self._response.close()

    def _once(self, read: Callable[[int], bytes], size: int) -> bytes:
        failure: GitHubError
        if time.monotonic() > self._deadline:
            failure = GitHubUnavailable(f"GitHub was too slow to send {self._named}")
        else:
            try:
                data = read(size)
            except (OSError, http.client.HTTPException):
                failure = GitHubUnavailable(f"GitHub did not finish sending {self._named}")
            else:
                if time.monotonic() > self._deadline:
                    failure = GitHubUnavailable(f"GitHub was too slow to send {self._named}")
                # http.client gives b"" for a body that ends before its Content-Length, with
                # no IncompleteRead, so a download cut short would read as a clean end.
                elif not data and size > 0 and (getattr(self._response, "length", None) or 0) > 0:
                    failure = GitHubUnavailable(f"GitHub did not finish sending {self._named}")
                else:
                    return data
        raise failure
