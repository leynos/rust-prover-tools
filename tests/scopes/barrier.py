"""Implement the helper's single-use consent channel.

The reporter calls release to check the helper's credentials and membership
before sending consent. The helper calls await_consent with its own deadline.
Closing the write side makes every denial terminal for this helper instance.
"""

from __future__ import annotations

import os
import socket
import struct
import typing as typ
from time import monotonic

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def release(
    channel: socket.socket,
    owns: cabc.Callable[[int], bool],
    cancelled: cabc.Callable[[], bool],
    deadline: float,
) -> None:
    """Close the write side on every outcome so consent cannot be replayed."""
    credentials = struct.Struct("iII")
    try:
        raw = channel.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, credentials.size
        )
        pid, peer_uid, _ = credentials.unpack(raw)
        if peer_uid != os.getuid() or pid <= 0:
            return
        if not owns(pid):
            return
        remaining = deadline - monotonic()
        if remaining > 0 and not cancelled():
            channel.settimeout(remaining)
            channel.sendall(b"!")
    finally:
        channel.shutdown(socket.SHUT_WR)


def await_consent(channel: socket.socket, deadline: float) -> bool:
    """Fail closed on lost reporter or late delivery."""
    remaining = deadline - monotonic()
    if remaining <= 0:
        return False
    channel.settimeout(remaining)
    try:
        return channel.recv(1) == b"!" and monotonic() < deadline
    except OSError:
        return False
