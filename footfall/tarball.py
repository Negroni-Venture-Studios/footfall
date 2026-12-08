"""Unpack a commit's tarball from GitHub into a run's workspace, safely and within a budget.

The tarball comes from outside Footfall, so nothing in it is trusted. A member that would land
outside the workspace is refused, and so is a download or an unpacked tree over the disk budget.
On any failure the workspace is deleted, so that a refused run leaves nothing behind.
"""

import gzip
import shutil
import tarfile
import zlib
from pathlib import Path
from typing import BinaryIO, Final

__all__ = [
    "MOST_ENTRIES",
    "OVER_BUDGET",
    "TOO_MANY",
    "UNREADABLE",
    "UNSAFE_PATH",
    "TarballError",
    "extract",
]

MOST_ENTRIES: Final = 100_000

OVER_BUDGET: Final = "The files at {sha7} need more than the disk budget of {mib} MiB."
TOO_MANY: Final = "The files at {sha7} have more than {most:,} entries."
UNSAFE_PATH: Final = "The files at {sha7} include a path that would land outside the run's folder."
UNREADABLE: Final = "GitHub sent files at {sha7} that Footfall could not unpack."

_CHUNK: Final = 64 * 1024


class TarballError(Exception):
    """The tarball cannot be unpacked. `reason` is text fit to show the person who asked."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Counted:
    """Reads from a stream and refuses once more than `budget` bytes have come through."""

    def __init__(self, stream: BinaryIO, budget: int, reason: str) -> None:
        self._stream = stream
        self._budget = budget
        self._reason = reason
        self._seen = 0

    def read(self, size: int = -1) -> bytes:
        data = self._stream.read(size)
        self._seen += len(data)
        if self._seen > self._budget:
            raise TarballError(self._reason)
        return data


def extract(
    stream: BinaryIO,
    destination: Path,
    *,
    commit: str,
    budget: int,
    most_entries: int = MOST_ENTRIES,
) -> None:
    """Unpack the gzipped tarball in `stream` into `destination`, without its top folder.

    `destination` must not exist. The download and the unpacked files each stay within `budget`
    bytes, and the tarball holds at most `most_entries` entries. Raises `TarballError` with the
    reason to show, and leaves no `destination` behind on any failure, whatever its type.
    """
    sha7 = commit[:7]
    over_budget = OVER_BUDGET.format(sha7=sha7, mib=budget // 2**20)
    destination.mkdir(mode=0o750)
    try:
        counted = _Counted(stream, budget, over_budget)
        top: str | None = None
        entries = 0
        total = 0

        def check(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo | None:
            nonlocal top, entries, total
            if top is None:
                top = member.name.split("/", 1)[0]
                if top in ("", ".", "..") or not member.isdir():
                    raise TarballError(UNSAFE_PATH.format(sha7=sha7))
            inside = member.name[len(top) + 1 :] if member.name.startswith(top + "/") else None
            if member.name.rstrip("/") == top and member.isdir():
                return None
            if inside is None:
                raise TarballError(UNSAFE_PATH.format(sha7=sha7))
            linkname = member.linkname
            if member.islnk():
                if not linkname.startswith(top + "/"):
                    raise TarballError(UNSAFE_PATH.format(sha7=sha7))
                linkname = linkname[len(top) + 1 :]
            entries += 1
            if entries > most_entries:
                raise TarballError(TOO_MANY.format(sha7=sha7, most=most_entries))
            if member.isreg():
                total += member.size
                if total > budget:
                    raise TarballError(over_budget)
            stripped = member.replace(name=inside, linkname=linkname, deep=False)
            return tarfile.data_filter(stripped, path)

        try:
            with gzip.GzipFile(fileobj=counted) as unzipped:  # type: ignore[call-overload]
                with tarfile.open(fileobj=unzipped, mode="r|") as archive:
                    archive.extractall(destination, filter=check)  # noqa: S202  # the data filter, via check
                # tarfile never reads the gzip trailer. Reading on to the end makes a download
                # that was cut short, or whose checksum fails, raise here.
                while unzipped.read(_CHUNK):
                    pass
        except tarfile.FilterError as error:
            raise TarballError(UNSAFE_PATH.format(sha7=sha7)) from error
        except (tarfile.TarError, EOFError, zlib.error, gzip.BadGzipFile, KeyError) as error:
            # Python 3.12 lets a hard link to a file that is not in the archive raise KeyError.
            raise TarballError(UNREADABLE.format(sha7=sha7)) from error
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise
