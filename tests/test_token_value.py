"""An agent token's value and its digest: what the web process makes and what it sends."""

import base64
import hashlib

from footfall.token_value import DIGEST_PATTERN, PREFIX, digest, new_value
from stdmcp.auth import BearerAuth


def test_a_value_is_the_prefix_and_32_random_bytes() -> None:
    values = [new_value() for _ in range(100)]
    for value in values:
        assert len(value) == 52
        assert value.startswith("footfall_")
        assert value.startswith(PREFIX)
        rest = value.removeprefix(PREFIX)
        assert len(base64.urlsafe_b64decode(rest + "=" * (-len(rest) % 4))) == 32
    assert len(set(values)) == 100


def test_a_value_fits_the_bearer_token_syntax() -> None:
    # The handler hands a token to `authorise` only when it fits RFC 6750's syntax.
    seen: list[str] = []

    def authorise(token: str) -> str:
        seen.append(token)
        return "someone"

    auth = BearerAuth("https://footfall.example/.well-known/oauth-protected-resource", authorise)
    value = new_value()
    assert auth.caller({"authorization": f"Bearer {value}"}) == ("someone", False)
    assert seen == [value]


def test_the_digest_is_sha_256_in_hex() -> None:
    assert digest("footfall_abc") == hashlib.sha256(b"footfall_abc").hexdigest()
    assert DIGEST_PATTERN.fullmatch(digest("footfall_abc"))
    assert DIGEST_PATTERN.fullmatch(digest(new_value()))
    for bad in ("", "ABC", "a" * 63, "a" * 65, "A" * 64, "g" * 64):
        assert not DIGEST_PATTERN.fullmatch(bad)
