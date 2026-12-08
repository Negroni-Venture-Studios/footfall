"""Tests for `footfall.tarball`: unpacking a commit's tarball within a disk budget."""

import gzip
import io
import shutil
import tarfile
from pathlib import Path

import pytest

from footfall import tarball
from footfall.tarball import TarballError, extract
from tests.folders import noise

COMMIT = "abc1234" + "0" * 33
TOP = "o-r-abc1234"


class Trickle(io.BytesIO):
    """A stream whose reads come back short, as a network body's can."""

    def read(self, size: int | None = -1) -> bytes:
        return super().read(100 if size is None or size < 0 else min(size, 100))

    def read1(self, size: int | None = -1) -> bytes:
        return self.read(size)


class OneByte(Trickle):
    """A stream that gives a byte a read, as the slowest network body does."""

    def read(self, size: int | None = -1) -> bytes:
        return io.BytesIO.read(self, 1 if size != 0 else 0)


def _directory(name: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    return info


def _link(name: str, kind: bytes, target: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = target
    return info


def _device(name: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = tarfile.CHRTYPE
    info.devmajor, info.devminor = 1, 3
    return info


def _file(name: str, data: bytes, mode: int = 0o644) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    return info, data


def build(*members: tarfile.TarInfo | tuple[tarfile.TarInfo, bytes], top: bool = True) -> bytes:
    """A gzipped tarball in the shape GitHub sends: a pax global header, then the top folder."""
    raw = io.BytesIO()
    with tarfile.open(
        fileobj=raw, mode="w", format=tarfile.PAX_FORMAT, pax_headers={"comment": COMMIT}
    ) as tar:
        if top:
            tar.addfile(_directory(f"{TOP}/"))
        for member in members:
            if isinstance(member, tuple):
                tar.addfile(member[0], io.BytesIO(member[1]))
            else:
                tar.addfile(member)
    return gzip.compress(raw.getvalue())


def refused(data: bytes, destination: Path, reason: str, **kwargs: int) -> None:
    budget = kwargs.pop("budget", 10**6)
    with pytest.raises(TarballError) as caught:
        extract(Trickle(data), destination, commit=COMMIT, budget=budget, **kwargs)
    assert caught.value.reason == reason
    assert not destination.exists()


@pytest.fixture
def work(tmp_path: Path) -> Path:
    """A folder holding an empty sibling, where a path that leads out would land."""
    (tmp_path / "work" / "sibling").mkdir(parents=True)
    return tmp_path / "work"


def assert_nothing_outside(work: Path) -> None:
    assert [path.name for path in work.iterdir()] == ["sibling"]
    assert list((work / "sibling").iterdir()) == []


def test_extract_strips_the_top_folder(work: Path) -> None:
    data = build(
        _directory(f"{TOP}/app/"),
        _file(f"{TOP}/app/x.txt", b"hello from x"),
        _file(f"{TOP}/run.sh", b"#!/bin/sh\n", mode=0o755),
    )
    destination = work / "ws"
    extract(Trickle(data), destination, commit=COMMIT, budget=10**6)
    assert (destination / "app" / "x.txt").read_bytes() == b"hello from x"
    assert (destination / "run.sh").stat().st_mode & 0o100
    assert sorted(path.name for path in destination.iterdir()) == ["app", "run.sh"]


def test_a_stream_that_gives_one_byte_a_read_still_extracts(work: Path) -> None:
    data = build(_file(f"{TOP}/run.sh", b"#!/bin/sh\n"), _file(f"{TOP}/x.txt", b"hello from x"))
    destination = work / "ws"
    extract(OneByte(data), destination, commit=COMMIT, budget=10**6)
    assert (destination / "x.txt").read_bytes() == b"hello from x"
    assert (destination / "run.sh").read_bytes() == b"#!/bin/sh\n"


def test_an_absolute_path_is_refused_and_nothing_is_left(work: Path) -> None:
    data = build(_file(f"{work}/sibling/x.txt", b"nope"))
    refused(data, work / "ws", tarball.UNSAFE_PATH.format(sha7="abc1234"))
    assert_nothing_outside(work)


def test_a_dotdot_path_is_refused(work: Path) -> None:
    data = build(_file(f"{TOP}/../sibling/x.txt", b"nope"))
    refused(data, work / "ws", tarball.UNSAFE_PATH.format(sha7="abc1234"))
    assert_nothing_outside(work)


def test_a_symlink_leading_out_is_refused(work: Path) -> None:
    data = build(
        _link(f"{TOP}/a", tarfile.SYMTYPE, "../sibling"),
        _file(f"{TOP}/a/x.txt", b"nope"),
    )
    refused(data, work / "ws", tarball.UNSAFE_PATH.format(sha7="abc1234"))
    assert_nothing_outside(work)


def test_a_hard_link_leading_out_is_refused(work: Path) -> None:
    (work / "sibling" / "secret").write_text("s")
    data = build(_link(f"{TOP}/h", tarfile.LNKTYPE, f"{TOP}/../sibling/secret"))
    refused(data, work / "ws", tarball.UNSAFE_PATH.format(sha7="abc1234"))
    assert [path.name for path in (work / "sibling").iterdir()] == ["secret"]
    assert [path.name for path in work.iterdir()] == ["sibling"]


def test_a_hard_link_beside_the_top_folder_is_refused(work: Path) -> None:
    (work / "sibling" / "secret").write_text("s")
    data = build(_link(f"{TOP}/h", tarfile.LNKTYPE, str(work / "sibling" / "secret")))
    refused(data, work / "ws", tarball.UNSAFE_PATH.format(sha7="abc1234"))
    assert [path.name for path in work.iterdir()] == ["sibling"]
    assert [path.name for path in (work / "sibling").iterdir()] == ["secret"]


def test_a_device_is_refused(work: Path) -> None:
    data = build(_device(f"{TOP}/null"))
    refused(data, work / "ws", tarball.UNSAFE_PATH.format(sha7="abc1234"))


def test_a_member_beside_the_top_folder_is_refused(work: Path) -> None:
    data = build(_file("other-folder/x.txt", b"nope"))
    refused(data, work / "ws", tarball.UNSAFE_PATH.format(sha7="abc1234"))
    assert_nothing_outside(work)


def test_a_file_in_place_of_the_top_folder_is_refused(work: Path) -> None:
    data = build(_file("just-a-file", b"nope"), top=False)
    refused(data, work / "ws", tarball.UNSAFE_PATH.format(sha7="abc1234"))


def test_a_fifo_is_refused(work: Path) -> None:
    info = tarfile.TarInfo(f"{TOP}/pipe")
    info.type = tarfile.FIFOTYPE
    refused(build(info), work / "ws", tarball.UNSAFE_PATH.format(sha7="abc1234"))


def test_a_hard_link_to_an_earlier_file_is_kept(work: Path) -> None:
    data = build(
        _file(f"{TOP}/a.txt", b"shared"),
        _link(f"{TOP}/b.txt", tarfile.LNKTYPE, f"{TOP}/a.txt"),
    )
    extract(Trickle(data), work / "ws", commit=COMMIT, budget=10**6)
    assert (work / "ws" / "b.txt").read_bytes() == b"shared"


def test_a_hard_link_to_a_folder_is_unreadable(work: Path) -> None:
    data = build(_directory(f"{TOP}/d/"), _link(f"{TOP}/h", tarfile.LNKTYPE, f"{TOP}/d"))
    refused(data, work / "ws", tarball.UNREADABLE.format(sha7="abc1234"))


def test_a_hard_link_to_a_later_member_is_unreadable(work: Path) -> None:
    data = build(
        _link(f"{TOP}/h", tarfile.LNKTYPE, f"{TOP}/later.txt"),
        _file(f"{TOP}/later.txt", b"x"),
    )
    refused(data, work / "ws", tarball.UNREADABLE.format(sha7="abc1234"))


def test_an_archive_with_no_members_is_unreadable(work: Path) -> None:
    refused(gzip.compress(bytes(1024)), work / "ws", tarball.UNREADABLE.format(sha7="abc1234"))


def test_an_archive_of_only_the_top_folder_is_accepted(work: Path) -> None:
    extract(Trickle(build()), work / "ws", commit=COMMIT, budget=10**6)
    assert list((work / "ws").iterdir()) == []


def _tar_bytes(*members: tuple[tarfile.TarInfo, bytes]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        tar.addfile(_directory(f"{TOP}/"))
        for info, data in members:
            tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


def test_a_huge_pax_header_is_unreadable_though_it_compresses_small(work: Path) -> None:
    info, data = _file(f"{TOP}/a.txt", b"x")
    info.pax_headers = {"comment": "y" * 2_000_000}
    gzipped = gzip.compress(_tar_bytes((info, data)))
    assert len(gzipped) < 10_000
    refused(gzipped, work / "ws", tarball.UNREADABLE.format(sha7="abc1234"), most_entries=3)


def test_a_symlink_with_a_target_of_a_hundred_kibibytes_is_unreadable(work: Path) -> None:
    # git archive writes a symlink's whole target as a pax linkpath record, which tarfile
    # reads whole into memory.
    link = _link(f"{TOP}/l", tarfile.SYMTYPE, "t" * 100 * 1024)
    gzipped = gzip.compress(_tar_bytes((link, b"")))
    refused(gzipped, work / "ws", tarball.UNREADABLE.format(sha7="abc1234"))


def _header_of(kind: bytes, size: int) -> bytes:
    """A tarball whose second member is a header of `kind` that claims `size` bytes of body."""
    odd = tarfile.TarInfo("././@LongLink" if kind in (b"K", b"L") else "pax")
    odd.type = kind
    odd.size = size
    raw = _directory(f"{TOP}/").tobuf(tarfile.GNU_FORMAT, "utf-8", "surrogateescape")
    raw += odd.tobuf(tarfile.GNU_FORMAT, "utf-8", "surrogateescape")
    raw += bytes(-(-size // 512) * 512) + bytes(1024)
    return gzip.compress(raw)


@pytest.mark.parametrize(
    "kind",
    [
        tarfile.XHDTYPE,
        tarfile.XGLTYPE,
        tarfile.SOLARIS_XHDTYPE,
        tarfile.GNUTYPE_LONGNAME,
        tarfile.GNUTYPE_LONGLINK,
    ],
)
def test_a_header_record_over_the_most_header_is_unreadable_before_it_is_read(
    work: Path, kind: bytes
) -> None:
    assert tarball.MOST_HEADER == 64 * 1024
    refused(
        _header_of(kind, tarball.MOST_HEADER + 1),
        work / "ws",
        tarball.UNREADABLE.format(sha7="abc1234"),
    )


def test_a_pax_header_just_under_the_most_header_is_read(work: Path) -> None:
    info, data = _file(f"{TOP}/a.txt", b"x")
    info.pax_headers = {"comment": "y" * (tarball.MOST_HEADER - 1024)}
    extract(
        Trickle(gzip.compress(_tar_bytes((info, data)))),
        work / "ws",
        commit=COMMIT,
        budget=10**6,
    )
    assert (work / "ws" / "a.txt").read_bytes() == b"x"


def test_a_long_run_after_the_end_of_the_archive_is_refused(work: Path) -> None:
    tar = _tar_bytes(_file(f"{TOP}/a.txt", b"x"))
    gzipped = gzip.compress(tar + bytes(2_000_000))
    assert len(gzipped) < 10_000
    refused(
        gzipped,
        work / "ws",
        tarball.OVER_BUDGET.format(sha7="abc1234", mib=0),
        budget=100_000,
        most_entries=3,
    )


@pytest.mark.parametrize("first", ["file", "folder"])
def test_members_that_clash_on_disk_raise_an_oserror_and_leave_nothing(
    work: Path, first: str
) -> None:
    """Pins what Task 5 relies on: an OSError subclass escapes, and the destination is gone."""
    if first == "file":
        data = build(_file(f"{TOP}/a", b"x"), _file(f"{TOP}/a/b", b"y"))
    else:
        data = build(_directory(f"{TOP}/a/"), _file(f"{TOP}/a", b"y"))
    with pytest.raises(OSError):
        extract(Trickle(data), work / "ws", commit=COMMIT, budget=10**6)
    assert not (work / "ws").exists()


def test_a_hard_link_to_a_file_that_is_not_there_is_unreadable(work: Path) -> None:
    data = build(_link(f"{TOP}/h", tarfile.LNKTYPE, f"{TOP}/missing"))
    refused(data, work / "ws", tarball.UNREADABLE.format(sha7="abc1234"))


def test_files_over_the_budget_are_refused(work: Path) -> None:
    data = build(_file(f"{TOP}/big.txt", b"a" * 1001))
    refused(data, work / "ws", tarball.OVER_BUDGET.format(sha7="abc1234", mib=0), budget=1000)


def test_a_download_over_the_budget_is_refused_even_when_it_unpacks_smaller(work: Path) -> None:
    data = build(_file(f"{TOP}/noise.bin", noise(7, 990)))
    assert len(data) > 1000
    refused(data, work / "ws", tarball.OVER_BUDGET.format(sha7="abc1234", mib=0), budget=1000)


def test_the_budget_is_given_in_mebibytes(work: Path) -> None:
    budget = 2 * 2**20 + 5
    data = build(_file(f"{TOP}/big.txt", b"a" * (budget + 1)))
    refused(data, work / "ws", tarball.OVER_BUDGET.format(sha7="abc1234", mib=2), budget=budget)


def test_more_entries_than_the_most_are_refused(work: Path) -> None:
    data = build(*(_file(f"{TOP}/f{n}.txt", b"x") for n in range(4)))
    refused(data, work / "ws", tarball.TOO_MANY.format(sha7="abc1234", most=3), most_entries=3)


def test_as_many_entries_as_the_most_are_accepted(work: Path) -> None:
    data = build(*(_file(f"{TOP}/f{n}.txt", b"x") for n in range(3)))
    extract(Trickle(data), work / "ws", commit=COMMIT, budget=10**6, most_entries=3)
    assert len(list((work / "ws").iterdir())) == 3


def test_a_corrupt_stream_is_refused(work: Path) -> None:
    refused(
        b"this is not a gzip stream at all" * 10,
        work / "ws",
        tarball.UNREADABLE.format(sha7="abc1234"),
    )


def test_a_gzip_stream_of_something_other_than_a_tarball_is_refused(work: Path) -> None:
    refused(
        gzip.compress(b"plain text, not tar" * 100),
        work / "ws",
        tarball.UNREADABLE.format(sha7="abc1234"),
    )


@pytest.mark.parametrize("where", ["middle", "trailer"])
def test_a_truncated_download_is_refused(work: Path, where: str) -> None:
    big = noise(3, 5000)
    data = build(_file(f"{TOP}/a.bin", big), _file(f"{TOP}/b.txt", b"last file"))
    cut = len(data) // 2 if where == "middle" else len(data) - 4
    refused(data[:cut], work / "ws", tarball.UNREADABLE.format(sha7="abc1234"))


def test_a_bad_checksum_is_refused(work: Path) -> None:
    data = bytearray(build(_file(f"{TOP}/a.txt", b"some text")))
    data[-8] ^= 0xFF  # the CRC32 in the gzip trailer
    refused(bytes(data), work / "ws", tarball.UNREADABLE.format(sha7="abc1234"))


def test_a_destination_that_exists_is_left_alone(work: Path) -> None:
    destination = work / "ws"
    destination.mkdir()
    (destination / "keep.txt").write_text("mine")
    data = build(_file(f"{TOP}/a.txt", b"new"))
    with pytest.raises(FileExistsError):
        extract(Trickle(data), destination, commit=COMMIT, budget=10**6)
    assert [path.name for path in destination.iterdir()] == ["keep.txt"]
    assert (destination / "keep.txt").read_text() == "mine"


def test_the_destination_is_private_to_its_owner_and_group(work: Path) -> None:
    extract(Trickle(build(_file(f"{TOP}/a.txt", b"x"))), work / "ws", commit=COMMIT, budget=10**6)
    assert (work / "ws").stat().st_mode & 0o007 == 0


class Failing(Trickle):
    """Serves some bytes, then fails as a dropped connection would."""

    def __init__(self, data: bytes, after: int) -> None:
        super().__init__(data)
        self.after = after

    def read(self, size: int | None = -1) -> bytes:
        if self.tell() >= self.after:
            raise OSError("connection dropped")
        return super().read(size)


def test_an_error_from_the_stream_deletes_what_was_extracted(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = noise(5, 3000)
    data = build(
        _file(f"{TOP}/first.bin", first),
        _file(f"{TOP}/second.bin", noise(6, 30000)),
    )
    destination = work / "ws"
    seen: list[bool] = []
    real_rmtree = shutil.rmtree

    def looking(path: Path, ignore_errors: bool = False) -> None:
        seen.append((destination / "first.bin").exists())
        real_rmtree(path, ignore_errors=ignore_errors)

    monkeypatch.setattr(shutil, "rmtree", looking)
    with pytest.raises(OSError, match="connection dropped"):
        extract(Failing(data, 14000), destination, commit=COMMIT, budget=10**6)
    assert seen == [True]
    assert not destination.exists()
