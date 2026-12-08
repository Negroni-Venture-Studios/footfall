"""A fake GitHub for the tests of the GitHub App and its sign-in."""

from functools import cache

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


@cache
def _private_key_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def test_key() -> str:
    """A 2048-bit RSA private key in PEM, made once per test session."""
    return _private_key_pem()


# The name starts with `test_`, so tell pytest this is not a test if a test module imports it.
test_key.__test__ = False  # type: ignore[attr-defined]
