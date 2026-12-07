"""Which user is at the other end of a Unix socket, as the kernel says."""

import os
import socket
import struct

import pytest

from footfall.peers import peer_uid

NO_CREDENTIALS = 4294967295  # (uid_t)-1, what the kernel reports for a socket with no peer


class _Reports:
    """A socket whose kernel report is the bytes it is given."""

    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def getsockopt(self, level: int, option: int, size: int) -> bytes:
        return self._raw


def test_peer_uid_reports_the_user_at_the_other_end() -> None:
    left, right = socket.socketpair(socket.AF_UNIX)
    with left, right:
        assert peer_uid(left) == os.getuid()


def test_peer_uid_is_none_for_a_socket_that_cannot_say() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        assert peer_uid(sock) is None


def test_peer_uid_is_none_for_a_closed_unix_socket() -> None:
    closed = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    closed.close()
    assert peer_uid(closed) is None


def test_the_kernels_no_credentials_uid_is_none_as_a_linux_ucred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "SO_PEERCRED", 17, raising=False)
    sock = _Reports(struct.pack("iII", 1, NO_CREDENTIALS, 0))
    assert peer_uid(sock) is None  # type: ignore[arg-type]


def test_the_kernels_no_credentials_uid_is_none_as_a_macos_xucred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(socket, "SO_PEERCRED", raising=False)
    monkeypatch.setattr(socket, "LOCAL_PEERCRED", 1, raising=False)
    sock = _Reports(struct.pack("=II", 0, NO_CREDENTIALS).ljust(76, b"\0"))
    assert peer_uid(sock) is None  # type: ignore[arg-type]
