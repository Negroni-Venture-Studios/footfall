import base64
import json
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from footfall.github import app_token
from tests.github_fake import test_key

NOW = 1_796_660_000.7  # not a whole second, so that the claims show they are rounded down


def _parts(token: str) -> tuple[dict[str, Any], dict[str, Any], bytes, bytes]:
    header, claims, signature = token.split(".")

    def pad(s: str) -> bytes:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

    return (
        json.loads(pad(header)),
        json.loads(pad(claims)),
        pad(signature),
        f"{header}.{claims}".encode(),
    )


def test_the_apps_token_is_signed_with_rs256_by_its_key() -> None:
    header, _, signature, signed = _parts(app_token("Iv23liClient", test_key(), NOW))
    assert header == {"alg": "RS256", "typ": "JWT"}
    key = serialization.load_pem_private_key(test_key().encode(), None)
    assert isinstance(key, rsa.RSAPrivateKey)
    key.public_key().verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())


def test_the_apps_token_starts_a_minute_ago_and_lasts_ten_minutes() -> None:
    _, claims, _, _ = _parts(app_token("Iv23liClient", test_key(), NOW))
    assert claims == {"iat": 1_796_659_940, "exp": 1_796_660_540, "iss": "Iv23liClient"}


def test_the_apps_token_has_no_padding_and_no_spaces() -> None:
    token = app_token("Iv23liClient", test_key(), NOW)
    assert "=" not in token and " " not in token


@pytest.mark.parametrize(
    "key",
    [
        "not a key",
        # PKCS#8 with an algorithm that cryptography does not know (OID 1.2.3.4).
        "-----BEGIN PRIVATE KEY-----\nMBACAQAwBwYDKgMEBQAEAgQA\n-----END PRIVATE KEY-----\n",
        # Encrypted: Footfall passes no password.
        "-----BEGIN ENCRYPTED PRIVATE KEY-----\nMBACAQAwBwYDKgMEBQAEAgQA\n"
        "-----END ENCRYPTED PRIVATE KEY-----\n",
    ],
)
def test_a_key_it_cannot_use_is_refused_with_one_message(key: str) -> None:
    with pytest.raises(ValueError, match="unencrypted RSA private key in PEM") as caught:
        app_token("Iv23liClient", key, NOW)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_a_key_that_is_not_an_rsa_private_key_is_refused_without_quoting_it() -> None:
    secret = "-----BEGIN PRIVATE KEY-----\nnot-a-real-key-zzz\n-----END PRIVATE KEY-----\n"
    with pytest.raises(ValueError) as caught:
        app_token("Iv23liClient", secret, NOW)
    assert "zzz" not in str(caught.value)
    assert caught.value.__cause__ is None
