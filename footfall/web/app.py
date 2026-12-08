"""What the first-run page tells GitHub about the App: the manifest GitHub builds it from,
the addresses it is created and installed at, and the names it accepts."""

import re
from typing import Any, Final

GITHUB: Final = "https://github.com"
MOST_NAME: Final = 34  # GitHub's longest name for an App

_ORGANISATION: Final = re.compile(r"(?!-)(?!.*--)[A-Za-z0-9-]{1,39}(?<!-)")


def suggested_name(domain: str) -> str:
    """The App's name: Footfall and the domain, cut to what GitHub allows."""
    return f"Footfall {domain}"[:MOST_NAME].rstrip(".-")


def manifest(domain: str, *, organisation: bool) -> dict[str, Any]:
    """The App as GitHub's manifest flow takes it. Only an organisation's App asks to read
    its members, which is how Footfall tells who belongs."""
    permissions = {"contents": "read", "metadata": "read"}
    if organisation:
        permissions["members"] = "read"
    return {
        "name": suggested_name(domain),
        "url": f"https://{domain}",
        "redirect_url": f"https://{domain}/setup/app",
        "callback_urls": [f"https://{domain}/signin/callback"],
        "setup_url": f"https://{domain}/setup/installed",
        "public": False,
        "default_permissions": permissions,
        "hook_attributes": {"url": f"https://{domain}/", "active": False},
        "request_oauth_on_install": False,
        "setup_on_update": False,
    }


def manifest_action(organisation: str | None, state: str) -> str:
    """Where the manifest is posted: the organisation's page, or the account's for `None`."""
    if organisation is None:
        return f"{GITHUB}/settings/apps/new?state={state}"
    return f"{GITHUB}/organizations/{organisation}/settings/apps/new?state={state}"


def install_url(slug: str) -> str:
    return f"{GITHUB}/apps/{slug}/installations/new"


def is_organisation_name(text: str) -> bool:
    """GitHub's rule for an organisation's login: 1 to 39 letters, digits, and single hyphens,
    neither first nor last."""
    return _ORGANISATION.fullmatch(text) is not None
