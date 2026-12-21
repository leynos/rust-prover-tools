"""Exercise the pinned asyncio connection boundary without a live user bus."""

from __future__ import annotations

import asyncio
import sys
import typing as typ

import pytest

from rust_prover_tools.scopes import bus

if typ.TYPE_CHECKING:
    import socket


@pytest.mark.skipif(sys.platform != "linux", reason="Linux-only D-Bus adapter")
def test_connect_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stalled socket connect must yield and be cancelled on the caller's loop."""
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/missing-probe-bus")
    monkeypatch.setattr(bus, "_CONNECT_SECONDS", 0.1, raising=False)
    observed = []

    async def probe() -> None:
        """Stand in for an indefinitely stalled Unix connect."""
        loop = asyncio.get_running_loop()

        async def stall(sock: socket.socket, name: str) -> None:
            """Observe the descriptor and never complete."""
            assert asyncio.get_running_loop() is loop, "wrong bus event loop"
            assert not sock.getblocking(), "blocking user bus socket"
            assert name == "/missing-probe-bus", "unexpected destination"
            observed.append(sock)
            await asyncio.Event().wait()

        monkeypatch.setattr(loop, "sock_connect", stall)
        with pytest.raises(TimeoutError):
            await bus.open_wire()

    asyncio.run(probe())
    assert len(observed) == 1, "connect never awaited or replayed"
    assert observed[0].fileno() == -1, "leaked timed-out descriptor"
