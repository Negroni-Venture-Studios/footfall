"""Which user is at the other end of a Unix socket, as the kernel reports it.

The orchestrator, the runner, and the egress proxy's control socket all use it to decide
whom to answer.
"""

import os
import socket
import struct
from typing import Final

__all__ = [
    "ORCHESTRATOR_SOCKET_DEFAULT",
    "ORCHESTRATOR_UID",
    "SHARED_GID",
    "WEB_UID",
    "peer_uid",
    "shared_group",
]

# A folder of its own, which only the orchestrator mounts.
ORCHESTRATOR_SOCKET_DEFAULT: Final = "/run/footfall-orchestrator/orchestrator.sock"
ORCHESTRATOR_UID: Final = 10001
WEB_UID: Final = 10002
# The group that only the orchestrator and the web process are in. It owns the orchestrator's
# socket. On the host it also owns the results folder, which only the orchestrator mounts.
SHARED_GID: Final = 10003

# What the kernel reports of a Unix socket's peer: struct ucred on Linux (pid, uid, gid), and
# struct xucred on macOS and the BSDs (a version, which is 0, the uid, then the groups).
_UCRED: Final = struct.Struct("iII")
_XUCRED_HEAD: Final = struct.Struct("=II")
_XUCRED_SIZE: Final = 76
_SOL_LOCAL: Final = 0
_NO_CREDENTIALS: Final = 0xFFFFFFFF  # (uid_t)-1


def peer_uid(sock: socket.socket) -> int | None:
    """The user id of the process at the other end of a Unix socket, as the kernel reports it,
    or None if this platform, or the socket, cannot say. A uid of 4294967295, the value the
    kernel reports when a socket has no peer credentials, is also None."""
    try:
        peercred = getattr(socket, "SO_PEERCRED", None)
        if peercred is not None:
            _, uid, _ = _UCRED.unpack(sock.getsockopt(socket.SOL_SOCKET, peercred, _UCRED.size))
            return None if uid == _NO_CREDENTIALS else int(uid)
        local_peercred = getattr(socket, "LOCAL_PEERCRED", None)
        if local_peercred is not None:
            raw = sock.getsockopt(_SOL_LOCAL, local_peercred, _XUCRED_SIZE)
            version, uid = _XUCRED_HEAD.unpack_from(raw)
            return int(uid) if version == 0 and uid != _NO_CREDENTIALS else None
    except (OSError, struct.error):
        return None
    return None


def shared_group() -> int | None:
    """`SHARED_GID` when this process is in that group, else None."""
    return SHARED_GID if SHARED_GID in os.getgroups() else None
