"""What every page shares: the header with its tabs, the theme toggle, and the footer."""

import re
from pathlib import Path

import pytest
from django.template import Context, Template, TemplateSyntaxError
from django.test import Client

from footfall.orchestrator.client import PersonAccess
from tests.test_web import DOMAIN, INSTALLED, OCTOCAT, orchestrator, sign_in, the_domain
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
    assert '<a href="/settings">Settings</a>' in body
    assert '<a href="/audit">Audit log</a>' in body
    assert '<input type="hidden" name="next" value="/runs">' in body
    assert '<main id="main" class="frame">' in body
    assert "<span>Footfall 0.1.0</span>" in body


def test_the_tab_follows_the_page(client: Client, orchestrator: FakeOrchestrator) -> None:
    sign_in(client, orchestrator)
    body = client.get("/audit").content.decode()
    assert '<a href="/audit" aria-current="page">Audit log</a>' in body
    assert '<a href="/runs">Runs</a>' in body


def test_a_person_who_is_not_an_admin_has_only_the_runs_tab(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    orchestrator.people[OCTOCAT] = PersonAccess(OCTOCAT, "octocat", True, False, "", [])
    body = client.get("/runs").content.decode()
    assert '<a href="/runs" aria-current="page">Runs</a>' in body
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
