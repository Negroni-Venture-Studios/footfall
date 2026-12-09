"""The App's manifest and the names it is built from."""

import pytest

from footfall.web.app import (
    GITHUB,
    MOST_NAME,
    app_addresses,
    authorize_url,
    callback_url,
    challenge,
    install_url,
    is_organisation_name,
    manifest,
    manifest_action,
    suggested_name,
)

DOMAIN = "footfall.example"


def expected(domain: str, members: bool) -> dict[str, object]:
    events = ["member", "membership", "organization", "repository", "team"]
    permissions = {"contents": "read", "metadata": "read"}
    if members:
        permissions["members"] = "read"
    return {
        "name": domain,
        "url": f"https://{domain}",
        "description": (
            "Footfall tests web apps the way strangers would use them. People sign in to"
            " Footfall with this App. Footfall tests the apps in the repositories you choose"
            " when you install the App."
        ),
        "redirect_url": f"https://{domain}/setup/app",
        "callback_urls": [f"https://{domain}/signin/callback"],
        "setup_url": f"https://{domain}/setup/installed",
        "public": False,
        "default_permissions": permissions,
        "hook_attributes": {"url": f"https://{domain}/github/webhook", "active": True},
        "default_events": events if members else ["repository"],
        "request_oauth_on_install": False,
        "setup_on_update": False,
    }


def test_the_manifest_for_an_organisation() -> None:
    assert manifest(DOMAIN, organisation=True) == expected(DOMAIN, members=True)


def test_the_manifest_for_a_personal_account_asks_for_no_members() -> None:
    assert manifest("stats.example.org", organisation=False) == expected(
        "stats.example.org", members=False
    )


def test_the_suggested_name_is_the_domain() -> None:
    assert suggested_name("stats.example.org") == "stats.example.org"


def test_a_domain_of_34_characters_is_the_whole_name() -> None:
    name = suggested_name("footfall.negroniventurestudios.com")
    assert name == "footfall.negroniventurestudios.com"
    assert len(name) == MOST_NAME == 34


def test_a_long_domain_is_cut_to_34_characters() -> None:
    assert suggested_name("abcdefghijklmnopqrstuvwxyzabcdefghij.example") == (
        "abcdefghijklmnopqrstuvwxyzabcdefgh"
    )


def test_a_name_cut_at_a_dot_or_a_hyphen_is_stripped() -> None:
    # The cut falls after the domain's 34th character, which here is the dot or the hyphen.
    assert suggested_name("abcdefghijklmnopqrstuvwxyzabcdefg.example") == (
        "abcdefghijklmnopqrstuvwxyzabcdefg"
    )
    assert suggested_name("abcdefghijklmnopqrstuvwxyzabcdefg-yz.example") == (
        "abcdefghijklmnopqrstuvwxyzabcdefg"
    )


def test_the_manifest_action_for_an_organisation_and_for_an_account() -> None:
    assert manifest_action("Negroni-Venture-Studios", "s1") == (
        f"{GITHUB}/organizations/Negroni-Venture-Studios/settings/apps/new?state=s1"
    )
    assert manifest_action(None, "s1") == f"{GITHUB}/settings/apps/new?state=s1"


def test_the_install_url() -> None:
    assert install_url("footfall-test") == "https://github.com/apps/footfall-test/installations/new"


@pytest.mark.parametrize("name", ["a", "Negroni-Venture-Studios", "a" * 39, "a-b-c", "9"])
def test_an_organisation_name_github_allows(name: str) -> None:
    assert is_organisation_name(name)


@pytest.mark.parametrize("name", ["", "-a", "a-", "a--b", "a" * 40, "a/b", "a.b", "a b", "a\n"])
def test_an_organisation_name_github_refuses(name: str) -> None:
    assert not is_organisation_name(name)


def test_the_callback_address() -> None:
    assert callback_url(DOMAIN) == "https://footfall.example/signin/callback"


def test_the_pkce_challenge_is_rfc_7636s_example() -> None:
    assert (
        challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")
        == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    )


def test_the_authorize_address() -> None:
    assert authorize_url("Iv23liClient", "footfall.example", "st4te", "ch4llenge") == (
        "https://github.com/login/oauth/authorize?client_id=Iv23liClient"
        "&redirect_uri=https%3A%2F%2Ffootfall.example%2Fsignin%2Fcallback&state=st4te"
        "&code_challenge=ch4llenge&code_challenge_method=S256&allow_signup=false"
    )


def test_the_addresses_to_change_are_the_manifests() -> None:
    made = manifest("footfall.example", organisation=True)
    assert app_addresses("footfall.example") == [
        ("Homepage URL", made["url"]),
        ("Callback URL", made["callback_urls"][0]),
        ("Setup URL", made["setup_url"]),
        ("Webhook URL", made["hook_attributes"]["url"]),
    ]
