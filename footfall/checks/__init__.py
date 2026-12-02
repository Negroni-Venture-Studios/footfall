"""The scripted checks: what Footfall finds on every page without asking a model."""

from typing import Final

__all__ = ["CHECKS_COPY"]

# The name of the copy of the app that the checks load. No persona may have this id.
CHECKS_COPY: Final = "checks"
