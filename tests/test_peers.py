"""Which user is at the other end of a Unix socket, as the kernel says."""

import os
import socket

from footfall.peers import peer_uid


def test_peer_uid_reports_the_user_at_the_other_end() -> None:
    left, right = socket.socketpair(socket.AF_UNIX)
    with left, right:
        assert peer_uid(left) == os.getuid()


def test_peer_uid_is_none_for_a_socket_that_cannot_say() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        assert peer_uid(sock) is None
