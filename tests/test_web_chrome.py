"""What every page shares: the header with its tabs, the theme toggle, and the footer."""

import re
from pathlib import Path

import pytest
from django.template import Context, Template, TemplateSyntaxError
from django.test import Client, RequestFactory

import footfall
from footfall.orchestrator.client import PersonAccess
from footfall.web import chrome
from tests.test_web import DOMAIN, INSTALLED, OCTOCAT, orchestrator, sign_in, the_domain
from tests.test_web_admin import view
from tests.web_fakes import FakeOrchestrator

__all__ = ["orchestrator", "the_domain"]  # the autouse fixtures of the web tests

ROOT = Path(__file__).resolve().parent.parent
COOKIE = "__Host-footfall-theme"
SHAPE = re.compile(r"<(?:path|ellipse)\b[^>]*>")


@pytest.fixture
def client(web_database: Path) -> Client:
    return Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")


@pytest.mark.parametrize(
    ("now", "then"),
    [("dark", "light"), ("light", "system"), ("system", "dark"), ("", "light"), ('"><b>', "light")],
)
def test_the_toggle_moves_to_the_next_theme(client: Client, now: str, then: str) -> None:
    client.cookies[COOKIE] = now
    response = client.post("/theme", {"next": "/runs"})
    assert (response.status_code, response["Location"]) == (303, "/runs")
    assert response["Cache-Control"] == "no-store"
    cookie = response.cookies[COOKIE]
    assert cookie.value == then
    assert cookie["secure"] and cookie["httponly"]
    assert (cookie["samesite"], cookie["path"], cookie["max-age"]) == ("Lax", "/", 31536000)


def test_the_toggle_keeps_the_query(client: Client) -> None:
    response = client.post("/theme", {"next": "/audit?before=40"})
    assert response["Location"] == "/audit?before=40"


@pytest.mark.parametrize(
    "away", ["https://evil.example/", "//evil.example", "/\\evil.example", "", "runs"]
)
def test_a_next_that_leaves_footfall_goes_home(client: Client, away: str) -> None:
    assert client.post("/theme", {"next": away})["Location"] == "/"


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("/runs", True),
        ("/audit?before=40", True),
        ("//evil.example/x", False),
        ("https://evil.example/", False),
        ("/\\evil.example", False),
        ("", False),
        ("/" + "a" * 4096, False),
        ("/" + "a" * 4095, True),
    ],
)
def test_local_path_keeps_only_paths_on_footfall(text: str, kept: bool) -> None:
    assert chrome.local_path(text) == (text if kept else "/")


def test_the_toggle_takes_only_post(client: Client) -> None:
    assert client.get("/theme").status_code == 405


def test_the_toggle_asks_the_orchestrator_nothing(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    client.post("/theme", {"next": "/"})
    assert orchestrator.calls == []


@pytest.mark.parametrize(
    ("cookie", "theme", "icon"),
    [("light", "light", "sun"), ("system", "system", "circle-half"), ('"><b>', "dark", "moon")],
)
def test_the_page_carries_the_theme_and_its_icon(
    client: Client, orchestrator: FakeOrchestrator, cookie: str, theme: str, icon: str
) -> None:
    orchestrator.app = INSTALLED
    client.cookies[COOKIE] = cookie
    body = client.get("/signin").content.decode()
    assert f'<html lang="en-GB" data-theme="{theme}">' in body
    assert f'class="icon {icon}"' in body
    assert f"Theme: {theme}. Change it" in body
    assert "<b>" not in body


def test_without_the_cookie_the_theme_is_dark(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    assert '<html lang="en-GB" data-theme="dark">' in client.get("/signin").content.decode()


def test_a_signed_in_page_has_the_header_and_the_tabs(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    body = client.get("/runs").content.decode()
    assert '<a class="skip" href="#main">' in body
    assert '<link rel="icon" href="/favicon.svg" type="image/svg+xml">' in body
    assert '<span class="who-am-i">octocat</span>' in body
    assert '<form method="post" action="/signout">' in body
    assert '<a href="/runs" aria-current="page">Runs</a>' in body
    assert '<a href="/tokens">Tokens</a>' in body
    assert '<a href="/settings">Settings</a>' in body
    assert '<a href="/audit">Audit log</a>' in body
    assert body.index('href="/tokens"') < body.index('href="/settings"')
    assert '<input type="hidden" name="next" value="/runs">' in body
    assert '<main id="main" class="frame">' in body
    assert f"<span>Footfall {footfall.__version__}</span>" in body


def test_the_tab_follows_the_page(client: Client, orchestrator: FakeOrchestrator) -> None:
    sign_in(client, orchestrator)
    body = client.get("/audit").content.decode()
    assert '<a href="/audit" aria-current="page">Audit log</a>' in body
    assert '<a href="/runs">Runs</a>' in body


def test_a_person_who_is_not_an_admin_has_the_runs_and_tokens_tabs(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    orchestrator.people[OCTOCAT] = PersonAccess(OCTOCAT, "octocat", True, False, "", [])
    body = client.get("/runs").content.decode()
    assert '<a href="/runs" aria-current="page">Runs</a>' in body
    assert '<a href="/tokens">Tokens</a>' in body
    assert '<a href="/settings">' not in body
    assert '<a href="/audit">' not in body


def test_a_signed_out_page_has_the_lockup_and_the_toggle_only(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    body = client.get("/signin").content.decode()
    assert '<a class="brand" href="/">' in body
    assert 'action="/theme"' in body
    assert '<nav class="tabs"' not in body
    assert 'action="/signout"' not in body
    assert "who-am-i" not in body


def test_the_header_asks_the_orchestrator_for_the_person_once(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    orchestrator.calls.clear()
    client.get("/runs")
    assert [name for name, _ in orchestrator.calls].count("person") == 1


def test_the_icon_tag_refuses_a_name_outside_its_alphabet() -> None:
    with pytest.raises(TemplateSyntaxError):
        Template("{% load footfall %}{% icon '../settings' %}").render(Context())


def test_the_icon_tag_refuses_a_name_that_ends_in_a_new_line() -> None:
    with pytest.raises(TemplateSyntaxError):
        Template("{% load footfall %}{% icon name %}").render(Context({"name": "moon\n"}))


@pytest.mark.parametrize(
    ("method", "address", "back"),
    [
        ("get", "/audit?before=40", "/audit?before=40"),
        ("post", "/settings/key", "/settings"),
        ("post", "/settings/people/42", "/settings"),
        ("post", "/runs/r_k7m2q4x6v3b6n5p5t2w7y4z3ab/stop", "/runs"),
        ("post", "/tokens", "/tokens"),
        ("post", "/tokens/7/revoke", "/tokens"),
        ("post", "/setup/owner", "/"),
        ("post", "/theme", "/"),
        ("get", "/signin/callback?code=SECRETCODE&state=s", "/"),
        ("get", "/setup/app?code=SECRETCODE&state=s", "/"),
        ("get", "/setup/installed?installation_id=77&setup_action=install", "/"),
    ],
)
def test_the_toggle_leads_back_to_a_page_a_get_draws_again(
    method: str, address: str, back: str
) -> None:
    assert chrome.back_to(getattr(RequestFactory(), method)(address)) == back


def test_the_toggle_on_a_page_a_post_drew_leads_to_a_page(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    orchestrator.settings_view = view()
    orchestrator.refusals["set_key"] = "That is not an Anthropic key."
    body = client.post("/settings/key", {"key": "k" * 40}).content.decode()
    found = re.search(r'name="next" value="([^"]*)"', body)
    assert found
    location = client.post("/theme", {"next": found.group(1)})["Location"]
    assert client.get(location).status_code == 200


def test_a_sign_in_callback_page_never_carries_githubs_code(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    response = client.get("/signin/callback", {"code": "SECRETCODE", "state": "wrong"})
    assert response.status_code == 400
    assert "SECRETCODE" not in response.content.decode()


def test_a_page_that_is_not_found_keeps_a_signed_in_persons_header(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    orchestrator.calls.clear()
    response = client.get("/nowhere")
    body = response.content.decode()
    assert (response.status_code, response["Cache-Control"]) == (404, "no-store")
    assert '<nav class="tabs"' in body
    assert '<div class="narrow notice">' in body
    assert "<h1>Not found</h1>" in body
    assert '<a href="/runs">Go to Runs</a>' in body
    assert "All runs" not in body
    assert [name for name, _ in orchestrator.calls].count("person") == 1


def test_a_page_that_is_not_found_is_a_card_when_signed_out(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    response = client.get("/nowhere")
    body = response.content.decode()
    assert (response.status_code, response["Cache-Control"]) == (404, "no-store")
    assert '<body class="auth">' in body
    assert '<div class="card">' in body
    assert "<h1>Not found</h1>" in body
    assert "Go to Runs" not in body


def test_the_icon_tag_draws_the_icon_inline() -> None:
    drawn = Template("{% load footfall %}{% icon 'moon' 'moon' %}").render(Context())
    assert drawn.startswith('<svg class="icon moon" aria-hidden="true" focusable="false" ')


def test_the_web_process_has_the_logos_glyph() -> None:
    copy = ROOT / "footfall/web/static/footfall-glyph.svg"
    assert copy.read_bytes() == (ROOT / "docs/design/logo/footfall-glyph.svg").read_bytes()


def test_the_header_tile_draws_the_glyph() -> None:
    tile = Template("{% load footfall %}{% logo_tile %}").render(Context())
    glyph = (ROOT / "docs/design/logo/footfall-glyph.svg").read_text()
    assert tile.startswith('<svg class="brand-tile" viewBox="0 0 200 200" aria-hidden="true"')
    assert '<rect class="tile" width="200" height="200"/>' in tile
    assert SHAPE.findall(tile) == SHAPE.findall(glyph)
    assert "<!--" not in tile
