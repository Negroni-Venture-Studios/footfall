import base64
import http.client
import json
import logging
import socket
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.parse import parse_qs

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from footfall.github import (
    AnswerTooLarge,
    GitHub,
    GitHubRefused,
    GitHubUnavailable,
    Installation,
    Membership,
    _Deadlined,
    app_token,
)
from tests.github_fake import FakeGitHub, client_for, github_fake, new_app, test_key

VERIFIER = "v" * 43
CALLBACK = "https://footfall.example/signin/callback"
ORG = "Negroni-Venture-Studios"

NOW = 1_796_660_000.7  # not a whole second, so that the claims show they are rounded down


def _parts(token: str) -> tuple[dict[str, Any], dict[str, Any], bytes, bytes]:
    header, claims, signature = token.split(".")

    def pad(s: str) -> bytes:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

    return (
        json.loads(pad(header)),
        json.loads(pad(claims)),
        pad(signature),
        f"{header}.{claims}".encode(),
    )


def test_the_apps_token_is_signed_with_rs256_by_its_key() -> None:
    header, _, signature, signed = _parts(app_token("Iv23liClient", test_key(), NOW))
    assert header == {"alg": "RS256", "typ": "JWT"}
    key = serialization.load_pem_private_key(test_key().encode(), None)
    assert isinstance(key, rsa.RSAPrivateKey)
    key.public_key().verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())


def test_the_apps_token_starts_a_minute_ago_and_lasts_ten_minutes() -> None:
    _, claims, _, _ = _parts(app_token("Iv23liClient", test_key(), NOW))
    assert claims == {"iat": 1_796_659_940, "exp": 1_796_660_540, "iss": "Iv23liClient"}


def test_the_apps_token_has_no_padding_and_no_spaces() -> None:
    token = app_token("Iv23liClient", test_key(), NOW)
    assert "=" not in token and " " not in token


# The PEM markers are built in two pieces, so that the detect-private-key hook still guards
# this file against a real key.
BEGIN, END = "-----BEGIN ", "-----END "


@pytest.mark.parametrize(
    "key",
    [
        "not a key",
        # PKCS#8 with an algorithm that cryptography does not know (OID 1.2.3.4).
        BEGIN + "PRIVATE KEY-----\nMBACAQAwBwYDKgMEBQAEAgQA\n" + END + "PRIVATE KEY-----\n",
        # Encrypted: Footfall passes no password.
        BEGIN
        + "ENCRYPTED PRIVATE KEY-----\nMBACAQAwBwYDKgMEBQAEAgQA\n"
        + END
        + "ENCRYPTED PRIVATE KEY-----\n",
    ],
)
def test_a_key_it_cannot_use_is_refused_with_one_message(key: str) -> None:
    with pytest.raises(ValueError, match="unencrypted RSA private key in PEM") as caught:
        app_token("Iv23liClient", key, NOW)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_a_key_that_is_not_an_rsa_private_key_is_refused_without_quoting_it() -> None:
    secret = BEGIN + "PRIVATE KEY-----\nnot-a-real-key-zzz\n" + END + "PRIVATE KEY-----\n"
    with pytest.raises(ValueError) as caught:
        app_token("Iv23liClient", secret, NOW)
    assert "zzz" not in str(caught.value)
    assert caught.value.__cause__ is None


def _installation_token(fake: FakeGitHub) -> str:
    """An installation token from the fake, with the requests that fetched it forgotten."""
    fake.installations[77] = {
        "id": 77,
        "app_id": 4242,
        "account": {"id": 9001, "login": ORG},
    }
    jwt = app_token("Iv23liClient", test_key(), time.time())
    token, _ = client_for(fake).installation_token(jwt, 77)
    fake.requests.clear()
    return token


def _header(headers: dict[str, str], name: str) -> str | None:
    return {key.lower(): value for key, value in headers.items()}.get(name.lower())


def test_a_manifest_code_becomes_the_apps_credentials() -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        app = client_for(fake).convert_manifest("c0de")
        request = fake.requests[-1]
    assert (app.id, app.slug, app.client_id, app.owner_id, app.owner_login, app.organisation) == (
        4242,
        "footfall-test",
        "Iv23liClient",
        9001,
        ORG,
        True,
    )
    assert app.pem == test_key() and app.client_secret == "s3cret-client"
    assert "s3cret" not in repr(app) and "PRIVATE KEY" not in repr(app)
    assert app.webhook_secret == "hook-c0de" and "hook-c0de" not in repr(app)
    assert (request.method, request.path) == ("POST", "/app-manifests/c0de/conversions")
    assert "authorization" not in {name.lower() for name in request.headers}


@pytest.mark.parametrize("value", [None, "", "absent"])
def test_an_app_without_a_webhook_has_no_secret(value: str | None) -> None:
    with github_fake() as fake:
        converted = {**new_app("c0de", organisation=True), "webhook_secret": value}
        if value == "absent":
            del converted["webhook_secret"]
        fake.apps["c0de"] = converted
        app = client_for(fake).convert_manifest("c0de")
    assert app.webhook_secret is None


def test_a_webhook_secret_that_is_not_text_is_unavailable() -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = {**new_app("c0de", organisation=True), "webhook_secret": 123}
        with pytest.raises(GitHubUnavailable):
            client_for(fake).convert_manifest("c0de")


def test_a_personal_apps_owner_is_not_an_organisation() -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=False)
        app = client_for(fake).convert_manifest("c0de")
    assert (app.owner_id, app.owner_login, app.organisation) == (583231, "octocat", False)


def test_every_request_names_the_api_version_and_footfall() -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        client_for(fake).convert_manifest("c0de")
        headers = fake.requests[-1].headers
    assert _header(headers, "Accept") == "application/vnd.github+json"
    assert _header(headers, "X-GitHub-Api-Version") == "2026-03-10"
    assert _header(headers, "User-Agent") == "Footfall"


def test_an_authorised_request_names_the_api_version_and_footfall_too() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        client_for(fake).membership(token, ORG, "octocat")
        headers = fake.requests[-1].headers
    assert _header(headers, "Authorization") == f"Bearer {token}"
    assert _header(headers, "Accept") == "application/vnd.github+json"
    assert _header(headers, "X-GitHub-Api-Version") == "2026-03-10"
    assert _header(headers, "User-Agent") == "Footfall"


def test_the_sign_in_exchange_sends_its_secrets_in_the_body_only() -> None:
    with github_fake() as fake:
        fake.users["abc123"] = (583231, "octocat")
        token = client_for(fake).user_token(
            "Iv23liClient", "s3cret-client", "abc123", VERIFIER, CALLBACK
        )
        request = fake.requests[-1]
    assert token == "ghu_fake_abc123"
    assert request.path == "/login/oauth/access_token" and request.query == ""
    assert _header(request.headers, "Accept") == "application/json"
    assert parse_qs(request.body) == {
        "client_id": ["Iv23liClient"],
        "client_secret": ["s3cret-client"],
        "code": ["abc123"],
        "code_verifier": [VERIFIER],
        "redirect_uri": [CALLBACK],
    }


def test_a_sign_in_code_github_does_not_accept_is_refused() -> None:
    with github_fake() as fake, pytest.raises(GitHubRefused) as refused:
        client_for(fake).user_token("Iv23liClient", "s3cret-client", "nope", VERIFIER, CALLBACK)
    assert refused.value.status == 400
    assert "nope" not in str(refused.value)


def test_a_user_token_names_the_user() -> None:
    with github_fake() as fake:
        fake.users["abc123"] = (583231, "octocat")
        client = client_for(fake)
        token = client.user_token("Iv23liClient", "s3cret-client", "abc123", VERIFIER, CALLBACK)
        assert client.user(token) == (583231, "octocat")
        assert _header(fake.requests[-1].headers, "Authorization") == f"Bearer {token}"
        with pytest.raises(GitHubRefused) as refused:
            client.user("ghu_fake_other")
    assert refused.value.status == 401


def test_an_installation_is_read_with_the_apps_token() -> None:
    with github_fake() as fake:
        fake.installations[77] = {"id": 77, "app_id": 4242, "account": {"id": 9001, "login": ORG}}
        jwt = app_token("Iv23liClient", test_key(), time.time())
        found = client_for(fake).installation(jwt, 77)
        assert _header(fake.requests[-1].headers, "Authorization") == f"Bearer {jwt}"
        with pytest.raises(GitHubRefused) as refused:
            client_for(fake).installation(jwt, 78)
    assert found == Installation(id=77, app_id=4242, account_id=9001, account_login=ORG)
    assert refused.value.status == 404


def test_a_suspended_installation_says_so() -> None:
    with github_fake() as fake:
        fake.installations[77] = {
            "id": 77,
            "app_id": 4242,
            "account": {"id": 9001, "login": ORG},
            "suspended_at": None,
        }
        jwt = app_token("Iv23liClient", test_key(), time.time())
        client = client_for(fake)
        assert client.installation(jwt, 77).suspended is False
        fake.installations[77]["suspended_at"] = "2026-12-07T12:00:00Z"
        assert client.installation(jwt, 77).suspended is True
        fake.installations[77]["suspended_at"] = 7
        with pytest.raises(GitHubUnavailable):
            client.installation(jwt, 77)


def test_a_persons_login_is_read_by_their_id() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.logins[583231] = "octocat-renamed"
        client = client_for(fake)
        assert client.user_by_id(token, 583231) == "octocat-renamed"
        request = fake.requests[-1]
        assert (request.method, request.path) == ("GET", "/user/583231")
        assert _header(request.headers, "Authorization") == f"Bearer {token}"
        with pytest.raises(GitHubRefused) as refused:
            client.user_by_id(token, 9)
    assert refused.value.status == 404
    assert str(refused.value) == "GitHub answered 404 to GET /user/{id}"


def test_a_token_that_is_not_the_apps_is_refused() -> None:
    with github_fake() as fake:
        fake.installations[77] = {"id": 77, "app_id": 4242, "account": {"id": 9001, "login": ORG}}
        with pytest.raises(GitHubRefused) as refused:
            client_for(fake).installation("not.a.jwt", 77)
    assert refused.value.status == 401


def test_each_path_segment_is_escaped() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        client_for(fake).membership(token, "a/../b", "c?d#e%")
        path = fake.requests[-1].path
    assert path == "/orgs/a%2F..%2Fb/memberships/c%3Fd%23e%25"


@pytest.mark.parametrize("segment", ["", ".", ".."])
def test_a_dot_segment_never_reaches_the_wire(segment: str) -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        with pytest.raises(GitHubRefused) as refused:
            client_for(fake).membership(token, segment, "octocat")
        assert fake.requests == []
    assert refused.value.status == 400


def test_a_repository_needs_an_owner_and_a_name() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        for bad in ("norepo", "a/b/c", "/b", "a/"):
            with pytest.raises(GitHubRefused):
                client_for(fake).permission(token, bad, "octocat")
        assert fake.requests == []


def test_a_non_member_has_no_membership() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        assert client_for(fake).membership(token, ORG, "octocat") is None


def test_a_pending_member_has_their_state() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.members[(ORG, "octocat")] = {"state": "pending", "role": "member"}
        found = client_for(fake).membership(token, ORG, "octocat")
    assert found == Membership("pending", "member")


def test_someone_off_the_team_is_not_on_it() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        client = client_for(fake)
        assert client.on_team(token, ORG, "testers", "octocat") is False
        fake.teams[(ORG, "testers", "octocat")] = "pending"
        assert client.on_team(token, ORG, "testers", "octocat") is False
        fake.teams[(ORG, "testers", "octocat")] = "active"
        assert client.on_team(token, ORG, "testers", "octocat") is True
        assert fake.requests[-1].path == f"/orgs/{ORG}/teams/testers/memberships/octocat"


def test_no_permission_on_a_repository_is_none() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        client = client_for(fake)
        assert client.permission(token, f"{ORG}/app", "octocat") == "none"
        fake.permissions[(f"{ORG}/app", "octocat")] = "write"
        assert client.permission(token, f"{ORG}/app", "octocat") == "write"
        assert fake.requests[-1].path == f"/repos/{ORG}/app/collaborators/octocat/permission"


def test_the_repositories_come_from_every_page() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.repositories = [f"{ORG}/r{n}" for n in range(101)]
        found = client_for(fake).repositories(token)
        queries = [r.query for r in fake.requests]
    assert found == fake.repositories
    assert queries == ["per_page=100&page=1", "per_page=100&page=2"]


def test_a_full_last_page_costs_one_more_request() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.repositories = [f"{ORG}/r{n}" for n in range(100)]
        found = client_for(fake).repositories(token)
        queries = [r.query for r in fake.requests]
    assert found == fake.repositories
    assert queries == ["per_page=100&page=1", "per_page=100&page=2"]


def test_the_repositories_stop_at_the_most_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("footfall.github.MOST_PAGES", 2)
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.repositories = [f"{ORG}/r{n}" for n in range(350)]
        found = client_for(fake).repositories(token)
        queries = [r.query for r in fake.requests]
    assert found == fake.repositories[:200]
    assert queries == ["per_page=100&page=1", "per_page=100&page=2"]


def test_an_installations_routes_refuse_a_token_the_fake_did_not_hand_out() -> None:
    with github_fake() as fake, pytest.raises(GitHubRefused) as refused:
        client_for(fake).membership("ghs_fake_1", ORG, "octocat")
    assert refused.value.status == 401


def test_an_installation_token_has_its_expiry() -> None:
    with github_fake() as fake:
        fake.installations[77] = {"id": 77, "app_id": 4242, "account": {"id": 9001, "login": ORG}}
        jwt = app_token("Iv23liClient", test_key(), time.time())
        token, expires = client_for(fake).installation_token(jwt, 77)
        request = fake.requests[-1]
    assert token == "ghs_fake_1"
    assert expires.tzinfo is not None
    ahead = expires - datetime.now(UTC)
    assert timedelta(minutes=58) < ahead < timedelta(minutes=61)
    assert (request.method, request.path) == ("POST", "/app/installations/77/access_tokens")


@pytest.mark.parametrize(
    "status, headers",
    [
        (502, {}),
        (429, {}),
        (403, {"x-ratelimit-remaining": "0"}),
        (403, {"retry-after": "60"}),
    ],
)
def test_a_server_error_or_a_rate_limit_is_unavailable(
    status: int, headers: dict[str, str]
) -> None:
    with github_fake() as fake:
        fake.fail["/user"] = (status, headers)
        with pytest.raises(GitHubUnavailable):
            client_for(fake).user("ghu_fake_x")


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_any_other_answer_outside_2xx_is_refused_with_its_status(status: int) -> None:
    with github_fake() as fake:
        fake.fail["/app/installations/77/access_tokens"] = (status, {"x-ratelimit-remaining": "9"})
        jwt = app_token("Iv23liClient", test_key(), time.time())
        with pytest.raises(GitHubRefused) as refused:
            client_for(fake).installation_token(jwt, 77)
    assert refused.value.status == status


def test_a_redirect_is_refused_and_not_followed() -> None:
    with github_fake() as fake:
        fake.fail["/user"] = (302, {"Location": f"{fake.url}/elsewhere"})
        with pytest.raises(GitHubRefused) as refused:
            client_for(fake).user("ghu_fake_x")
        assert [r.path for r in fake.requests] == ["/user"]
    assert refused.value.status == 302


def test_an_answer_that_is_not_json_is_unavailable() -> None:
    with github_fake() as fake:
        fake.fail["/user"] = (200, {})
        with pytest.raises(GitHubUnavailable):
            client_for(fake).user("ghu_fake_x")


def test_an_answer_of_the_wrong_shape_is_unavailable() -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True) | {"id": "not a number"}
        fake.apps["d0de"] = new_app("d0de", organisation=True) | {"slug": 7}
        for code in ("c0de", "d0de"):
            with pytest.raises(GitHubUnavailable):
                client_for(fake).convert_manifest(code)


def test_an_answer_over_the_limit_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("footfall.github._MAX_ANSWER", 10)
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        with pytest.raises(GitHubUnavailable):
            client_for(fake).convert_manifest("c0de")


def test_a_slow_answer_is_unavailable() -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        fake.delay = 1.0
        with pytest.raises(GitHubUnavailable):
            client_for(fake, timeout=0.2).convert_manifest("c0de")


def test_an_address_that_does_not_answer_is_unavailable() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with pytest.raises(GitHubUnavailable):
        GitHub(url, url, timeout=2.0).convert_manifest("c0de")


def test_a_proxy_in_the_environment_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        assert client_for(fake).convert_manifest("c0de").id == 4242


def test_a_refusal_names_the_route_and_never_a_token_or_code() -> None:
    with github_fake() as fake:
        fake.fail["/app-manifests/c0de-secret/conversions"] = (404, {})
        with pytest.raises(GitHubRefused) as refused:
            client_for(fake).convert_manifest("c0de-secret")
    assert refused.value.status == 404
    _clean(refused.value, "c0de-secret")
    assert str(refused.value) == "GitHub answered 404 to POST /app-manifests/{code}/conversions"


def _clean(error: BaseException, *secrets: str) -> None:
    """The error shows no secret, and carries no other error that might."""
    assert error.__cause__ is None and error.__context__ is None
    for secret in secrets:
        assert secret not in str(error) and secret not in repr(error)
        assert all(secret not in str(arg) for arg in error.args)


def test_a_token_with_a_control_character_is_refused_without_showing_it() -> None:
    with github_fake() as fake:
        for token in ("ghs_secret\r\nX-Evil: 1", "ghs_secret\x00", "ghs_secrét"):
            with pytest.raises(GitHubRefused) as refused:
                client_for(fake).user(token)
            _clean(refused.value, "ghs_secr")
            assert str(refused.value) == "GitHub was not given a usable token for GET /user"
        assert fake.requests == []


def test_an_answer_that_is_not_json_leaves_no_trace_of_the_code() -> None:
    with github_fake() as fake:
        fake.fail["/app-manifests/c0de-secret/conversions"] = (200, {})
        with pytest.raises(GitHubUnavailable) as unavailable:
            client_for(fake).convert_manifest("c0de-secret")
    _clean(unavailable.value, "c0de-secret")


def test_an_answer_of_the_wrong_shape_leaves_no_trace_of_the_body() -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True) | {"id": "s3cret-id"}
        with pytest.raises(GitHubUnavailable) as unavailable:
            client_for(fake).convert_manifest("c0de")
    _clean(unavailable.value, "s3cret", "PRIVATE KEY")


def test_an_address_that_does_not_answer_leaves_no_trace() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with pytest.raises(GitHubUnavailable) as unavailable:
        GitHub(url, url, timeout=2.0).convert_manifest("c0de-secret")
    _clean(unavailable.value, "c0de-secret", str(port))


def test_a_server_error_leaves_no_trace_of_the_code() -> None:
    with github_fake() as fake:
        fake.fail["/app-manifests/c0de-secret/conversions"] = (502, {})
        with pytest.raises(GitHubUnavailable) as unavailable:
            client_for(fake).convert_manifest("c0de-secret")
    _clean(unavailable.value, "c0de-secret")


def test_an_answer_that_drips_in_is_unavailable_at_the_deadline() -> None:
    with github_fake() as fake:
        fake.apps["c0de"] = new_app("c0de", organisation=True)
        fake.drip = 0.05
        started = time.monotonic()
        with pytest.raises(GitHubUnavailable):
            client_for(fake, timeout=0.3).convert_manifest("c0de")
        assert time.monotonic() - started < 1.0


def test_an_expiry_without_a_time_zone_is_unavailable() -> None:
    with github_fake() as fake:
        fake.installations[77] = {"id": 77, "app_id": 4242, "account": {"id": 9001, "login": ORG}}
        fake.expires_at = "2030-01-01T00:00:00"
        jwt = app_token("Iv23liClient", test_key(), time.time())
        with pytest.raises(GitHubUnavailable):
            client_for(fake).installation_token(jwt, 77)


def test_reaching_the_most_pages_logs_one_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("footfall.github.MOST_PAGES", 2)
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.repositories = [f"{ORG}/r{n}" for n in range(350)]
        with caplog.at_level(logging.WARNING, logger="footfall.github"):
            client_for(fake).repositories(token)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "200" in message and token not in message and ORG not in message


def test_fewer_pages_than_the_most_log_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.repositories = [f"{ORG}/r{n}" for n in range(101)]
        with caplog.at_level(logging.WARNING, logger="footfall.github"):
            client_for(fake).repositories(token)
    assert caplog.records == []


SHA_A = "3f9a1c07b2d84e5ab6c0197de2f43a8b5c6d7e90"
SHA_B = "b81e5d02c94f7a36e0d1582fa7c3946d0e1b2a78"
APP = f"{ORG}/app"


def test_commit_resolves_a_full_ref_with_slashes() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.refs[(APP, "refs/heads/feature/x")] = SHA_A
        found = client_for(fake).commit(token, APP, "refs/heads/feature/x")
        path = fake.requests[-1].path
    assert found == SHA_A
    assert path == f"/repos/{APP}/commits/refs%2Fheads%2Ffeature%2Fx"


def test_commit_is_none_for_an_unknown_ref_and_for_a_422() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.refs[(APP, "main")] = SHA_A
        fake.fail[f"/repos/{APP}/commits/nonsense"] = (422, {})
        fake.fail[f"/repos/{APP}/commits/empty"] = (409, {})
        client = client_for(fake)
        assert client.commit(token, APP, "unknown") is None
        assert client.commit(token, APP, "nonsense") is None
        assert client.commit(token, APP, "empty") is None
        assert client.commit(token, APP, "main") == SHA_A


def test_default_branch_is_none_where_the_app_cannot_see_the_repository() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.default_branches[APP] = "trunk"
        client = client_for(fake)
        assert client.default_branch(token, APP) == "trunk"
        assert client.default_branch(token, f"{ORG}/hidden") is None


def test_branches_and_tags_page_through_every_page() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        pairs = [(f"b{n}", f"{n:040x}") for n in range(150)]
        fake.branch_list[APP] = pairs
        fake.tag_list[APP] = [(f"v{n}", f"{n + 7:040x}") for n in range(150)]
        client = client_for(fake)
        branches = client.branches(token, APP)
        asked = [(r.path, r.query) for r in fake.requests]
        tags = client.tags(token, APP)
    assert branches == pairs
    assert asked == [
        (f"/repos/{APP}/branches", "per_page=100&page=1"),
        (f"/repos/{APP}/branches", "per_page=100&page=2"),
    ]
    assert tags == fake.tag_list[APP]
    assert len(fake.requests) == 4


def test_branches_and_tags_stop_at_the_pages_asked_for() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.branch_list[APP] = [(f"b{n}", f"{n:040x}") for n in range(450)]
        fake.tag_list[APP] = [(f"v{n}", f"{n + 7:040x}") for n in range(450)]
        client = client_for(fake)
        branches = client.branches(token, APP, most_pages=3)
        tags = client.tags(token, APP, most_pages=2)
        queries = [(r.path, r.query) for r in fake.requests]
    assert branches == fake.branch_list[APP][:300]
    assert tags == fake.tag_list[APP][:200]
    assert [q for p, q in queries if p.endswith("/branches")][-1] == "per_page=100&page=3"
    assert [q for p, q in queries if p.endswith("/tags")][-1] == "per_page=100&page=2"
    assert len(queries) == 5


def test_reaches_only_when_the_head_is_behind_or_identical(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        client = client_for(fake)
        fake.reachable.add((APP, SHA_A, SHA_B))  # the head is behind the base
        fake.reachable.add((APP, SHA_A, SHA_A))  # the same commit
        fake.compared[(APP, SHA_B, SHA_A)] = "ahead"
        assert client.reaches(token, APP, SHA_A, SHA_B)
        assert fake.requests[-1].path == f"/repos/{APP}/compare/{SHA_A}...{SHA_B}"
        assert fake.requests[-1].query == "per_page=1"
        assert client.reaches(token, APP, SHA_A, SHA_A)
        assert not client.reaches(token, APP, SHA_B, SHA_A)  # ahead
        assert not client.reaches(token, APP, SHA_B, SHA_B[::-1])  # diverged
        fake.fail[f"/repos/{APP}/compare/{SHA_A}...{SHA_A[::-1]}"] = (404, {})
        assert not client.reaches(token, APP, SHA_A, SHA_A[::-1])
        monkeypatch.setattr("footfall.github._MAX_ANSWER", 10)
        assert not client.reaches(token, APP, SHA_A, SHA_B)  # an answer too large to read


def test_reaches_quotes_each_name_as_one_path_segment() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        client_for(fake).reaches(token, APP, "feature/x", "v1.0")
        path = fake.requests[-1].path
    assert path == f"/repos/{APP}/compare/feature%2Fx...v1.0"


def test_file_decodes_the_content_at_the_ref_and_quotes_the_path() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.files[(APP, SHA_A, "footfall/briefs/default.md")] = b"# Brief\n" * 20
        found = client_for(fake).file(token, APP, "footfall/briefs/default.md", SHA_A)
        sent = fake.requests[-1]
    assert found == b"# Brief\n" * 20
    assert sent.path == f"/repos/{APP}/contents/footfall%2Fbriefs%2Fdefault.md"
    assert sent.query == f"ref={SHA_A}"


def test_has_file_asks_the_contents_api_at_the_default_branch() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        client = client_for(fake)
        fake.files[(APP, "", "footfall.toml")] = b'name = "x"\n'
        assert client.has_file(token, APP, "footfall.toml")
        sent = fake.requests[-1]
        assert sent.path == f"/repos/{APP}/contents/footfall.toml"
        assert sent.query == ""
        assert not client.has_file(token, APP, "missing.toml")
        fake.files[(APP, "", "docs")] = "dir"
        assert not client.has_file(token, APP, "docs")


def test_file_is_none_for_a_directory_a_symlink_and_a_404() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.files[(APP, SHA_A, "docs")] = "dir"
        fake.files[(APP, SHA_A, "link")] = "symlink"
        client = client_for(fake)
        assert client.file(token, APP, "docs", SHA_A) is None
        assert client.file(token, APP, "link", SHA_A) is None
        assert client.file(token, APP, "missing.md", SHA_A) is None


TARBALL = b"\x1f\x8b not really a tarball, but bytes " + bytes(range(256)) * 8


def test_open_tarball_follows_one_redirect_without_the_token() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.tarballs[(APP, SHA_A)] = TARBALL
        with client_for(fake).open_tarball(token, APP, SHA_A) as stream:
            body = stream.read()
        api, codeload = fake.requests[-2:]
    assert body == TARBALL
    assert api.path == f"/repos/{APP}/tarball/{SHA_A}"
    assert api.headers["Authorization"] == f"Bearer {token}"
    assert codeload.path == f"/codeload/{APP}/legacy.tar.gz/{SHA_A}"
    assert "authorization" not in {name.lower() for name in codeload.headers}


def test_open_tarball_refuses_a_redirect_to_another_host() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        away = "https://example.com/x?token=t0pS3cretQuery"
        fake.fail[f"/repos/{APP}/tarball/{SHA_A}"] = (302, {"Location": away})
        with (
            pytest.raises(GitHubRefused) as refused,
            client_for(fake).open_tarball(token, APP, SHA_A),
        ):
            pytest.fail("the tarball must not open")
        asked = [r.path for r in fake.requests]
    assert refused.value.status == 302
    assert asked == [f"/repos/{APP}/tarball/{SHA_A}"]


def test_a_refused_redirect_leaves_no_trace_of_where_it_led() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        away = "https://example.com/x?token=t0pS3cretQuery"
        fake.fail[f"/repos/{APP}/tarball/{SHA_A}"] = (302, {"Location": away})
        with (
            pytest.raises(GitHubRefused) as refused,
            client_for(fake).open_tarball(token, APP, SHA_A),
        ):
            pytest.fail("the tarball must not open")
    error = refused.value
    for text in (str(error), repr(error), str(error.args)):
        assert "example.com" not in text and "t0pS3cretQuery" not in text
        assert token not in text
    assert error.__context__ is None and error.__cause__ is None


def test_open_tarball_names_a_server_error_without_the_address() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.tarballs[(APP, SHA_A)] = TARBALL
        fake.fail[f"/codeload/{APP}/legacy.tar.gz/{SHA_A}"] = (503, {})
        with (
            pytest.raises(GitHubUnavailable) as unavailable,
            client_for(fake).open_tarball(token, APP, SHA_A),
        ):
            pytest.fail("the tarball must not open")
    assert "127.0.0.1" not in str(unavailable.value) and token not in str(unavailable.value)
    assert unavailable.value.__context__ is None


def test_open_tarball_for_an_unknown_commit_is_refused() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        with (
            pytest.raises(GitHubRefused) as refused,
            client_for(fake).open_tarball(token, APP, SHA_B),
        ):
            pytest.fail("the tarball must not open")
    assert refused.value.status == 404


def test_a_tarball_read_after_the_deadline_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("footfall.github.TARBALL_DEADLINE", 0.2)
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.tarballs[(APP, SHA_A)] = b"x" * 400
        fake.drip = 0.02
        started = time.monotonic()
        with (
            pytest.raises(GitHubUnavailable),
            client_for(fake, timeout=5.0).open_tarball(token, APP, SHA_A) as stream,
        ):
            while stream.read(4):
                pass
        assert time.monotonic() - started < 2.0


def test_a_file_over_a_mebibyte_is_too_large_and_not_an_outage() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.files[(APP, SHA_A, "footfall.toml")] = "large"
        with pytest.raises(AnswerTooLarge):
            client_for(fake).file(token, APP, "footfall.toml", SHA_A)


def test_a_file_is_asked_for_with_the_object_media_type() -> None:
    # GitHub answers 403 to a file of 1 to 100 MB unless the request asks for the object type.
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.files[(APP, SHA_A, "footfall.toml")] = b"name = 'x'\n"
        assert client_for(fake).file(token, APP, "footfall.toml", SHA_A) == b"name = 'x'\n"
        headers = {k.lower(): v for k, v in fake.requests[-1].headers.items()}
    assert headers["accept"] == "application/vnd.github.object+json"


def test_the_fake_refuses_a_large_file_asked_for_without_the_object_media_type() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.files[(APP, SHA_A, "footfall.toml")] = "large"
        request = urllib.request.Request(  # noqa: S310
            f"{fake.url}/repos/{APP}/contents/footfall.toml?ref={SHA_A}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(request, timeout=2)  # noqa: S310
    refused.value.close()
    assert refused.value.code == 403


def test_a_large_read_still_stops_at_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("footfall.github.TARBALL_DEADLINE", 0.2)
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.tarballs[(APP, SHA_A)] = b"x" * 400
        fake.drip = 0.02
        started = time.monotonic()
        with (
            pytest.raises(GitHubUnavailable),
            client_for(fake, timeout=5.0).open_tarball(token, APP, SHA_A) as stream,
        ):
            while stream.read(65536):
                pass
        assert time.monotonic() - started < 2.0


def test_a_deadline_gone_after_the_redirect_stops_before_codeload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("footfall.github.TARBALL_DEADLINE", -1.0)
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.tarballs[(APP, SHA_A)] = TARBALL
        with (
            pytest.raises(GitHubUnavailable),
            client_for(fake).open_tarball(token, APP, SHA_A),
        ):
            pytest.fail("the tarball must not open")
        asked = [r.path for r in fake.requests]
    assert asked == [f"/repos/{APP}/tarball/{SHA_A}"]


def test_a_redirect_to_an_address_that_cannot_be_encoded_leaves_no_trace() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        away = f"{fake.url}/codeload/{APP}/legacy.tar.gz/\u00e9clair"
        fake.fail[f"/repos/{APP}/tarball/{SHA_A}"] = (302, {"Location": away})
        with (
            pytest.raises(GitHubUnavailable) as unavailable,
            client_for(fake).open_tarball(token, APP, SHA_A),
        ):
            pytest.fail("the tarball must not open")
    error = unavailable.value
    assert "clair" not in str(error) and "127.0.0.1" not in str(error)
    assert error.__context__ is None and error.__cause__ is None


class _Response:
    """A stand-in for a tarball's answer: it gives its chunks, then raises `failure`."""

    def __init__(self, chunks: list[bytes], failure: Exception) -> None:
        self.chunks = chunks
        self.failure = failure

    def read1(self, size: int) -> bytes:
        if self.chunks:
            return self.chunks.pop(0)
        raise self.failure

    def close(self) -> None:
        pass


@pytest.mark.parametrize("sized", [True, False])
def test_a_body_that_fails_part_way_is_unavailable_without_its_cause(sized: bool) -> None:
    response = _Response([b"abc"], OSError("secret address"))
    stream = _Deadlined(cast(Any, response), time.monotonic() + 60, "GET /route")
    if sized:
        assert stream.read(10) == b"abc"
        with pytest.raises(GitHubUnavailable) as unavailable:
            stream.read(10)
    else:
        with pytest.raises(GitHubUnavailable) as unavailable:
            stream.read()
    assert "secret" not in str(unavailable.value)
    assert unavailable.value.__context__ is None


def test_a_body_cut_short_is_unavailable_and_not_a_clean_end() -> None:
    with github_fake() as fake:
        token = _installation_token(fake)
        fake.tarballs[(APP, SHA_A)] = TARBALL
        fake.cut_short = True
        with (
            pytest.raises(GitHubUnavailable) as unavailable,
            client_for(fake).open_tarball(token, APP, SHA_A) as stream,
        ):
            while stream.read(65536):
                pass
    assert "codeload" not in str(unavailable.value)
    assert unavailable.value.__context__ is None


def test_a_chunked_body_cut_short_is_unavailable() -> None:
    response = _Response([b"ab"], http.client.IncompleteRead(b"ab"))
    stream = _Deadlined(cast(Any, response), time.monotonic() + 60, "GET /route")
    assert stream.read(10) == b"ab"
    with pytest.raises(GitHubUnavailable):
        stream.read(10)


def test_a_read_with_no_size_reads_to_the_end_through_the_deadline() -> None:
    class Ends(_Response):
        def read1(self, size: int) -> bytes:
            return self.chunks.pop(0) if self.chunks else b""

    for size in (None, -1):
        response = Ends([b"ab", b"cd"], OSError())
        stream = _Deadlined(cast(Any, response), time.monotonic() + 60, "GET /route")
        assert stream.read(size) == b"abcd"
