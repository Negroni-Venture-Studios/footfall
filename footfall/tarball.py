"""Unpack a commit's tarball from GitHub into a run's workspace, safely and within a budget.

The tarball comes from outside Footfall, so nothing in it is trusted. A member that would land
outside the workspace is refused, and so is a download or an unpacked tree over the disk budget.
On any failure the workspace is deleted, so that a refused run leaves nothing behind.
"""

import gzip
import posixpath
import shutil
import tarfile
import zlib
from pathlib import Path
from typing import Any, BinaryIO, Final, Protocol

__all__ = [
    "MOST_ENTRIES",
    "MOST_HEADER",
    "OVER_BUDGET",
    "TOO_MANY",
    "UNREADABLE",
    "UNSAFE_PATH",
    "TarballError",
    "extract",
]

MOST_ENTRIES: Final = 100_000

# The most that a pax, GNU long-name, or GNU long-link header may hold. tarfile reads one whole
# into memory, and `git archive` writes a symlink's whole target as a pax `linkpath` record.
MOST_HEADER: Final = 64 * 1024
_HEADERS: Final = (
    tarfile.XHDTYPE,
    tarfile.XGLTYPE,
    tarfile.SOLARIS_XHDTYPE,
    tarfile.GNUTYPE_LONGNAME,
    tarfile.GNUTYPE_LONGLINK,
)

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


class _Readable(Protocol):
    def read(self, size: int = -1, /) -> bytes: ...


class _Counted:
    """Reads from a stream and refuses once more than `budget` bytes have come through."""

    def __init__(self, stream: _Readable, budget: int, reason: str) -> None:
        self._stream = stream
        self._budget = budget
        self._reason = reason
        self._seen = 0
        self._failure: Exception | None = None

    def read(self, size: int = -1) -> bytes:
        # A read gives the whole `size` unless the stream ends: gzip reads the two bytes of
        # its magic number with one read and takes a short answer for a bad file.
        if self._failure is not None:
            raise self._failure
        data = b""
        while size < 0 or len(data) < size:
            try:
                more = self._stream.read(size - len(data) if size >= 0 else size)
            except Exception as error:
                if not data:
                    raise
                # What arrived is given first, so that it is unpacked; the failure follows.
                self._failure = error
                break
            if not more:
                break
            data += more
            self._seen += len(more)
            if self._seen > self._budget:
                raise TarballError(self._reason)
            if size < 0:
                break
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

    class Member(tarfile.TarInfo):
        """A member whose header record over `MOST_HEADER` is refused before it is read."""

        def _proc_member(self, tar: tarfile.TarFile) -> Any:
            # The one place that tarfile dispatches on a header's type, in 3.12 and 3.14 alike.
            if self.type in _HEADERS and self.size > MOST_HEADER:
                raise TarballError(UNREADABLE.format(sha7=sha7))
            return super()._proc_member(tar)  # type: ignore[misc]

    over_budget = OVER_BUDGET.format(sha7=sha7, mib=budget // 2**20)
    destination.mkdir(mode=0o750)
    try:
        counted = _Counted(stream, budget, over_budget)
        top: str | None = None
        entries = 0
        total = 0
        files: set[str] = set()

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
            filtered = tarfile.data_filter(stripped, path)
            if filtered is not None:
                # A hard link may name only a regular file that came before it.
                if filtered.islnk() and posixpath.normpath(filtered.linkname) not in files:
                    raise TarballError(UNREADABLE.format(sha7=sha7))
                if filtered.isreg():
                    files.add(posixpath.normpath(filtered.name))
            return filtered

        try:
            with gzip.GzipFile(fileobj=counted) as unzipped:  # type: ignore[call-overload]
                # The cap on the unpacked stream. Each entry carries at most a header block, a
                # header record of up to 8 KiB in any real repository (`Member` refuses one over
                # `MOST_HEADER`, which is what bounds memory), and padding; the archive adds a
                # pax global header, the end marker, and record padding.
                unpacked = _Counted(
                    unzipped, budget + 8 * 1024 * most_entries + 64 * 1024, over_budget
                )
                # errorlevel=2 makes an extraction error raise, not pass without a word.
                with tarfile.open(
                    fileobj=unpacked, mode="r|", errorlevel=2, tarinfo=Member
                ) as archive:  # type: ignore[call-overload]
                    archive.extractall(destination, filter=check)  # noqa: S202  # the data filter
                # tarfile never reads the gzip trailer. Reading on to the end makes a download
                # that was cut short, or whose checksum fails, raise here.
                while unpacked.read(_CHUNK):
                    pass
            if top is None:
                raise TarballError(UNREADABLE.format(sha7=sha7))
        except tarfile.FilterError as error:
            raise TarballError(UNSAFE_PATH.format(sha7=sha7)) from error
        except (tarfile.TarError, EOFError, zlib.error, gzip.BadGzipFile) as error:
            raise TarballError(UNREADABLE.format(sha7=sha7)) from error
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise
