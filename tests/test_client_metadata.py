"""The rules a client's metadata must meet."""

import pytest

from footfall.client_metadata import (
    ClientMetadata,
    MetadataRefused,
    Refusal,
    check,
    judge,
    redirect_fit,
)

DOCUMENT = "https://claude.ai/oauth/footfall-test-client-metadata"
CALLBACK = "https://zed.example/cb"


@pytest.mark.parametrize(
    "uri",
    [
        "https://claude.ai/api/mcp/auth_callback",
        "https://zed.example:8443/cb?from=footfall",
        "https://xn--bcher-kva.example/cb",
        "http://localhost:54321/callback",
        "http://127.0.0.1/callback",
        "http://[::1]:61999/callback",
    ],
)
def test_a_fit_redirect_address_passes(uri: str) -> None:
    assert redirect_fit(uri)


@pytest.mark.parametrize(
    "uri",
    [
        "https://zed.example;script-src/cb",
        "https://zed.example /cb",
        "https://zed.example'/cb",
        "https://zed.example\r\n/cb",
        "https://Zed.example/cb",
        "https://bücher.example/cb",
        "https://zed_x.example/cb",
        "https://user@zed.example/cb",
        "https://zed.example/cb#here",
        "http://zed.example/cb",
        "https://10.0.0.1/cb",
        "https://[2001:db8::1]/cb",
        "https://zed.example:0/cb",
        "https://zed.example:65536/cb",
        "https://zed.example:/cb",
        "https:///cb",
        "javascript:alert(1)",
        "com.zed.app:/cb",
        "https://zed.example/" + "a" * 2000,
    ],
)
def test_an_unfit_redirect_address_is_refused(uri: str) -> None:
    assert not redirect_fit(uri)


def test_metadata_within_the_rules_is_kept() -> None:
    kept = check(
        {
            "client_name": "Zed",
            "redirect_uris": [CALLBACK, "http://localhost/cb"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "scope": "runs admin",
            "logo_uri": "https://zed.example/logo.png",
        }
    )
    assert kept == ClientMetadata("Zed", (CALLBACK, "http://localhost/cb"))


def test_what_is_left_out_takes_footfalls_values() -> None:
    assert check({"redirect_uris": [CALLBACK]}) == ClientMetadata("", (CALLBACK,))


def _with(**fields: object) -> dict[str, object]:
    return {"redirect_uris": [CALLBACK], **fields}


REFUSED = [
    ([], "invalid_client_metadata"),
    ({}, "invalid_redirect_uri"),
    ({"redirect_uris": []}, "invalid_redirect_uri"),
    ({"redirect_uris": [f"https://h{n}.example/cb" for n in range(11)]}, "invalid_redirect_uri"),
    ({"redirect_uris": CALLBACK}, "invalid_redirect_uri"),
    ({"redirect_uris": ["https://zed.example;x/cb"]}, "invalid_redirect_uri"),
    (_with(grant_types=["client_credentials"]), "invalid_client_metadata"),
    (_with(grant_types=["implicit"]), "invalid_client_metadata"),
    (_with(grant_types=["refresh_token"]), "invalid_client_metadata"),
    (_with(grant_types="authorization_code"), "invalid_client_metadata"),
    (_with(response_types=["token"]), "invalid_client_metadata"),
    (_with(response_types=["code", "token"]), "invalid_client_metadata"),
    (_with(token_endpoint_auth_method="client_secret_basic"), "invalid_client_metadata"),
    (_with(token_endpoint_auth_method="client_secret_post"), "invalid_client_metadata"),
    (_with(token_endpoint_auth_method="private_key_jwt"), "invalid_client_metadata"),
    (_with(client_secret=""), "invalid_client_metadata"),
    (_with(client_secret_expires_at=0), "invalid_client_metadata"),
    (_with(client_name=7), "invalid_client_metadata"),
    (_with(client_name="n" * 256), "invalid_client_metadata"),
]


@pytest.mark.parametrize(("metadata", "error"), REFUSED)
def test_metadata_outside_the_rules_is_refused(metadata: object, error: str) -> None:
    with pytest.raises(MetadataRefused) as refused:
        check(metadata)
    assert refused.value.error == error


@pytest.mark.parametrize(("metadata", "error"), REFUSED)
def test_judging_answers_the_refusal_check_raises(metadata: object, error: str) -> None:
    """The registration view takes the refusal as a value, so no exception's text reaches its
    answer."""
    with pytest.raises(MetadataRefused) as refused:
        check(metadata)
    assert judge(metadata) == Refusal(error, str(refused.value))


def test_judging_keeps_what_check_keeps() -> None:
    assert judge(_with(client_id=DOCUMENT), client_id=DOCUMENT) == check(
        _with(client_id=DOCUMENT), client_id=DOCUMENT
    )


def test_a_document_must_name_its_own_address() -> None:
    assert check(_with(client_id=DOCUMENT), client_id=DOCUMENT).redirect_uris == (CALLBACK,)
    for document in (
        _with(client_id="https://claude.ai/oauth/claude-code-client-metadata"),
        _with(),
    ):
        with pytest.raises(MetadataRefused) as refused:
            check(document, client_id=DOCUMENT)
        assert refused.value.error == "invalid_client_metadata"


# Claude's own metadata document, as Claude's web, desktop, and mobile apps served it on
# 16 December 2026. It lists a grant that Footfall does not serve.
CLAUDE = "https://claude.ai/oauth/mcp-oauth-client-metadata"
CLAUDES_DOCUMENT = {
    "client_id": CLAUDE,
    "client_name": "Claude",
    "client_uri": "https://claude.ai",
    "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
    "grant_types": [
        "authorization_code",
        "refresh_token",
        "urn:ietf:params:oauth:grant-type:jwt-bearer",
    ],
    "response_types": ["code"],
    "token_endpoint_auth_method": "none",
}


def test_a_document_may_list_grants_footfall_does_not_serve() -> None:
    """A client serves one document to every server, so it lists every grant it uses anywhere.
    Footfall ignores the grants it does not serve."""
    assert judge(CLAUDES_DOCUMENT, client_id=CLAUDE) == ClientMetadata(
        "Claude", ("https://claude.ai/api/mcp/auth_callback",)
    )


def test_a_registration_may_list_only_the_grants_footfall_serves() -> None:
    """A registration is made to Footfall alone, so it lists only what Footfall serves."""
    kept = judge(CLAUDES_DOCUMENT)
    assert isinstance(kept, Refusal)
    assert kept.error == "invalid_client_metadata"


@pytest.mark.parametrize(
    "fields",
    [
        {"grant_types": ["refresh_token", "urn:ietf:params:oauth:grant-type:jwt-bearer"]},
        {"grant_types": ["authorization_code", 7]},
        {"grant_types": "authorization_code"},
        {"response_types": ["code", "token"]},
    ],
    ids=["no code grant", "a grant that is not text", "not a list", "a token response"],
)
def test_a_document_still_needs_the_code_grant_and_response(fields: dict[str, object]) -> None:
    kept = judge({**CLAUDES_DOCUMENT, **fields}, client_id=CLAUDE)
    assert isinstance(kept, Refusal)
    assert kept.error == "invalid_client_metadata"


def test_no_refusal_repeats_what_it_was_given() -> None:
    marker = "zed-marker-31"
    cases: list[object] = [
        {"redirect_uris": [f"https://zed.example;{marker}/cb"]},
        {"redirect_uris": [marker]},
        _with(grant_types=[marker]),
        _with(response_types=[marker]),
        _with(token_endpoint_auth_method=marker),
        _with(client_secret=marker),
        _with(client_name=marker * 30),
        _with(client_id=marker),
        marker,
    ]
    for case in cases:
        with pytest.raises(MetadataRefused) as refused:
            check(case, client_id=DOCUMENT)
        assert marker not in str(refused.value)
