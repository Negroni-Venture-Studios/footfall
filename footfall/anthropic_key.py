"""The Anthropic API key, kept as a file on the orchestrator's key volume.

An admin pastes it into Settings and `save` writes it. A run reads it as it starts, so a key
replaced between two runs reaches the second. With no file, `ANTHROPIC_API_KEY` in the
orchestrator's environment serves, as it does on the development stack. No message or log
line here quotes the key (AGENTS.md rule 7); `save` gives back its last four characters.
"""

import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from footfall.keyfiles import KeyFileError, KeyFileMissing, read_key, write_key
from footfall.orchestrator.instance_settings import Source

__all__ = ["KEY_FILE", "KeyRefused", "read", "save"]

LOG = logging.getLogger(__name__)

KEY_FILE: Final = "anthropic-key"
_SHAPE: Final = re.compile(r"[A-Za-z0-9_-]{20,256}")


class KeyRefused(Exception):
    """The text is not shaped like an Anthropic key. The message does not quote it."""


def _fits(text: str) -> bool:
    return _SHAPE.fullmatch(text) is not None


def _folder_exists(keys: Path) -> bool:
    """False for a folder that is not there yet, which is no file and no fault. A folder that
    cannot be looked at is logged as an error, naming it and why, and raises KeyFileError."""
    try:
        keys.lstat()
    except FileNotFoundError:
        return False
    except OSError as error:
        raise KeyFileError(f"the key folder {keys} cannot be read ({error.strerror})") from None
    return True


def save(keys: Path, text: str) -> str:
    """Write the key, without the white space around it, as the key file in `keys`, and
    return its last four characters. Raises KeyRefused for text of the wrong shape, and
    KeyFileError when the folder or file cannot be used."""
    key = text.strip()
    if not _fits(key):
        raise KeyRefused("An Anthropic key is 20 to 256 letters, digits, hyphens, and underscores.")
    write_key(keys, KEY_FILE, key)
    return key[-4:]


def read(keys: Path, environ: Mapping[str, str]) -> tuple[str, Source] | None:
    """The key and where it came from: the file in `keys`, else `ANTHROPIC_API_KEY`, else
    None. A file that cannot be used, being a link, another user's or open to others, or
    holding something that is no key, is logged as an error that names it and says why but
    never quotes it, and counts as no key."""
    try:
        text = read_key(keys, KEY_FILE).strip() if _folder_exists(keys) else None
    except KeyFileMissing:
        text = None
    except KeyFileError as error:
        LOG.error("the Anthropic key is not used: %s", error)
        return None
    if text is None:
        # Not shape-checked: the environment's key is the operator's own setting, for the
        # development stack.
        found = environ.get("ANTHROPIC_API_KEY", "")
        return (found, "environment") if found else None
    if not _fits(text):
        LOG.error("the Anthropic key is not used: the file %s does not hold a key", keys / KEY_FILE)
        return None
    return text, "settings"
