"""The rules Footfall fixes for its OAuth server: which redirect addresses a client may use, where
a client returns to, and how a client is named on one line."""

import pytest
from django.test import override_settings
from oauth2_provider.models import Application

from footfall.web import oauth
from tests.oauth_flows import CLAUDE_CALLBACK, LOCAL_CALLBACK

CLAUDE = "https://claude.ai/api/mcp/auth_callback"


@pytest.mark.parametrize(
    ("given", "registered", "allowed"),
    [
        (CLAUDE, [CLAUDE], True),
        (CLAUDE, ["https://example.org/cb", CLAUDE], True),
        ("https://claude.ai:8443/api/mcp/auth_callback", [CLAUDE], False),
        ("https://claude.ai/api/mcp/auth_callback/", [CLAUDE], False),
        ("https://claude.ai/api/mcp/auth_callback?x=1", [CLAUDE], False),
        ("https://claude.ai/api/mcp/auth_callback#f", [CLAUDE], False),
        ("https://u@claude.ai/api/mcp/auth_callback", [CLAUDE], False),
        ("http://claude.ai/api/mcp/auth_callback", [CLAUDE], False),
        ("https://CLAUDE.ai/api/mcp/auth_callback", [CLAUDE], True),
        ("https://claude.ai/api/mcp/auth_callback", [], False),
        ("http://localhost:54321/callback", ["http://localhost/callback"], True),
        ("http://localhost:61999/callback", ["http://localhost/callback"], True),
        ("http://127.0.0.1:54321/callback", ["http://localhost/callback"], False),
        ("http://[::1]:61999/callback", ["http://[::1]/callback"], True),
        ("http://127.0.0.1:54321/callback", ["http://127.0.0.1:61999/callback"], True),
        ("http://localhost:54321/other", ["http://localhost/callback"], False),
        ("http://localhost:54321/callback?x=1", ["http://localhost/callback"], False),
        ("http://localhost:54321/callback", ["https://localhost/callback"], False),
        ("https://localhost:54321/callback", ["http://localhost/callback"], False),
        ("http://example.org:54321/callback", ["http://example.org/callback"], False),
        ("http://example.org/callback", ["http://example.org/callback"], False),
        ("http://localhost:99999/callback", ["http://localhost/callback"], False),
        ("claude://callback", ["claude://callback"], False),
        ("", [CLAUDE], False),
    ],
)
def test_redirect_allowed(given: str, registered: list[str], allowed: bool) -> None:
    assert oauth.redirect_allowed(given, registered) is allowed


def test_returns_to_names_a_loopback_host_this_computer() -> None:
    assert oauth.returns_to(CLAUDE_CALLBACK) == "claude.ai"
    assert oauth.returns_to(LOCAL_CALLBACK) is None
    assert oauth.returns_to("http://[::1]:61999/callback") is None
    assert oauth.returns_to("http://127.0.0.1:54321/callback") is None


@pytest.mark.parametrize(
    ("name", "named"),
    [
        ("Claude\n‮Code", "Claude Code"),
        ("  Claude   Code  ", "Claude Code"),
        ("C" * 80, "C" * 64),
        ("", "claude.ai"),
        ("‮\n", "claude.ai"),
    ],
)
def test_a_client_is_named_on_one_line(name: str, named: str) -> None:
    application = Application(name=name)
    assert oauth.client_name(application, CLAUDE_CALLBACK) == named


def test_the_issuer_and_the_resource_come_from_the_domain() -> None:
    with override_settings(DOMAIN="footfall.example"):
        assert oauth.issuer() == "https://footfall.example"
        assert oauth.resource() == "https://footfall.example/mcp"
