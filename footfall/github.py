"""Talking to GitHub as the Footfall GitHub App.

The App proves who it is with a short-lived token that it signs with its private key.
"""

import base64
import json
from typing import Any

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

__all__ = ["app_token"]


_BAD_KEY = "the GitHub App's private key must be an unencrypted RSA private key in PEM"


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _part(value: dict[str, Any]) -> str:
    return _encode(json.dumps(value, separators=(",", ":")).encode())


def app_token(client_id: str, private_key: str, now: float) -> str:
    """The App's RS256 token: it starts a minute ago, for clock drift, and lasts ten minutes.

    `private_key` is the PEM text GitHub gave. `now` is seconds since the epoch. A key that
    is not an unencrypted RSA private key in PEM raises `ValueError`. The message never
    quotes the key.
    """
    try:
        key = serialization.load_pem_private_key(private_key.encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise ValueError(_BAD_KEY) from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError(_BAD_KEY)
    header = _part({"alg": "RS256", "typ": "JWT"})
    claims = _part({"iat": int(now) - 60, "exp": int(now) + 540, "iss": client_id})
    signed = f"{header}.{claims}"
    signature = key.sign(signed.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{signed}.{_encode(signature)}"
