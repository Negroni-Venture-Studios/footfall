"""What the first-run page tells GitHub about the App: the manifest GitHub builds it from,
the addresses it is created and installed at, and the names it accepts."""

import base64
import hashlib
import re
from typing import Any, Final
from urllib.parse import urlencode

GITHUB: Final = "https://github.com"
MOST_NAME: Final = 34  # GitHub's longest name for an App

_ORGANISATION: Final = re.compile(r"(?!-)(?!.*--)[A-Za-z0-9-]{1,39}(?<!-)")
# The shape of a code GitHub sends back, which the orchestrator's socket takes.
_CODE: Final = re.compile(r"[A-Za-z0-9_-]{1,100}")


def suggested_name(domain: str) -> str:
    """The App's name: the domain, cut to what GitHub allows. GitHub keeps "Footfall" for an
    account of that name, and no two instances share a domain."""
    return domain[:MOST_NAME].rstrip(".-")


WEBHOOK_PATH: Final = "/github/webhook"
ORGANISATION_EVENTS: Final = ("member", "membership", "organization", "repository", "team")
PERSONAL_EVENTS: Final = ("repository",)
# What GitHub shows people about the App. GitHub's manifest takes no logo: the deployer
# uploads docs/design/logo/footfall-icon-campari.png on the App's settings.
DESCRIPTION: Final = (
    "Footfall tests web apps the way strangers would use them. People sign in to Footfall"
    " with this App. Footfall tests the apps in the repositories you choose when you install"
    " the App."
)


def webhook_url(domain: str) -> str:
    """Where GitHub sends the App's events."""
    return f"https://{domain}{WEBHOOK_PATH}"


def manifest(domain: str, *, organisation: bool) -> dict[str, Any]:
    """The App as GitHub's manifest flow takes it. Only an organisation's App asks to read
    its members, which is how Footfall tells who belongs, and to hear of changes to them."""
    permissions = {"contents": "read", "metadata": "read"}
    if organisation:
        permissions["members"] = "read"
    return {
        "name": suggested_name(domain),
        "url": f"https://{domain}",
        "description": DESCRIPTION,
        "redirect_url": f"https://{domain}/setup/app",
        "callback_urls": [f"https://{domain}/signin/callback"],
        "setup_url": f"https://{domain}/setup/installed",
        "public": False,
        "default_permissions": permissions,
        "hook_attributes": {"url": webhook_url(domain), "active": True},
        "default_events": list(ORGANISATION_EVENTS if organisation else PERSONAL_EVENTS),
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


def is_code(text: str) -> bool:
    """Whether `text` has the shape of a code GitHub sends back: the manifest's, or a
    sign-in's. The orchestrator refuses any other, so a page refuses it first."""
    return _CODE.fullmatch(text) is not None


def callback_url(domain: str) -> str:
    """Where GitHub sends the person back to after they sign in."""
    return f"https://{domain}/signin/callback"


def app_addresses(domain: str) -> list[tuple[str, str]]:
    """The App's four addresses on `domain`, each under the label GitHub gives it on the App's
    page, for an operator who changes the domain and has them to change."""
    return [
        ("Homepage URL", f"https://{domain}"),
        ("Callback URL", callback_url(domain)),
        ("Setup URL", f"https://{domain}/setup/installed"),
        ("Webhook URL", webhook_url(domain)),
    ]


def challenge(verifier: str) -> str:
    """The PKCE challenge for a verifier: its SHA-256, base64url without padding (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorize_url(client_id: str, domain: str, state: str, challenge: str) -> str:
    """The GitHub page that asks the person to let the App know who they are."""
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": callback_url(domain),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "allow_signup": "false",
        }
    )
    return f"{GITHUB}/login/oauth/authorize?{query}"
