"""The documentation's screenshots, taken from the real web process in a real browser.

    FOOTFALL_SCREENSHOTS=1 uv run pytest tests/test_screenshots.py

Serves the web process with a fake orchestrator holding the recorded run
(tests/screenshot_fixture.py), opens six pages in light and dark, draws a
browser window around each (tests/browser_window.py), and writes
docs/images/screenshots/<name>-light.png and -dark.png. Skipped unless
FOOTFALL_SCREENSHOTS is set, since it rewrites files in the repository.
"""

import os
from dataclasses import replace
from pathlib import Path
from typing import Final
from urllib.parse import urlparse

import pytest
from asgiref.sync import sync_to_async
from django.conf import settings
from django.test import Client, override_settings
from playwright.async_api import Browser, BrowserContext, Route, async_playwright
from playwright.async_api import Error as PlaywrightError

from footfall.orchestrator.client import App
from footfall.web import orchestrator as web_orchestrator
from footfall.web.chrome import THEME_COOKIE
from tests.browser_window import HEIGHT, MARGIN, NAMES, SCALE, SHOTS, TOOLBAR, WIDTH, window_html
from tests.screenshot_fixture import RUN_ID, load
from tests.test_web import OCTOCAT, sign_in
from tests.web_fakes import NO_APP, FakeOrchestrator

pytestmark = pytest.mark.skipif(
    not os.environ.get("FOOTFALL_SCREENSHOTS"), reason="set FOOTFALL_SCREENSHOTS=1"
)

HOST: Final = "localhost"
REPOSITORY: Final = "Negroni-Venture-Studios/tiny-tasks"
APP: Final = App(
    created=True,
    installed=True,
    slug="footfall-example-com",
    client_id="Iv1.example",
    owner="octocat",
    organisation=False,
    settings_url="https://github.com/settings/apps/footfall-example-com",
)
# Each page: its address, the text its heading holds, and whether it is shown signed in.
PAGES: Final = {
    "run": (f"/runs/{RUN_ID}", "tiny-tasks", True),
    "runs": ("/runs", "Runs", True),
    "settings": ("/settings", "Settings", True),
    "audit": ("/audit", "Audit log", True),
    "signin": ("/signin", "Sign in", False),
    "setup": ("/setup", "Set up Footfall", False),
}


def the_orchestrator() -> FakeOrchestrator:
    """A fake orchestrator that answers as the droplet's did for the recorded run."""
    recorded = load()
    return FakeOrchestrator(
        app=APP,
        runs=recorded.runs,
        pages={RUN_ID: recorded.page},
        settings_view=recorded.settings,
        audit_pages={None: recorded.audit},
        kept=int(recorded.settings.values["retention_days"].value),
    )


async def _keep_to_the_host(route: Route) -> None:
    if urlparse(route.request.url).hostname == HOST:
        await route.continue_()
    else:
        await route.abort()


async def _context(browser: Browser, theme: str, session: str | None) -> BrowserContext:
    context = await browser.new_context(
        viewport={"width": WIDTH, "height": HEIGHT - TOOLBAR},
        device_scale_factor=SCALE,
        color_scheme="dark" if theme == "dark" else "light",
        extra_http_headers={"X-Forwarded-Proto": "https"},
    )
    await context.route("**/*", _keep_to_the_host)
    cookies = {THEME_COOKIE: theme}
    if session is not None:
        cookies[settings.SESSION_COOKIE_NAME] = session
    await context.add_cookies(
        [
            {"name": name, "value": value, "url": f"https://{HOST}/", "secure": True}
            for name, value in cookies.items()
        ]
    )
    return context


async def _files_only(route: Route) -> None:
    if urlparse(route.request.url).scheme in ("file", "data"):
        await route.continue_()
    else:
        await route.abort()


async def _window_context(browser: Browser) -> BrowserContext:
    """A context for the window's page, which loads its stylesheet and fonts from disk and
    nothing from any server."""
    context = await browser.new_context(
        viewport={"width": WIDTH + 2 * MARGIN, "height": HEIGHT + 2 * MARGIN},
        device_scale_factor=SCALE,
    )
    await context.route("**/*", _files_only)
    return context


async def _framed(browser: Browser, shot: bytes, theme: str, tmp_path: Path, name: str) -> None:
    """Draw `shot` in the window and write it to the screenshots' folder. The window's page
    is opened from a file, since only a page from a file may load the stylesheet from disk."""
    page_file = tmp_path / f"{name}-{theme}.html"
    page_file.write_text(window_html(shot, theme), encoding="utf-8")
    context = await _window_context(browser)
    page = await context.new_page()
    await page.goto(page_file.as_uri())
    await page.evaluate("document.fonts.ready")
    await page.screenshot(path=str(SHOTS / f"{name}-{theme}.png"), omit_background=True)
    await context.close()


async def test_draw_the_screenshots(
    web_serving: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = the_orchestrator()
    monkeypatch.setattr(web_orchestrator, "connect", lambda: fake)
    SHOTS.mkdir(parents=True, exist_ok=True)
    with override_settings(
        DOMAIN=HOST, ALLOWED_HOSTS=[HOST], CSRF_TRUSTED_ORIGINS=[f"https://{HOST}"]
    ):
        client = Client(HTTP_HOST=HOST, HTTP_X_FORWARDED_PROTO="https")
        await sync_to_async(sign_in)(client, fake)
        # sign_in leaves the test fakes' own App and repositories. Without these two lines the
        # Runs page offers Negroni-Venture-Studios/snug beside the fixture's runs of tiny-tasks.
        fake.app = APP
        fake.people[OCTOCAT] = replace(fake.people[OCTOCAT], repositories=[REPOSITORY])
        session = client.cookies[settings.SESSION_COOKIE_NAME].value
        base = f"http://{HOST}:{web_serving}"
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            # The window's context reaches no server, not even the web process here.
            window = await _window_context(browser)
            with pytest.raises(PlaywrightError):
                await (await window.new_page()).goto(f"{base}/health")
            await window.close()
            for name in NAMES:
                path, heading, signed_in = PAGES[name]
                if name == "setup":
                    fake.app = NO_APP
                for theme in ("light", "dark"):
                    context = await _context(browser, theme, session if signed_in else None)
                    page = await context.new_page()
                    response = await page.goto(base + path)
                    assert response is not None and response.ok, (name, response)
                    assert heading in await page.locator("h1").inner_text(), name
                    assert await page.locator("html").get_attribute("data-theme") == theme
                    await page.evaluate("document.fonts.ready")
                    shot = await page.screenshot()
                    await context.close()
                    await _framed(browser, shot, theme, tmp_path, name)
            await browser.close()
