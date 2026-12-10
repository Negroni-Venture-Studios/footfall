"""Bearer authorisation (RFC 6750): which caller a request comes from, or none."""

import re
from collections.abc import Callable, Hashable, Mapping
from dataclasses import dataclass

# RFC 6750, section 2.1: b64token. Anything else is refused before the host sees it.
_TOKEN = re.compile(r"[A-Za-z0-9\-._~+/]+=*")
# The resource's metadata address goes inside a quoted string in WWW-Authenticate.
_ADDRESS = re.compile(
    r"(https://|http://(localhost|127\.0\.0\.1)(:\d+)?(/|$))[\x21\x23-\x5b\x5d-\x7e]*"
)


@dataclass(frozen=True)
class BearerAuth:
    """How an App asks for a bearer token.

    ``authorise`` turns a token into a caller, or returns None to refuse it. The caller is
    passed to each handler before its arguments.
    """

    resource_metadata: str
    authorise: Callable[[str], Hashable | None]

    def __post_init__(self) -> None:
        if not _ADDRESS.fullmatch(self.resource_metadata):
            raise ValueError(
                "resource_metadata must be an https address, or http on localhost or "
                "127.0.0.1, in printable ASCII with no quote or backslash"
            )

    def challenge(self, refused: bool) -> str:
        """The WWW-Authenticate value for a 401 (RFC 9728, section 5.1)."""
        value = f'Bearer resource_metadata="{self.resource_metadata}"'
        return value + ', error="invalid_token"' if refused else value

    def caller(self, headers: Mapping[str, str]) -> tuple[Hashable | None, bool]:
        """The caller for these lowered headers, and whether a bearer token was refused.

        A cookie is never a credential, and another scheme counts as no token.
        """
        scheme, _, rest = headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            return None, False
        token = rest.lstrip(" ")
        if not _TOKEN.fullmatch(token):
            return None, True
        found = self.authorise(token)
        return found, found is None
