"""The web process: its health check, its settings, its own database and the socket it
answers on."""

import asyncio
import importlib
import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from django.conf import settings
from django.db import connections
from django.test import AsyncClient, Client, override_settings
from django.utils import timezone

from footfall import db
from footfall.orchestrator.client import App, PersonAccess, SignIn
from footfall.setup_code import issue
from footfall.web import orchestrator as web_orchestrator
from footfall.web import webhook
from footfall.web.app import challenge, manifest
from footfall.web.models import PersonSession, SetupCode
from footfall.web.server import WEB_PORT, log_paths_only, web_config
from footfall.web.sessions import PERSON, SessionStore, end_sessions_of
from footfall.web.setup import MANIFEST_STATE, SETUP
from footfall.web.signin import SIGN_IN_STATE, SIGN_IN_VERIFIER
from tests.conftest import UNUSED_DATABASE, UNUSED_WEB_DATABASE
from tests.web_fakes import FakeOrchestrator

DOMAIN = "footfall.example"


def use_database(name: str) -> None:
    """Close this thread's connection and give the default one `name`, as asgi.py does."""
    connections.close_all()
    connections["default"].settings_dict["NAME"] = name


@pytest.fixture(autouse=True)
def the_domain() -> Iterator[None]:
    with override_settings(
        DOMAIN=DOMAIN, ALLOWED_HOSTS=[DOMAIN], CSRF_TRUSTED_ORIGINS=[f"https://{DOMAIN}"]
    ):
        yield


@pytest.fixture(autouse=True)
def orchestrator(monkeypatch: pytest.MonkeyPatch) -> FakeOrchestrator:
    """The orchestrator the web process reaches, which the setup page now asks."""
    fake = FakeOrchestrator()
    monkeypatch.setattr(web_orchestrator, "connect", lambda: fake)
    # Each test starts with empty windows of registrations and first sights.
    from footfall.web import clients

    clients.registrations.cache_clear()
    clients.first_sights.cache_clear()
    return fake


@pytest.fixture
def client(web_database: Path) -> Client:
    return Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")


def test_the_health_check_answers_ok(client: Client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.content == b"ok\n"
    assert response["Content-Type"].startswith("text/plain")
    assert response["Cache-Control"] == "no-store"


def test_the_health_check_answers_a_head_request(client: Client) -> None:
    response = client.head("/health")
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"


def test_a_request_never_makes_the_database(client: Client, tmp_path: Path) -> None:
    missing = tmp_path / "never-made.sqlite3"
    use_database(db.read_write_uri(missing))
    response = client.get("/health")
    assert response.status_code == 503
    assert response.content == b"the database is not ready\n"
    assert not missing.exists()


def test_the_health_check_takes_no_other_method(client: Client) -> None:
    checking = Client(enforce_csrf_checks=True, HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    assert checking.post("/health").status_code == 405
    assert checking.delete("/health").status_code == 405


def test_the_unready_health_check_answers_a_head_request(client: Client, tmp_path: Path) -> None:
    use_database(db.read_write_uri(tmp_path / "never-made.sqlite3"))
    response = client.head("/health")
    assert response.status_code == 503
    assert response["Cache-Control"] == "no-store"


def test_a_path_with_a_hash_and_a_percent_reaches_its_own_file(
    client: Client, tmp_path: Path
) -> None:
    odd = tmp_path / "a#b%25c?d.sqlite3"
    db.setup(odd, "web")  # migrated; the `web_database` fixture's reset follows
    use_database(db.read_write_uri(odd))
    assert client.get("/health").status_code == 200
    assert sorted(
        path.name
        for path in tmp_path.iterdir()
        if "sqlite3" in path.name and not path.name.endswith(("-wal", "-shm"))
    ) == sorted([odd.name, "footfall-web.sqlite3"])


def test_loading_the_application_points_it_at_the_web_database() -> None:
    """The server imports the module inside its event loop, so it changes only the name."""
    import footfall.web.asgi

    importlib.reload(footfall.web.asgi)  # sets the name, as the server's first load does
    try:
        assert connections["default"].settings_dict["NAME"] == db.read_write_uri(
            UNUSED_WEB_DATABASE
        )
    finally:
        connections["default"].settings_dict["NAME"] = str(UNUSED_DATABASE)


def test_a_request_for_another_host_is_refused(client: Client) -> None:
    assert client.get("/health", HTTP_HOST="192.0.2.10").status_code == 400


def test_an_unknown_path_is_not_found(client: Client) -> None:
    assert client.get("/admin/").status_code == 404


POLICY = (
    "default-src 'none'; style-src 'self'; img-src 'self'; font-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def test_the_content_security_policy_is_the_strict_one(client: Client) -> None:
    policy = client.get("/health")["Content-Security-Policy"]
    assert policy == POLICY


def test_the_web_process_is_configured_for_caddy() -> None:
    config = web_config()
    assert (config.host, config.port) == ("0.0.0.0", WEB_PORT)  # noqa: S104
    assert WEB_PORT == 8000
    assert config.app == "footfall.web.asgi:application"
    assert config.proxy_headers and config.forwarded_allow_ips == "*"
    assert config.server_header is False
    assert (config.lifespan, config.ws, config.http) == ("off", "none", "h11")
    assert config.log_config is None and config.access_log


async def test_the_web_process_answers_on_its_socket(web_serving: int) -> None:
    reader, writer = await asyncio.open_connection("127.0.0.1", web_serving)
    writer.write(
        f"GET /health HTTP/1.1\r\nHost: {DOMAIN}\r\nX-Forwarded-Proto: https\r\n"
        "Connection: close\r\n\r\n".encode()
    )
    await writer.drain()
    raw = await reader.read()
    writer.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200")
    assert body == b"ok\n"
    assert b"server:" not in head.lower()


@pytest.fixture
def paths_only() -> Iterator[None]:
    """Uvicorn's access log with the web process's filter, as `footfall web` sets it, and the
    filters it had put back afterwards."""
    logger = logging.getLogger("uvicorn.access")
    before = list(logger.filters)
    logger.filters.clear()
    log_paths_only()
    try:
        yield
    finally:
        logger.filters[:] = before


@pytest.mark.usefixtures("paths_only")
async def test_the_access_log_of_a_sign_in_callback_holds_no_code(
    web_serving: int, caplog: pytest.LogCaptureFixture
) -> None:
    reader, writer = await asyncio.open_connection("127.0.0.1", web_serving)
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        writer.write(
            "GET /signin/callback?code=SECRETCODE&state=SECRETSTATE HTTP/1.1\r\n"
            f"Host: {DOMAIN}\r\nX-Forwarded-Proto: https\r\nConnection: close\r\n\r\n".encode()
        )
        await writer.drain()
        raw = await reader.read()
        writer.close()
    assert raw.startswith(b"HTTP/1.1 400")  # no sign-in was begun in this session
    (line,) = [r.getMessage() for r in caplog.records if r.name == "uvicorn.access"]
    assert '"GET /signin/callback HTTP/1.1" 400' in line
    assert "SECRET" not in caplog.text


WRONG_CODE = "2222-2222-2222"


CREATED = App(
    created=True,
    installed=False,
    slug="footfall-test",
    client_id="Iv1.abc",
    owner="negroni",
    organisation=True,
    settings_url="https://github.com/organizations/negroni/settings/apps/footfall-test",
)
INSTALLED = App(**{**CREATED.__dict__, "installed": True})


def accept(client: Client) -> None:
    """Take the setup code, so that the session holds an accepted one."""
    assert client.post("/setup", {"code": issue(timezone.now())}).status_code == 303


def start_creating(client: Client, owner: str = "personal", organisation: str = "") -> str:
    """Accept the code, ask for the create page, and return the state it put in the session."""
    accept(client)
    response = client.post("/setup/owner", {"owner": owner, "organisation": organisation})
    assert response.status_code == 200
    state = client.session[MANIFEST_STATE]
    assert isinstance(state, str)
    return state


OCTOCAT = 583231
READABLE = "Negroni-Venture-Studios/snug"


def start_sign_in(client: Client) -> str:
    """Ask to sign in, and return the state that went to GitHub."""
    response = client.get("/signin/github")
    assert response.status_code == 302
    state = parse_qs(urlparse(response["Location"]).query)["state"][0]
    assert client.session[SIGN_IN_STATE] == state
    return state


def sign_in(client: Client, orchestrator: FakeOrchestrator, code: str = "abc123") -> None:
    """Sign `octocat`, an admin who can read one repository, in through the callback."""
    orchestrator.app = INSTALLED
    orchestrator.sign_ins[code] = SignIn(OCTOCAT, "octocat", True, True, "")
    orchestrator.people[OCTOCAT] = PersonAccess(
        OCTOCAT, "octocat", True, True, "2026-12-07T10:00:00+00:00", [READABLE]
    )
    state = start_sign_in(client)
    response = client.get("/signin/callback", {"code": code, "state": state})
    assert (response.status_code, response["Location"]) == (302, "/")


def every_page(client: Client, orchestrator: FakeOrchestrator) -> list[str]:
    """The first-run pages (the form, the closed page, the form with each error, the owner
    form, the create page, the failed page, and the install page), the CSRF page, and the
    sign-in pages, each reached as a deployer would reach it. Their order is fixed: the
    tests below pick the first-run pages out by position."""
    pages = [client.get("/setup").content.decode()]
    pages.append(client.post("/setup", {"code": WRONG_CODE}).content.decode())  # closed: no code
    code = issue(timezone.now())
    pages.append(client.post("/setup", {"code": "  "}).content.decode())
    pages.append(client.post("/setup", {"code": WRONG_CODE}).content.decode())
    checking = Client(enforce_csrf_checks=True, HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    pages.append(checking.post("/setup", {"code": code}).content.decode())
    assert client.post("/setup", {"code": code}).status_code == 303
    pages.append(client.get("/setup").content.decode())  # the owner form
    pages.append(client.post("/setup/owner", {"owner": "personal"}).content.decode())
    pages.append(client.get("/setup/app", {"state": "wrong", "code": "c0de"}).content.decode())
    orchestrator.app = CREATED
    pages.append(client.get("/setup").content.decode())  # the install page
    orchestrator.app = INSTALLED
    pages.append(client.get("/signin").content.decode())
    pages.append(client.get("/signin/callback", {"state": "wrong"}).content.decode())
    orchestrator.sign_ins["no"] = SignIn(7, "mallory", False, False, "You are not a member.")
    state = start_sign_in(client)
    pages.append(client.get("/signin/callback", {"code": "no", "state": state}).content.decode())
    return pages


def first_run(pages: list[str]) -> list[str]:
    """The first-run pages of `every_page`: all but the CSRF page and the sign-in pages."""
    return pages[:4] + pages[5:9]


def test_the_root_goes_to_setup_then_sign_in_then_runs(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    response = client.get("/")
    assert (response.status_code, response["Location"]) == (302, "/setup")
    assert response["Cache-Control"] == "no-store"
    orchestrator.app = INSTALLED
    response = client.get("/")
    assert (response.status_code, response["Location"]) == (302, "/signin")
    assert response["Cache-Control"] == "no-store"
    sign_in(client, orchestrator)
    response = client.get("/")
    assert (response.status_code, response["Location"]) == (302, "/runs")
    assert response["Cache-Control"] == "no-store"


def test_the_sign_in_page_is_a_card_with_githubs_button(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    body = client.get("/signin").content.decode()
    assert '<body class="auth">' in body
    assert '<div class="card">' in body
    assert "<h1>Sign in</h1>" in body
    assert "<p>Sign in with the GitHub account that can read your repositories.</p>" in body
    assert '<a class="btn btn-primary btn-wide" href="/signin/github"><svg class="icon"' in body
    assert "Sign in with GitHub</a>" in body


def test_the_first_run_pages_use_the_wide_card(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    pages = every_page(client, orchestrator)
    for body in first_run(pages):
        assert '<body class="auth">' in body
        assert '<div class="card wide">' in body
    for body in (pages[4], *pages[9:]):
        assert '<div class="card">' in body
    for body in pages:
        assert '<nav class="tabs"' not in body


def test_each_first_run_form_has_a_main_button(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    for body in first_run(every_page(client, orchestrator)):
        main = body.split('<main id="main"', 1)[1]
        for button in re.findall(r"<button\b[^>]*>", main):
            assert 'class="btn' in button


def test_a_csrf_failure_keeps_the_header_for_someone_signed_in(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    assert client.get("/runs").status_code == 200  # the page with the form sets the CSRF cookie
    checking = Client(
        enforce_csrf_checks=True,
        HTTP_HOST=DOMAIN,
        HTTP_X_FORWARDED_PROTO="https",
        HTTP_ORIGIN=f"https://{DOMAIN}",
        HTTP_REFERER=f"https://{DOMAIN}/",
    )
    checking.cookies = client.cookies
    response = checking.post("/signout")
    assert response.status_code == 403
    body = response.content.decode()
    assert '<nav class="tabs" aria-label="Footfall">' in body
    assert '<div class="narrow notice">' in body
    assert '<a href="/runs">Go to Runs</a>' in body


def test_a_csrf_failure_while_the_orchestrator_is_down_still_says_why(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    assert client.get("/runs").status_code == 200
    orchestrator.down = True
    checking = Client(
        enforce_csrf_checks=True,
        HTTP_HOST=DOMAIN,
        HTTP_X_FORWARDED_PROTO="https",
        HTTP_ORIGIN=f"https://{DOMAIN}",
        HTTP_REFERER=f"https://{DOMAIN}/",
    )
    checking.cookies = client.cookies
    response = checking.post("/signout")
    assert response.status_code == 403
    assert "Your browser did not send this page's cookie" in response.content.decode()


def test_the_form_asks_for_the_setup_code(client: Client) -> None:
    response = client.get("/setup")
    assert response.status_code == 200
    body = response.content.decode()
    assert "Set up Footfall" in body
    assert 'name="code"' in body
    assert "csrfmiddlewaretoken" in body
    assert "Setup code" in body
    assert "Continue" in body
    assert "sudo footfall setup" in body
    assert 'lang="en-GB"' in body
    for attribute in (
        'autocomplete="off"',
        'autocapitalize="characters"',
        'spellcheck="false"',
        'maxlength="32"',
    ):
        assert attribute in body


def test_the_right_code_is_accepted(client: Client) -> None:
    code = issue(timezone.now())
    response = client.post("/setup", {"code": code})
    assert response.status_code == 303
    assert response["Location"] == "/setup"
    assert SetupCode.objects.get().used_at is not None


def test_a_wrong_code_shows_the_form_again(client: Client) -> None:
    issue(timezone.now())
    response = client.post("/setup", {"code": WRONG_CODE})
    assert response.status_code == 400
    body = response.content.decode()
    assert "That code is wrong." in body
    assert WRONG_CODE not in body  # the field is not refilled
    assert SetupCode.objects.get().wrong_tries == 1


def test_an_empty_code_is_not_a_try(client: Client) -> None:
    issue(timezone.now())
    response = client.post("/setup", {"code": "  "})
    assert response.status_code == 400
    assert "Type the setup code." in response.content.decode()
    assert SetupCode.objects.get().wrong_tries == 0


def test_a_missing_field_is_not_a_try(client: Client) -> None:
    issue(timezone.now())
    response = client.post("/setup", {})
    assert response.status_code == 400
    assert "Type the setup code." in response.content.decode()
    assert SetupCode.objects.get().wrong_tries == 0


def test_a_closed_code_says_so(client: Client) -> None:
    response = client.post("/setup", {"code": WRONG_CODE})
    assert response.status_code == 403
    body = response.content.decode()
    assert "This setup code no longer works" in body
    assert "sudo footfall setup" in body


def test_setup_takes_only_get_and_post(client: Client) -> None:
    assert client.put("/setup").status_code == 405


def test_a_post_without_the_cookie_explains_itself() -> None:
    checking = Client(enforce_csrf_checks=True, HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    response = checking.post("/setup", {"code": WRONG_CODE})
    assert response.status_code == 403
    body = response.content.decode()
    assert "Your browser did not send this page" in body
    assert "Allow cookies for this site and try again." in body


def test_the_pages_carry_the_security_headers(client: Client) -> None:
    response = client.get("/setup")
    assert response["Content-Security-Policy"] == POLICY
    assert response["Strict-Transport-Security"] == "max-age=31536000"
    assert response["X-Frame-Options"] == "DENY"
    assert response["Referrer-Policy"] == "same-origin"
    assert response["X-Content-Type-Options"] == "nosniff"
    cookie = response.cookies["csrftoken"]
    assert cookie["secure"] and cookie["httponly"] and cookie["samesite"] == "Lax"


def test_no_page_has_a_script_or_an_inline_style(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    pages = every_page(client, orchestrator)
    assert len(pages) == 12
    for body in pages:
        assert "<script" not in body
        assert " style=" not in body
        assert 'rel="stylesheet" href="/static/footfall.css"' in body
        assert '<link rel="icon" href="/favicon.svg" type="image/svg+xml">' in body
        assert '<html lang="en-GB" data-theme="dark">' in body
        assert "Footfall" in body


def test_the_stylesheet_is_served_and_cached(client: Client) -> None:
    response = client.get("/static/footfall.css")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/css")
    assert response["Cache-Control"] == "public, max-age=3600"
    assert b"color-scheme: dark" in response.content


@pytest.mark.parametrize(
    "address", ["/static/footfall.css", "/static/fonts/Geist-Variable.woff2", "/favicon.svg"]
)
def test_an_asset_takes_only_get_and_head(client: Client, address: str) -> None:
    assert client.post(address).status_code == 405
    assert client.head(address).status_code == 200


@pytest.mark.parametrize(
    ("address", "kind"),
    [
        ("/static/footfall.css", "text/css"),
        ("/static/fonts/Geist-Variable.woff2", "font/woff2"),
        ("/static/fonts/GeistMono-Variable.woff2", "font/woff2"),
        ("/favicon.svg", "image/svg+xml"),
    ],
)
def test_each_asset_is_served_and_cached_for_an_hour(
    client: Client, address: str, kind: str
) -> None:
    response = client.get(address)
    assert response.status_code == 200
    assert response["Content-Type"].startswith(kind)
    assert response["Cache-Control"] == "public, max-age=3600"


@pytest.mark.parametrize(
    "address",
    [
        "/static/fonts/OFL.txt",
        "/static/../settings.py",
        "/static/icons/moon.svg",
        "/static/footfall-glyph.svg",
        "/static/nothing.css",
    ],
)
def test_only_the_listed_assets_are_served(client: Client, address: str) -> None:
    assert client.get(address).status_code == 404


def test_the_favicon_is_the_logos(client: Client) -> None:
    logo = Path(__file__).parent.parent / "docs" / "design" / "logo" / "favicon.svg"
    assert client.get("/favicon.svg").content == logo.read_bytes()


def test_the_setup_code_is_never_logged(client: Client, caplog: pytest.LogCaptureFixture) -> None:
    code = issue(timezone.now())
    with caplog.at_level("DEBUG"):
        client.post("/setup", {"code": code})
    assert code.replace("-", "") not in caplog.text.replace("-", "")


STYLESHEET = Path(__file__).parent.parent / "footfall" / "web" / "static" / "footfall.css"


def colour(token: str, scheme: str) -> tuple[int, int, int]:
    """One token's colour in a scheme, read from its light-dark() pair in the stylesheet, or
    from a plain hex colour that both schemes share."""
    sheet = STYLESHEET.read_text()
    pair = re.search(
        rf"{re.escape(token)}:\s*light-dark\(\s*(#[0-9a-fA-F]{{6}})\s*,\s*(#[0-9a-fA-F]{{6}})\s*\)",
        sheet,
    )
    if pair:
        hexed = pair.group(1 if scheme == "light" else 2)
    else:
        plain = re.search(rf"{re.escape(token)}:\s*(#[0-9a-fA-F]{{6}})\s*;", sheet)
        assert plain, f"{token} is neither a light-dark() pair nor a hex colour"
        hexed = plain.group(1)
    return int(hexed[1:3], 16), int(hexed[3:5], 16), int(hexed[5:7], 16)


def luminance(rgb: tuple[int, int, int]) -> float:
    def linear(channel: int) -> float:
        value = channel / 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (linear(c) for c in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: tuple[int, int, int], second: tuple[int, int, int]) -> float:
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(
    ("text", "background"),
    [
        ("--text", "--bg"),
        ("--text", "--surface"),
        ("--text", "--tint"),
        ("--text-2", "--surface"),
        ("--text-2", "--tint"),
        ("--text-3", "--surface"),
        ("--text-3", "--bg"),
        ("--text-2", "--bg"),
        ("--link", "--surface"),
        ("--link", "--bg"),
        ("--link", "--tint"),
        ("--ok", "--surface"),
        ("--warn", "--surface"),
        ("--danger", "--surface"),
        ("--danger", "--bg"),
        ("--on-action", "--action"),
    ],
)
def test_text_is_readable_in_both_themes(scheme: str, text: str, background: str) -> None:
    assert contrast(colour(text, scheme), colour(background, scheme)) >= 4.5


def tinted(tint: str, under: str, scheme: str) -> tuple[int, int, int]:
    """A translucent tint's colour where it lies over a background, from its light-dark()
    pair of rgba() colours."""
    sheet = STYLESHEET.read_text()
    pair = re.search(
        rf"{re.escape(tint)}:\s*light-dark\(\s*(rgba\([^)]*\))\s*,\s*(rgba\([^)]*\))\s*\)", sheet
    )
    assert pair, f"{tint} is not a light-dark() pair of rgba() colours"
    red, green, blue, alpha = (
        float(v) for v in re.findall(r"[\d.]+", pair[1 if scheme == "light" else 2])
    )
    base = colour(under, scheme)
    return (
        round(alpha * red + (1 - alpha) * base[0]),
        round(alpha * green + (1 - alpha) * base[1]),
        round(alpha * blue + (1 - alpha) * base[2]),
    )


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("under", ["--surface", "--bg"])
@pytest.mark.parametrize("kind", ["ok", "warn", "danger"])
def test_a_label_is_readable_on_its_tint(scheme: str, under: str, kind: str) -> None:
    on = tinted(f"--{kind}-tint", under, scheme)
    assert contrast(colour(f"--{kind}", scheme), on) >= 4.5


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("background", ["--surface", "--bg"])
def test_a_field_border_is_visible_in_both_themes(scheme: str, background: str) -> None:
    assert contrast(colour("--field", scheme), colour(background, scheme)) >= 3


def test_every_field_is_drawn_with_the_field_border() -> None:
    sheet = STYLESHEET.read_text()
    rule = sheet[sheet.index('input[type="text"], input[type="password"], select, textarea {') :]
    assert "border: 1px solid var(--field)" in rule[: rule.index("}")]


def test_a_long_word_in_a_finding_wraps_inside_its_panel() -> None:
    """A tester's path or word with no break in it would otherwise widen the page."""
    sheet = STYLESHEET.read_text()
    rule = sheet[sheet.index(".problem-body {") :]
    rule = rule[: rule.index("}")]
    assert "grid-template-columns: minmax(0, 1fr)" in rule
    assert "min-width: 0" in rule
    assert "overflow-wrap: anywhere" in rule


def test_the_stylesheet_has_no_mockup_rules() -> None:
    sheet = STYLESHEET.read_text()
    assert "mock-switch" not in sheet
    assert ":target" not in sheet


def test_the_error_is_tied_to_the_field(client: Client) -> None:
    issue(timezone.now())
    body = client.post("/setup", {"code": WRONG_CODE}).content.decode()
    assert 'id="code-error"' in body
    assert 'aria-describedby="code-error"' in body
    assert 'aria-invalid="true"' in body


def test_a_form_without_an_error_has_no_error_attributes(client: Client) -> None:
    body = client.get("/setup").content.decode()
    assert "code-error" not in body
    assert "aria-invalid" not in body
    assert "aria-describedby" not in body


def test_a_code_in_the_address_is_not_taken(client: Client) -> None:
    code = issue(timezone.now())
    response = client.get("/setup", {"code": code})
    assert response.status_code == 200
    assert "Set up Footfall" in response.content.decode()
    row = SetupCode.objects.get()
    assert row.used_at is None
    assert row.wrong_tries == 0


def test_no_setup_page_is_cached(client: Client) -> None:
    checking = Client(enforce_csrf_checks=True, HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    assert client.post("/setup", {"code": WRONG_CODE})["Cache-Control"] == "no-store"  # closed
    code = issue(timezone.now())
    responses = [
        client.get("/setup"),
        client.post("/setup", {"code": " "}),
        client.post("/setup", {"code": WRONG_CODE}),
        checking.post("/setup", {"code": code}),
        client.post("/setup", {"code": code}),
    ]
    assert [r["Cache-Control"] for r in responses] == ["no-store"] * 5


def test_the_domain_comes_from_the_environment() -> None:
    """Read in a process of its own, so that no other test sees a settings module changed."""
    env = {**os.environ, "FOOTFALL_DOMAIN": "  Test.Footfall.Example "}
    code = (
        "from footfall import settings; "
        "print(settings.DOMAIN, settings.ALLOWED_HOSTS, settings.CSRF_TRUSTED_ORIGINS)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == (
        "test.footfall.example ['test.footfall.example'] ['https://test.footfall.example']"
    )


# ---------------------------------------------------------------- sessions and the orchestrator


def test_the_session_settings() -> None:
    assert (
        settings.SESSION_COOKIE_NAME,
        settings.SESSION_COOKIE_SECURE,
        settings.SESSION_COOKIE_HTTPONLY,
        settings.SESSION_COOKIE_SAMESITE,
        settings.SESSION_COOKIE_AGE,
    ) == ("__Host-footfall-session", True, True, "Lax", 43200)
    assert settings.SESSION_ENGINE == "footfall.web.sessions"


def make_session(person: int | None) -> str:
    store = SessionStore()
    if person is not None:
        store[PERSON] = person
    store.create()
    assert store.session_key is not None
    return store.session_key


def test_ending_a_persons_sessions_deletes_every_one_of_theirs(web_database: Path) -> None:
    mine = [make_session(583231), make_session(583231)]
    other = make_session(1001)
    assert end_sessions_of(583231) == 2
    assert list(PersonSession.objects.values_list("session_key", flat=True)) == [other]
    assert not set(mine) & {other}


def test_a_session_records_whose_it_is(web_database: Path) -> None:
    key = make_session(583231)
    anonymous = make_session(None)
    assert PersonSession.objects.get(session_key=key).person == 583231
    assert PersonSession.objects.get(session_key=anonymous).person is None
    assert SessionStore(key).get(PERSON) == 583231


def test_a_session_that_cannot_be_read_signs_the_person_out(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    """A session written by another Django release may not decode. It reads as signed out."""
    orchestrator.app = INSTALLED
    key = "0123456789abcdefghijklmnopqrstuv"
    PersonSession.objects.create(
        session_key=key,
        session_data="not a session",
        expire_date=timezone.now() + timedelta(days=1),
        person=583231,
    )
    client.cookies[settings.SESSION_COOKIE_NAME] = key
    response = client.get("/")
    assert (response.status_code, response["Location"]) == (302, "/signin")


def test_a_session_lasts_twelve_hours(web_database: Path) -> None:
    key = make_session(583231)
    left = PersonSession.objects.get(session_key=key).expire_date - timezone.now()
    assert timedelta(hours=11, minutes=59) < left <= timedelta(hours=12)


def test_a_page_when_the_orchestrator_is_down_is_503_and_says_so(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.down = True
    code = issue(timezone.now())
    response = client.post("/setup", {"code": code})
    assert response.status_code == 503
    assert response["Cache-Control"] == "no-store"
    body = response.content.decode()
    assert "Footfall is starting or stopping. Try again in a minute." in body
    assert "nothing answers" not in body
    assert "<script" not in body
    assert " style=" not in body


def test_an_orchestrator_that_drops_the_connection_is_503_too(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.dropped = True
    response = client.get("/setup")
    assert response.status_code == 503
    assert response["Cache-Control"] == "no-store"
    body = response.content.decode()
    assert "Footfall is starting or stopping. Try again in a minute." in body
    assert "without a reply" not in body


def audits(orchestrator: FakeOrchestrator) -> list[tuple[str, dict[str, object]]]:
    """What was recorded: every setup address also asks for the App's state first."""
    return [call for call in orchestrator.calls if call[0] == "audit"]


def test_a_used_setup_code_is_recorded(client: Client, orchestrator: FakeOrchestrator) -> None:
    client.post("/setup", {"code": issue(timezone.now())})
    assert audits(orchestrator) == [("audit", {"action": "setup_code_used"})]


def test_a_wrong_setup_code_is_recorded(client: Client, orchestrator: FakeOrchestrator) -> None:
    issue(timezone.now())
    client.post("/setup", {"code": WRONG_CODE})
    assert audits(orchestrator) == [("audit", {"action": "setup_code_wrong"})]


def test_a_blank_setup_code_is_not_recorded(client: Client, orchestrator: FakeOrchestrator) -> None:
    issue(timezone.now())
    client.post("/setup", {"code": "  "})
    client.post("/setup", {})
    assert audits(orchestrator) == []


def test_a_closed_setup_code_is_not_recorded(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    client.post("/setup", {"code": WRONG_CODE})
    assert audits(orchestrator) == []


def test_an_accepted_code_leads_to_the_owner_form(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    accept(client)
    assert ("audit", {"action": "setup_code_used"}) in orchestrator.calls
    response = client.get("/setup")
    assert response.status_code == 200
    body = response.content.decode()
    assert 'action="/setup/owner"' in body
    assert 'name="owner"' in body and 'name="organisation"' in body
    assert "csrfmiddlewaretoken" in body
    assert "Setup code accepted" in body


def test_the_session_cookie_is_secure_http_only_lax_and_host_only(client: Client) -> None:
    response = client.post("/setup", {"code": issue(timezone.now())})
    cookie = response.cookies["__Host-footfall-session"]
    assert cookie["secure"] and cookie["httponly"]
    assert cookie["samesite"] == "Lax"
    assert cookie["path"] == "/"
    assert cookie["domain"] == ""


def test_the_session_key_changes_when_the_code_is_accepted(client: Client) -> None:
    client.get("/setup")
    session = client.session
    session["before"] = "x"
    session.save()
    key = session.session_key
    accept(client)
    assert client.session.session_key != key


def test_the_owner_form_needs_an_accepted_code(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    response = client.post("/setup/owner", {"owner": "personal"})
    assert response.status_code == 403
    assert "This setup code no longer works" in response.content.decode()
    assert MANIFEST_STATE not in client.session


def test_an_orchestrator_that_is_down_answers_before_the_code_is_spent(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    code = issue(timezone.now())
    orchestrator.down = True
    assert client.post("/setup", {"code": code}).status_code == 503
    assert SetupCode.objects.get().used_at is None
    orchestrator.down = False
    assert client.post("/setup", {"code": code}).status_code == 303


def test_an_orchestrator_that_is_down_answers_every_setup_address(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.down = True
    assert client.get("/setup").status_code == 503
    assert client.post("/setup/owner", {"owner": "personal"}).status_code == 503
    assert client.get("/setup/app", {"state": "s", "code": "c"}).status_code == 503
    assert client.get("/setup/installed", {"installation_id": "7"}).status_code == 503


def create_page(body: str) -> tuple[str, dict[str, object]]:
    """The create page's form action and the manifest in its hidden field. The header's
    forms, which post to Footfall, come first."""
    main = body.split('<main id="main"', 1)[1]
    action = unescape(main.split('<form method="post" action="', 1)[1].split('"', 1)[0])
    raw = unescape(body.split('name="manifest" value="', 1)[1].split('"', 1)[0])
    parsed: dict[str, object] = json.loads(raw)
    return action, parsed


def test_an_organisations_app_is_created_on_the_organisations_page(client: Client) -> None:
    accept(client)
    response = client.post(
        "/setup/owner", {"owner": "organisation", "organisation": "Negroni-Venture-Studios"}
    )
    assert response.status_code == 200
    state = client.session[MANIFEST_STATE]
    action, parsed = create_page(response.content.decode())
    assert action == (
        f"https://github.com/organizations/Negroni-Venture-Studios/settings/apps/new?state={state}"
    )
    assert parsed == manifest(DOMAIN, organisation=True)
    assert "Create the App on GitHub" in response.content.decode()
    assert "form-action 'self' https://github.com" in response["Content-Security-Policy"]
    assert response["Cache-Control"] == "no-store"


def test_a_personal_app_is_created_on_the_accounts_page(client: Client) -> None:
    state = start_creating(client, "personal")
    response = client.post("/setup/owner", {"owner": "personal"})
    action, parsed = create_page(response.content.decode())
    assert action.startswith("https://github.com/settings/apps/new?state=")
    assert action != f"https://github.com/settings/apps/new?state={state}"  # a new state each time
    assert parsed == manifest(DOMAIN, organisation=False)
    permissions = parsed["default_permissions"]
    assert isinstance(permissions, dict)
    assert "members" not in permissions


def test_the_setup_pages_say_what_happens_next(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    accept(client)
    owner = unescape(client.get("/setup").content.decode())
    assert (
        "Footfall signs people in through a GitHub App, which it creates for you now. "
        "Choose whether an organisation or your own GitHub account owns it."
    ) in owner
    assert "Or create it under your own GitHub account." in owner
    create = unescape(client.post("/setup/owner", {"owner": "personal"}).content.decode())
    assert "GitHub shows you the App and asks you to confirm it. It then sends you back here." in (
        create
    )
    orchestrator.app = CREATED
    install = unescape(client.get("/setup").content.decode())
    assert (
        "Footfall has created the App. Install it on the account or organisation that owns it. "
        "GitHub then sends you back here."
    ) in install


def test_every_other_page_keeps_the_strict_policy(client: Client) -> None:
    accept(client)
    policy = client.get("/setup")["Content-Security-Policy"]
    assert "github.com" not in policy
    assert "form-action 'self';" in policy


@pytest.mark.parametrize("name", ["a/b", "", "a b", "-a", "../x", "a" * 40, "x?y=1"])
def test_an_organisation_name_with_a_slash_is_refused(client: Client, name: str) -> None:
    accept(client)
    response = client.post("/setup/owner", {"owner": "organisation", "organisation": name})
    assert response.status_code == 400
    assert "Type the organisation&#x27;s name as it is on GitHub." in response.content.decode()
    assert MANIFEST_STATE not in client.session


def test_an_unknown_kind_of_owner_is_refused(client: Client) -> None:
    accept(client)
    for fields in ({}, {"owner": "somebody"}):
        response = client.post("/setup/owner", fields)
        assert response.status_code == 400
        assert MANIFEST_STATE not in client.session


def test_the_manifest_callback_without_an_accepted_code_is_refused(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    response = client.get("/setup/app", {"state": "s", "code": "c0de"})
    assert response.status_code == 400
    assert "Start again from the setup page." in response.content.decode()
    assert not [call for call in orchestrator.calls if call[0] == "create_app"]


def test_the_manifest_callback_with_another_state_is_refused(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    start_creating(client)
    response = client.get("/setup/app", {"state": "another", "code": "c0de"})
    assert response.status_code == 400
    assert "Start again from the setup page." in response.content.decode()
    assert not [call for call in orchestrator.calls if call[0] == "create_app"]


def test_the_manifest_callback_without_a_state_is_refused(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    start_creating(client)
    assert client.get("/setup/app", {"code": "c0de"}).status_code == 400
    assert not [call for call in orchestrator.calls if call[0] == "create_app"]


@pytest.mark.parametrize("code", ["", "a b", "a/b", "x" * 101, "c0de\n"])
def test_a_manifest_code_of_the_wrong_shape_is_refused(
    client: Client, orchestrator: FakeOrchestrator, code: str
) -> None:
    state = start_creating(client)
    response = client.get("/setup/app", {"state": state, "code": code})
    assert response.status_code == 400
    assert not [call for call in orchestrator.calls if call[0] == "create_app"]


def test_the_manifest_callback_works_once(client: Client, orchestrator: FakeOrchestrator) -> None:
    state = start_creating(client)
    orchestrator.creates = CREATED
    response = client.get("/setup/app", {"state": state, "code": "c0de"})
    assert response.status_code == 302
    assert response["Location"] == "https://github.com/apps/footfall-test/installations/new"
    assert response["Cache-Control"] == "no-store"
    assert ("create_app", {"code": "c0de"}) in orchestrator.calls
    # The orchestrator now reports the App as created, so a reload says to start again.
    reload = client.get("/setup/app", {"state": state, "code": "c0de"})
    assert reload.status_code == 400
    assert "Start again from the setup page." in reload.content.decode()
    assert [call for call in orchestrator.calls if call[0] == "create_app"] == [
        ("create_app", {"code": "c0de"})
    ]
    orchestrator.app = INSTALLED
    assert client.get("/setup/app", {"state": state, "code": "c0de"}).status_code == 404


def test_a_stale_manifest_state_is_dropped_when_the_setup_hour_has_run_out(
    client: Client,
) -> None:
    start_creating(client)
    session = client.session
    session[SETUP] = (timezone.now() - timedelta(hours=1, seconds=1)).isoformat()
    session.save()
    assert client.get("/setup/app", {"state": "s", "code": "c0de"}).status_code == 400
    assert MANIFEST_STATE not in client.session


def test_a_manifest_callback_after_the_setup_hour_says_to_delete_the_app(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    state = start_creating(client)
    session = client.session
    session[SETUP] = (timezone.now() - timedelta(hours=1, seconds=1)).isoformat()
    session.save()
    response = client.get("/setup/app", {"state": state, "code": "c0de"})
    assert response.status_code == 400
    assert (
        unescape(response.content.decode()).count(
            "The setup's hour ran out before GitHub sent you back. Footfall cannot use the App "
            "that GitHub created. Delete it in the developer settings of its account on GitHub "
            "before you start again."
        )
        == 1
    )
    assert not [call for call in orchestrator.calls if call[0] == "create_app"]


def test_the_manifest_state_is_dropped_even_when_the_call_fails(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    state = start_creating(client)
    orchestrator.refusals["create_app"] = "GitHub did not accept that code."
    assert client.get("/setup/app", {"state": state, "code": "c0de"}).status_code == 400
    del orchestrator.refusals["create_app"]
    reload = client.get("/setup/app", {"state": state, "code": "c0de"})
    assert reload.status_code == 400
    assert "Start again from the setup page." in reload.content.decode()
    assert len([call for call in orchestrator.calls if call[0] == "create_app"]) == 1


def test_a_code_github_refused_says_why(client: Client, orchestrator: FakeOrchestrator) -> None:
    state = start_creating(client)
    orchestrator.refusals["create_app"] = "GitHub did not accept that code <b>twice</b>."
    response = client.get("/setup/app", {"state": state, "code": "c0de"})
    assert response.status_code == 400
    body = response.content.decode()
    assert "GitHub did not accept that code &lt;b&gt;twice&lt;/b&gt;." in body


def test_the_install_page_is_shown_to_anyone_once_the_app_exists(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = CREATED
    response = client.get("/setup")  # no session, no code
    assert response.status_code == 200
    body = response.content.decode()
    assert 'href="https://github.com/apps/footfall-test/installations/new"' in body
    assert "Install the App" in body
    assert response["Cache-Control"] == "no-store"


def test_a_post_to_setup_is_not_found_once_the_app_exists(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = CREATED
    code = issue(timezone.now())
    assert client.post("/setup", {"code": code}).status_code == 404
    assert SetupCode.objects.get().used_at is None
    assert client.post("/setup/owner", {"owner": "personal"}).status_code == 404
    assert client.get("/setup/app", {"state": "s", "code": "c"}).status_code == 400  # start again


def test_the_installation_callback_records_the_installation(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = CREATED
    response = client.get("/setup/installed", {"installation_id": "77", "setup_action": "install"})
    assert response.status_code == 302
    assert response["Location"] == "/"
    assert response["Cache-Control"] == "no-store"
    assert ("install", {"installation_id": 77}) in orchestrator.calls


@pytest.mark.parametrize(
    "value", ["", "x", "-1", "+5", "0", "1e3", " 7", "7 ", "٣", "99999999999999999999"]
)
def test_an_installation_id_that_is_not_a_number_is_refused(
    client: Client, orchestrator: FakeOrchestrator, value: str
) -> None:
    orchestrator.app = CREATED
    response = client.get("/setup/installed", {"installation_id": value})
    assert response.status_code == 400
    assert not [call for call in orchestrator.calls if call[0] == "install"]


def test_a_missing_installation_id_is_refused(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = CREATED
    assert client.get("/setup/installed").status_code == 400


def test_the_largest_installation_id_is_accepted(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = CREATED
    assert client.get("/setup/installed", {"installation_id": str(2**63 - 1)}).status_code == 302


def test_an_installation_github_refused_says_why(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = CREATED
    orchestrator.refusals["install"] = "That installation is not on the owner's account."
    response = client.get("/setup/installed", {"installation_id": "77"})
    assert response.status_code == 400
    assert "That installation is not on the owner&#x27;s account." in response.content.decode()


def test_the_installation_callback_is_not_found_before_the_app_exists(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    assert client.get("/setup/installed", {"installation_id": "77"}).status_code == 404
    assert not [call for call in orchestrator.calls if call[0] == "install"]


def test_every_setup_address_is_not_found_once_the_app_is_installed(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    assert client.get("/setup").status_code == 404
    assert client.post("/setup", {"code": WRONG_CODE}).status_code == 404
    assert client.post("/setup/owner", {"owner": "personal"}).status_code == 404
    assert client.get("/setup/app", {"state": "s", "code": "c"}).status_code == 404
    assert client.get("/setup/installed", {"installation_id": "77"}).status_code == 404


def test_the_setup_session_lasts_an_hour(client: Client) -> None:
    accept(client)
    session = client.session
    session[SETUP] = (timezone.now() - timedelta(hours=1, seconds=1)).isoformat()
    session.save()
    assert 'name="code"' in client.get("/setup").content.decode()
    assert client.post("/setup/owner", {"owner": "personal"}).status_code == 403


def test_a_setup_session_just_under_an_hour_old_still_works(client: Client) -> None:
    accept(client)
    session = client.session
    session[SETUP] = (timezone.now() - timedelta(minutes=59)).isoformat()
    session.save()
    assert 'name="owner"' in client.get("/setup").content.decode()


@pytest.mark.parametrize(
    "value", ["", "yesterday", 5, None, "2999-01-01T00:00:00+00:00", "2020-01-01T00:00:00"]
)
def test_a_setup_mark_that_is_not_a_past_time_is_not_an_accepted_code(
    client: Client, value: object
) -> None:
    accept(client)
    session = client.session
    session[SETUP] = value
    session.save()
    assert 'name="code"' in client.get("/setup").content.decode()


def test_an_app_without_a_slug_is_not_sent_to_install(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    state = start_creating(client)
    orchestrator.creates = App(**{**CREATED.__dict__, "slug": None})
    assert client.get("/setup/app", {"state": state, "code": "c0de"}).status_code == 400
    orchestrator.app = App(**{**CREATED.__dict__, "slug": None})
    assert client.get("/setup").status_code == 404


# ---------------------------------------------------------------- signing in


def test_signing_in_sends_the_browser_to_github_with_a_state_and_a_challenge(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    page = client.get("/signin")
    assert page.status_code == 200
    assert 'href="/signin/github"' in page.content.decode()
    response = client.get("/signin/github")
    assert response.status_code == 302
    target = urlparse(response["Location"])
    assert (target.scheme, target.netloc, target.path) == (
        "https",
        "github.com",
        "/login/oauth/authorize",
    )
    query = parse_qs(target.query)
    assert query["client_id"] == ["Iv1.abc"]
    assert query["redirect_uri"] == [f"https://{DOMAIN}/signin/callback"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["allow_signup"] == ["false"]
    session = client.session
    assert query["state"] == [session[SIGN_IN_STATE]]
    assert query["code_challenge"] == [challenge(session[SIGN_IN_VERIFIER])]
    assert len(session[SIGN_IN_STATE]) == 43 and len(session[SIGN_IN_VERIFIER]) == 64


def test_a_sign_in_that_is_never_finished_leaves_a_session_of_ten_minutes(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    start_sign_in(client)
    row = PersonSession.objects.get(session_key=client.session.session_key)
    left = row.expire_date - timezone.now()
    assert timedelta(minutes=9, seconds=59) < left <= timedelta(minutes=10)


def test_a_signed_in_person_who_starts_another_sign_in_keeps_the_end_of_their_session(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    key = client.session.session_key
    before = PersonSession.objects.get(session_key=key).expire_date
    start_sign_in(client)
    assert PersonSession.objects.get(session_key=key).expire_date == before


def test_a_deployer_mid_setup_who_starts_a_sign_in_keeps_the_end_of_their_session(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    """The setup's session has Django's own length, which each save counts again."""
    accept(client)
    orchestrator.app = INSTALLED
    start_sign_in(client)
    row = PersonSession.objects.get(session_key=client.session.session_key)
    left = row.expire_date - timezone.now()
    assert timedelta(hours=11, minutes=59) < left <= timedelta(hours=12)


def test_starting_a_sign_in_deletes_every_session_past_its_end(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    ended, live = make_session(1001), make_session(OCTOCAT)
    PersonSession.objects.filter(session_key=ended).update(
        expire_date=timezone.now() - timedelta(seconds=1)
    )
    start_sign_in(client)
    assert not PersonSession.objects.filter(session_key=ended).exists()
    assert PersonSession.objects.filter(session_key=live).exists()


def test_a_signed_in_person_sees_their_login_tabs_and_repositories(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    body = client.get("/runs").content.decode()
    assert '<span class="who-am-i">octocat</span>' in body
    assert '<a href="/settings">Settings</a>' in body
    assert f'<option value="{READABLE}"' in body
    assert 'action="/signout"' in body
    row = PersonSession.objects.get(session_key=client.session.session_key)
    assert row.person == OCTOCAT
    left = row.expire_date - timezone.now()
    assert timedelta(hours=11, minutes=59) < left <= timedelta(hours=12)


def test_a_signed_in_person_who_is_no_admin_and_reads_nothing_is_told_so(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    orchestrator.people[OCTOCAT] = replace(
        orchestrator.people[OCTOCAT], admin=False, repositories=[]
    )
    body = client.get("/runs").content.decode()
    assert '<a href="/settings">' not in body
    assert "cannot read any of your repositories yet" in body


def test_the_session_does_not_slide(client: Client, orchestrator: FakeOrchestrator) -> None:
    sign_in(client, orchestrator)
    key = client.session.session_key
    before = PersonSession.objects.get(session_key=key).expire_date
    assert client.get("/runs").status_code == 200
    session = client.session
    session["seen"] = True  # a change, so that it is saved as a later request would save it
    session.save()
    assert PersonSession.objects.get(session_key=key).expire_date == before


def test_a_person_refused_in_a_session_they_hold_sees_why(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    orchestrator.sign_ins["no"] = SignIn(OCTOCAT, "octocat", False, False, "Not a member here.")
    state = start_sign_in(client)
    response = client.get("/signin/callback", {"code": "no", "state": state})
    assert response.status_code == 403
    assert "Not a member here." in response.content.decode()
    assert not PersonSession.objects.filter(person=OCTOCAT).exists()


def test_a_callback_with_a_state_and_no_code_is_refused(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    state = start_sign_in(client)
    response = client.get("/signin/callback", {"state": state})
    assert response.status_code == 400
    assert "Sign in again." in response.content.decode()
    assert not [call for call in orchestrator.calls if call[0] == "sign_in"]


@pytest.mark.parametrize("code", ["a b", "a/b", "x" * 101, "c0de\n", "c0de?x=1"])
def test_a_sign_in_code_of_the_wrong_shape_is_refused(
    client: Client, orchestrator: FakeOrchestrator, code: str
) -> None:
    orchestrator.app = INSTALLED
    state = start_sign_in(client)
    response = client.get("/signin/callback", {"code": code, "state": state})
    assert response.status_code == 400
    assert "Sign in again." in response.content.decode()
    assert not [call for call in orchestrator.calls if call[0] == "sign_in"]


def test_signing_out_needs_the_csrf_token(client: Client, orchestrator: FakeOrchestrator) -> None:
    """The request comes from the instance's own pages, so it passes the origin check and is
    refused for want of the token alone."""
    sign_in(client, orchestrator)
    assert client.get("/runs").status_code == 200  # the page with the form sets the CSRF cookie
    key = client.session.session_key
    checking = Client(
        enforce_csrf_checks=True,
        HTTP_HOST=DOMAIN,
        HTTP_X_FORWARDED_PROTO="https",
        HTTP_ORIGIN=f"https://{DOMAIN}",
        HTTP_REFERER=f"https://{DOMAIN}/",
    )
    checking.cookies = client.cookies
    refused = checking.post("/signout")
    assert refused.status_code == 403
    assert PersonSession.objects.filter(session_key=key, person=OCTOCAT).exists()
    token = client.cookies[settings.CSRF_COOKIE_NAME].value
    signed_out = checking.post("/signout", {"csrfmiddlewaretoken": token})
    assert (signed_out.status_code, signed_out["Location"]) == (302, "/")
    assert not PersonSession.objects.filter(session_key=key).exists()


async def test_a_sign_in_succeeds_under_asgi(
    web_database: Path, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.sign_ins["abc123"] = SignIn(OCTOCAT, "octocat", True, False, "")
    store = SessionStore()
    await store.aset(SIGN_IN_STATE, "st4te")
    await store.aset(SIGN_IN_VERIFIER, "v3rifier")
    await store.asave()
    assert store.session_key is not None
    before = store.session_key
    client = AsyncClient()
    client.cookies[settings.SESSION_COOKIE_NAME] = store.session_key
    with override_settings(ALLOWED_HOSTS=["testserver"]):
        response = await client.get(
            "/signin/callback", {"code": "abc123", "state": "st4te"}, secure=True
        )
    assert (response.status_code, response["Location"]) == (302, "/")
    assert not await PersonSession.objects.filter(session_key=before).aexists()
    row = await PersonSession.objects.aget(person=OCTOCAT)
    left = row.expire_date - timezone.now()
    assert timedelta(hours=11, minutes=59) < left <= timedelta(hours=12)
    assert response.cookies[settings.SESSION_COOKIE_NAME].value == row.session_key
    assert orchestrator.calls[-1] == (
        "sign_in",
        {
            "code": "abc123",
            "verifier": "v3rifier",
            "redirect_uri": f"https://{DOMAIN}/signin/callback",
        },
    )


def test_signing_in_gives_a_new_session_key(client: Client, orchestrator: FakeOrchestrator) -> None:
    orchestrator.app = INSTALLED
    state = start_sign_in(client)
    before = client.session.session_key
    orchestrator.sign_ins["abc123"] = SignIn(OCTOCAT, "octocat", True, False, "")
    client.get("/signin/callback", {"code": "abc123", "state": state})
    assert client.session.session_key != before
    assert not PersonSession.objects.filter(session_key=before).exists()


def test_the_sign_in_callback_sends_the_code_and_the_verifier(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    state = start_sign_in(client)
    verifier = client.session[SIGN_IN_VERIFIER]
    orchestrator.sign_ins["abc123"] = SignIn(OCTOCAT, "octocat", True, False, "")
    client.get("/signin/callback", {"code": "abc123", "state": state})
    assert [call for call in orchestrator.calls if call[0] == "sign_in"] == [
        (
            "sign_in",
            {
                "code": "abc123",
                "verifier": verifier,
                "redirect_uri": f"https://{DOMAIN}/signin/callback",
            },
        )
    ]


@pytest.mark.parametrize("given", [None, "another"])
def test_the_sign_in_callback_with_another_state_is_refused(
    client: Client, orchestrator: FakeOrchestrator, given: str | None
) -> None:
    orchestrator.app = INSTALLED
    start_sign_in(client)
    query = {"code": "abc123"} if given is None else {"code": "abc123", "state": given}
    response = client.get("/signin/callback", query)
    assert response.status_code == 400
    assert "Sign in again." in response.content.decode()
    assert not [call for call in orchestrator.calls if call[0] == "sign_in"]
    assert SIGN_IN_STATE not in client.session


def test_a_callback_with_no_sign_in_begun_is_refused(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    response = client.get("/signin/callback", {"code": "abc123", "state": ""})
    assert response.status_code == 400
    assert not [call for call in orchestrator.calls if call[0] == "sign_in"]


def test_the_sign_in_callback_works_once(client: Client, orchestrator: FakeOrchestrator) -> None:
    orchestrator.app = INSTALLED
    state = start_sign_in(client)
    orchestrator.sign_ins["abc123"] = SignIn(OCTOCAT, "octocat", True, False, "")
    assert client.get("/signin/callback", {"code": "abc123", "state": state}).status_code == 302
    again = client.get("/signin/callback", {"code": "abc123", "state": state})
    assert again.status_code == 400
    assert len([call for call in orchestrator.calls if call[0] == "sign_in"]) == 1


def test_a_refused_person_sees_why_and_loses_every_session(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)  # the person signs in, and is then refused elsewhere
    other = Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    orchestrator.app = INSTALLED
    orchestrator.sign_ins["no"] = SignIn(OCTOCAT, "octocat", False, False, "Not a member here.")
    state = start_sign_in(other)
    response = other.get("/signin/callback", {"code": "no", "state": state})
    assert response.status_code == 403
    assert "Not a member here." in response.content.decode()
    assert not PersonSession.objects.filter(person=OCTOCAT).exists()


def test_github_saying_no_is_shown_plainly(client: Client, orchestrator: FakeOrchestrator) -> None:
    orchestrator.app = INSTALLED
    state = start_sign_in(client)
    response = client.get("/signin/callback", {"error": "access_denied", "state": state})
    assert response.status_code == 400
    assert "GitHub did not sign you in." in response.content.decode()
    assert not [call for call in orchestrator.calls if call[0] == "sign_in"]


def test_a_refusal_from_the_orchestrator_is_shown(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    orchestrator.refusals["sign_in"] = "GitHub would not take that code."
    state = start_sign_in(client)
    response = client.get("/signin/callback", {"code": "abc123", "state": state})
    assert response.status_code == 400
    assert "GitHub would not take that code." in response.content.decode()


def test_someone_refused_by_a_later_check_is_signed_out_everywhere(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    other = Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    sign_in(other, orchestrator, code="def456")
    assert PersonSession.objects.filter(person=OCTOCAT).count() == 2
    orchestrator.people[OCTOCAT] = replace(orchestrator.people[OCTOCAT], allowed=False)
    response = client.get("/")
    assert (response.status_code, response["Location"]) == (302, "/signin")
    assert not PersonSession.objects.filter(person=OCTOCAT).exists()
    assert other.get("/")["Location"] == "/signin"


def test_a_person_the_orchestrator_does_not_know_is_signed_out(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    orchestrator.refusals["person"] = "Nobody has that id."
    response = client.get("/")
    assert (response.status_code, response["Location"]) == (302, "/signin")
    assert not PersonSession.objects.filter(person=OCTOCAT).exists()


def test_signing_out_ends_the_session(client: Client, orchestrator: FakeOrchestrator) -> None:
    sign_in(client, orchestrator)
    key = client.session.session_key
    response = client.post("/signout")
    assert (response.status_code, response["Location"]) == (302, "/")
    assert not PersonSession.objects.filter(session_key=key).exists()
    assert client.get("/")["Location"] == "/signin"


def test_signing_out_needs_a_post(client: Client, orchestrator: FakeOrchestrator) -> None:
    sign_in(client, orchestrator)
    assert client.get("/signout").status_code == 405
    assert client.get("/runs").status_code == 200


def test_sign_in_waits_for_the_app_to_be_installed(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = CREATED
    for address in ("/signin", "/signin/github"):
        response = client.get(address)
        assert (response.status_code, response["Location"]) == (302, "/setup")


def test_signing_in_logs_neither_the_code_nor_the_state_nor_the_verifier(
    client: Client, orchestrator: FakeOrchestrator, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(0)
    orchestrator.app = INSTALLED
    orchestrator.sign_ins["s3cretc0de"] = SignIn(OCTOCAT, "octocat", True, False, "")
    state = start_sign_in(client)
    verifier = client.session[SIGN_IN_VERIFIER]
    client.get("/signin/callback", {"code": "s3cretc0de", "state": state})
    client.get("/signin/callback", {"code": "s3cretc0de", "state": state})
    for secret in ("s3cretc0de", state, verifier):
        assert secret not in caplog.text


# ---------------------------------------------------------------- the middleware chain


def test_every_middleware_can_run_asynchronously() -> None:
    for name in settings.MIDDLEWARE:
        module, _, attribute = name.rpartition(".")
        assert getattr(importlib.import_module(module), attribute).async_capable, name


async def test_the_callback_answers_503_when_the_orchestrator_is_down(
    web_database: Path, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    orchestrator.down = True
    store = SessionStore()
    await store.aset(SIGN_IN_STATE, "st4te")
    await store.aset(SIGN_IN_VERIFIER, "v3rifier")
    await store.asave()
    assert store.session_key is not None
    client = AsyncClient()  # which sends the host `testserver`, whatever it is told
    client.cookies[settings.SESSION_COOKIE_NAME] = store.session_key
    with override_settings(ALLOWED_HOSTS=["testserver"]):
        response = await client.get(
            "/signin/callback", {"code": "abc123", "state": "st4te"}, secure=True
        )
    assert response.status_code == 503
    assert "starting or stopping" in response.content.decode()


async def test_a_session_saved_asynchronously_records_whose_it_is(web_database: Path) -> None:
    store = SessionStore()
    await store.aset(PERSON, OCTOCAT)
    await store.asave()
    row = await PersonSession.objects.aget(session_key=store.session_key)
    assert row.person == OCTOCAT


ID = "72d3162e-cc78-11e3-81ab-4c9367dc0958"
BODY = b'{"zen": "Design for failure."}'
SIGNATURE = "sha256=" + "ab" * 32
HEADERS = {"X-GitHub-Event": "ping", "X-GitHub-Delivery": ID, "X-Hub-Signature-256": SIGNATURE}


# The result is `Any` because the test client's response type is private to django-stubs.
def deliver(client: Client, body: bytes = BODY, *, headers: dict[str, str] | None = None) -> Any:
    return client.post(
        "/github/webhook",
        data=body,
        content_type="application/json",
        headers={**HEADERS, **(headers or {})},
    )


def asked(orchestrator: FakeOrchestrator) -> bool:
    return any(name == "deliver" for name, _ in orchestrator.calls)


def test_a_delivery_is_passed_to_the_orchestrator_and_taken(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    response = deliver(client)
    assert (response.status_code, response.content) == (202, b"Taken.\n")
    assert response["Content-Type"] == "text/plain; charset=utf-8"
    assert response["Cache-Control"] == "no-store"
    assert orchestrator.calls[-1] == (
        "deliver",
        {"event": "ping", "delivery": ID, "signature": SIGNATURE, "body": BODY},
    )


def test_a_delivery_needs_no_csrf_token_and_makes_no_session(
    web_database: Path, orchestrator: FakeOrchestrator
) -> None:
    checking = Client(enforce_csrf_checks=True, HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    response = deliver(checking)
    assert response.status_code == 202 and not response.cookies
    assert PersonSession.objects.count() == 0


def test_a_delivery_the_orchestrator_does_not_take_is_401(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.taken = False
    response = deliver(client)
    assert (response.status_code, response.content) == (401, b"The signature does not match.\n")
    assert response["Content-Type"] == "text/plain; charset=utf-8"
    assert response["Cache-Control"] == "no-store"
    assert asked(orchestrator)


@pytest.mark.parametrize("signature", ["", "sha1=" + "a" * 40, "sha256=" + "A" * 64])
def test_a_missing_or_malformed_signature_is_401_without_asking(
    client: Client, orchestrator: FakeOrchestrator, signature: str
) -> None:
    response = deliver(client, headers={"X-Hub-Signature-256": signature})
    assert (response.status_code, response.content) == (401, b"The signature does not match.\n")
    assert not asked(orchestrator)


@pytest.mark.parametrize(
    "header, value",
    [
        ("X-GitHub-Event", ""),
        ("X-GitHub-Event", "Ping"),
        ("X-GitHub-Delivery", ""),
        ("X-GitHub-Delivery", "a/b"),
    ],
)
def test_a_missing_event_or_delivery_is_400_without_asking(
    client: Client, orchestrator: FakeOrchestrator, header: str, value: str
) -> None:
    response = deliver(client, headers={header: value})
    assert response.status_code == 400
    assert (
        response.content == b"A delivery needs the X-GitHub-Event and X-GitHub-Delivery headers.\n"
    )
    assert response["Content-Type"] == "text/plain; charset=utf-8"
    assert not asked(orchestrator)


def test_a_body_of_40_kib_is_passed_on(client: Client, orchestrator: FakeOrchestrator) -> None:
    assert deliver(client, b"x" * 40960).status_code == 202
    assert asked(orchestrator)


def test_a_body_over_40_kib_is_413_without_asking(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    response = deliver(client, b"x" * 40961)
    assert response.status_code == 413
    assert response.content == (
        b"The body is larger than 40 KiB. Footfall's hourly check will catch up.\n"
    )
    assert not asked(orchestrator)


def test_an_orchestrator_that_is_down_is_503_in_plain_text(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.down = True
    response = deliver(client)
    assert response.status_code == 503
    assert (
        response.content
        == b"Footfall's orchestrator did not answer. Its hourly check will catch up.\n"
    )
    assert response["Content-Type"] == "text/plain; charset=utf-8"
    assert response["Cache-Control"] == "no-store"


def test_an_orchestrator_that_does_not_answer_in_time_is_503(
    client: Client, orchestrator: FakeOrchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    orchestrator.stalls = True
    monkeypatch.setattr(webhook, "ORCHESTRATOR_WAIT", 0.01)
    response = deliver(client)
    assert response.status_code == 503
    assert (
        response.content
        == b"Footfall's orchestrator did not answer. Its hourly check will catch up.\n"
    )


def test_a_delivery_the_orchestrator_refuses_is_503(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.refusals["deliver"] = "no"
    response = deliver(client)
    assert (response.status_code, response.content) == (
        503,
        b"Footfall's orchestrator could not take the delivery. Its hourly check will catch up.\n",
    )


def test_the_webhook_takes_only_post(client: Client) -> None:
    assert client.get("/github/webhook").status_code == 405


def test_a_delivery_logs_no_body_or_signature(
    client: Client, orchestrator: FakeOrchestrator, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        assert deliver(client).status_code == 202
        orchestrator.taken = False
        assert deliver(client).status_code == 401
    assert "Design for failure" not in caplog.text
    assert "abab" not in caplog.text


async def test_a_chunked_body_over_40_kib_is_413(web_serving: int) -> None:
    reader, writer = await asyncio.open_connection("127.0.0.1", web_serving)
    head = "".join(f"{k}: {v}\r\n" for k, v in HEADERS.items())
    request = (
        f"POST /github/webhook HTTP/1.1\r\nHost: {DOMAIN}\r\nX-Forwarded-Proto: https\r\n"
        f"{head}Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
    ).encode()
    chunk = b"400\r\n" + b"x" * 1024 + b"\r\n"
    writer.write(request + chunk * 50 + b"0\r\n\r\n")
    await writer.drain()
    raw = await reader.read()
    writer.close()
    assert raw.startswith(b"HTTP/1.1 413")


def test_django_oauth_toolkit_signs_no_cookie() -> None:
    """3.4.2 signs no cookie, so no old salt can matter. A later version that does fails here."""
    spec = importlib.util.find_spec("oauth2_provider")
    assert spec is not None and spec.origin is not None
    root = Path(spec.origin).parent
    for source in root.rglob("*.py"):
        text = source.read_text()
        assert "set_signed_cookie" not in text, source
        assert "get_signed_cookie" not in text, source
