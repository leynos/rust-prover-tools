"""Exercise the pinned asyncio connection boundary without a live user bus."""

from __future__ import annotations

import asyncio
import sys
import typing as typ
from unittest import mock

import pytest

from rust_prover_tools.scopes import bus, manager

if typ.TYPE_CHECKING:
    import socket


@pytest.mark.skipif(sys.platform != "linux", reason="Linux-only D-Bus adapter")
def test_connect_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stalled socket connect must yield and be cancelled on the caller's loop."""
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/missing-probe-bus")
    monkeypatch.setattr(bus, "_CONNECT_SECONDS", 0.1)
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


@pytest.mark.parametrize("body", [[], [""], ["/other"], [42]])
def test_invalid_lookup(body: list[object]) -> None:
    """Reject malformed object paths before the cleanup decision.

    Parameters
    ----------
    body : list[object]
        Invalid success payload from a scripted GetUnit call.
    """
    with pytest.raises(ConnectionError):
        bus._unit_path(mock.Mock(body=body))


@pytest.mark.skipif(sys.platform != "linux", reason="Linux-only D-Bus adapter")
def test_authentication_eof(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop on the first empty authentication read, without a real bus.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Supply a closed peer and fail immediately on a second receive.
    """
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/missing-probe-bus")

    async def probe() -> None:
        """Bound the negative control even for the unmodified client."""
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "sock_connect", mock.AsyncMock())
        monkeypatch.setattr(loop, "sock_sendall", mock.AsyncMock())
        recv = mock.AsyncMock(side_effect=[b"", AssertionError("read after EOF")])
        monkeypatch.setattr(loop, "sock_recv", recv)
        with pytest.raises(ConnectionError):
            await bus.open_wire()
        recv.assert_awaited_once()

    asyncio.run(probe())


@pytest.mark.skipif(sys.platform != "linux", reason="Linux-only D-Bus adapter")
@pytest.mark.parametrize(
    ("method", "error", "sender", "expected"),
    [
        ("GetUnit", "NoSuchUnit", ":1.5", None),
        ("GetUnit", "AccessDenied", ":1.5", RuntimeError),
        ("StopUnit", "NoSuchUnit", ":1.5", RuntimeError),
        ("GetUnit", "NoSuchUnit", ":1.6", ConnectionError),
    ],
)
def test_error_authority(
    method: str, error: str, sender: str, expected: type[Exception] | None
) -> None:
    """Only the pinned manager can certify absence for a non-loading lookup."""
    from dbus_next import MessageType

    connection = bus.Bus(mock.Mock(), owner=":1.5")
    reply = mock.Mock(
        sender=sender,
        message_type=MessageType.ERROR,
        error_name="org.freedesktop.systemd1." + error,
    )
    if expected:
        with pytest.raises(expected):
            connection._decode(method, connection.owner, reply)
    else:
        owner = mock.Mock(
            sender="org.freedesktop.DBus",
            message_type=MessageType.METHOD_RETURN,
            body=[connection.owner],
        )
        wire = mock.Mock(call=mock.AsyncMock(side_effect=[owner, reply]))
        connection = bus.Bus(wire, owner=connection.owner)
        session = manager.Session(connection)
        assert asyncio.run(session.absent("unit.scope")), "absence was not certified"
        assert [c.args[0].member for c in wire.call.await_args_list] == [
            "GetNameOwner",
            "GetUnit",
        ], "lookup dispatched a mutation"
        assert not connection.lost, "lookup revoked authority"
        assert not session.closed, "lookup closed the session"


def test_owner_loss() -> None:
    """A changed owner permanently removes authority even if it returns."""
    wire = mock.Mock()
    connection = bus.Bus(wire, owner=":1.5")
    connection.changed(
        mock.Mock(
            sender="org.freedesktop.DBus",
            member="NameOwnerChanged",
            body=["org.freedesktop.systemd1", ":1.5", ":1.6"],
        )
    )
    with pytest.raises(ConnectionError):
        asyncio.run(connection.send("StopUnit", "unit.scope"))
    wire.call.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux-only D-Bus adapter")
def test_owner_lookup_mismatch() -> None:
    """A changed lookup revokes authority before dispatch, even after restoration."""
    from dbus_next import MessageType

    reply = mock.Mock(
        sender="org.freedesktop.DBus",
        message_type=MessageType.METHOD_RETURN,
        body=[":1.6"],
    )
    wire = mock.Mock(call=mock.AsyncMock(return_value=reply))
    connection = bus.Bus(wire, owner=":1.5")
    for owner in (":1.6", ":1.5"):
        reply.body = [owner]
        with pytest.raises(ConnectionError):
            asyncio.run(connection.send("StopUnit", "unit.scope"))
        assert connection.lost, "owner mismatch must permanently revoke the connection"
    wire.call.assert_awaited_once()
    assert wire.call.await_args.args[0].member == "GetNameOwner", "unexpected dispatch"
