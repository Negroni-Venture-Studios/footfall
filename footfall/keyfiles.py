"""Key files: the GitHub App's private key, client secret and webhook secret, which only the
orchestrator reads.

Each is a file of its own in one folder. The folder is mode 0700 and each file 0600, both the
orchestrator's user's. A file is written through a temporary file in the same folder and
renamed over the old one, so a reader never meets half a key. A link is never followed, and
a file or folder another user can reach is refused rather than used. No message quotes what a
file holds.
"""

import contextlib
import os
import secrets
import stat
from pathlib import Path
from typing import Final

__all__ = ["KeyFileError", "KeyFileMissing", "read_key", "write_key"]

_FOLDER_MODE: Final = 0o700
_FILE_MODE: Final = 0o600
_NO_ACCESS: Final = 0o077


class KeyFileError(Exception):
    """A key file or its folder cannot be used. The message names it and says why."""


class KeyFileMissing(KeyFileError):
    """A key file is not there. A caller may treat that as no key, unlike the other errors."""


def _check_folder(folder: Path) -> None:
    try:
        info = folder.lstat()
    except OSError as error:
        raise KeyFileError(f"the key folder {folder} cannot be read ({error.strerror})") from None
    if not stat.S_ISDIR(info.st_mode):
        raise KeyFileError(f"the key folder {folder} is not a folder of its own")
    if info.st_uid != os.geteuid() or info.st_mode & _NO_ACCESS:
        raise KeyFileError(
            f"the key folder {folder} must belong to this user and be mode 0700, "
            f"not {stat.S_IMODE(info.st_mode):04o}"
        )


def write_key(folder: Path, name: str, text: str) -> None:
    """Write `text` as the file `name` in `folder`, replacing any file there. Makes the folder
    when it is not there. Raises KeyFileError for a folder or file this user may not trust,
    and for a write that fails."""
    try:
        folder.mkdir(mode=_FOLDER_MODE, parents=True, exist_ok=True)
    except OSError as error:
        raise KeyFileError(f"the key folder {folder} cannot be made ({error.strerror})") from None
    _check_folder(folder)
    target = folder / name
    if target.is_symlink():
        raise KeyFileError(f"the key file {target} is a link")
    temporary = folder / f".{name}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        descriptor = os.open(temporary, flags, _FILE_MODE)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise
        temporary.replace(target)
    except OSError as error:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise KeyFileError(f"the key file {target} cannot be written ({error.strerror})") from None


def read_key(folder: Path, name: str) -> str:
    """The text of the file `name` in `folder`. Raises KeyFileMissing, a KeyFileError, when it
    is missing. Raises KeyFileError when it is a link or anything but a regular file, or is
    another user's or readable by anyone else."""
    _check_folder(folder)
    path = folder / name
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise KeyFileMissing(f"the key file {path} is missing") from None
    except OSError as error:
        raise KeyFileError(f"the key file {path} cannot be opened ({error.strerror})") from None
    with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise KeyFileError(f"the key file {path} is not a regular file")
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != _FILE_MODE:
            raise KeyFileError(
                f"the key file {path} must belong to this user and be mode 0600, "
                f"not {stat.S_IMODE(info.st_mode):04o}"
            )
        try:
            return handle.read()
        except (OSError, UnicodeDecodeError):
            raise KeyFileError(f"the key file {path} cannot be read") from None
