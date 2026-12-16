"""The web process's addresses."""

from django.urls import path, register_converter

from footfall.web import (
    admin,
    chrome,
    clients,
    consent,
    endpoint,
    oauth_views,
    runs,
    setup,
    signin,
    tokens,
    views,
    webhook,
)

register_converter(runs.RunId, "run")

handler404 = "footfall.web.views.not_found"

urlpatterns = [
    path("", views.root),
    path("setup", setup.setup),
    path("setup/owner", setup.owner),
    path("setup/app", setup.created),
    path("setup/installed", setup.installed),
    path("signin", signin.signin),
    path("signin/github", signin.signin_github),
    path("signin/callback", signin.signin_callback),
    path("signout", signin.signout),
    path("settings", admin.settings_page),
    path("settings/key", admin.settings_key),
    path("settings/people/<int:person>", admin.settings_person),
    path("audit", admin.audit_page),
    path("runs", runs.runs_page, name="runs"),
    path("runs/<run:run_id>", runs.run_view, name="run"),
    path("runs/<run:run_id>/stop", runs.stop_view, name="stop"),
    path("runs/<run:run_id>/approve", runs.approve_view, name="approve"),
    path("runs/<run:run_id>/drop", runs.drop_view, name="drop"),
    path("runs/<run:run_id>/screenshots/<path:path>", runs.screenshot_view, name="screenshot"),
    path("tokens", tokens.tokens_page),
    path("tokens/<int:token>/revoke", tokens.revoke),
    path("tokens/clients/<int:approval>/revoke", tokens.revoke_client),
    path("static/<path:name>", views.asset),
    path("favicon.svg", views.favicon),
    path("theme", chrome.theme),
    path("github/webhook", webhook.receive),
    path("mcp", endpoint.mcp),
    path("oauth/authorize", consent.ConsentView.as_view()),
    path("oauth/token", oauth_views.TokenView.as_view()),
    path("oauth/revoke", oauth_views.RevokeView.as_view()),
    path("oauth/register", clients.register),
    path(".well-known/oauth-authorization-server", oauth_views.authorization_server),
    path(".well-known/oauth-protected-resource/mcp", oauth_views.protected_resource),
    path("health", views.health),
]
