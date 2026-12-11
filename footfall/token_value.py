"""An agent token's value and its digest. The web process makes the value and shows it once.
The orchestrator keeps only the digest. This module uses the standard library alone."""

import base64
import hashlib
import re
import secrets
from typing import Final

PREFIX: Final = "footfall_"
DIGEST_PATTERN: Final = re.compile(r"[0-9a-f]{64}")


def new_value() -> str:
    """`footfall_` and 32 random bytes in base64url without padding: 52 characters."""
    return PREFIX + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")


def digest(value: str) -> str:
    """The SHA-256 of the value's UTF-8 bytes, in lowercase hexadecimal."""
    return hashlib.sha256(value.encode()).hexdigest()
