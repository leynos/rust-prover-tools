"""Implement the manager wire protocol using a pinned dbus-next connection.

Manager sessions consume decoded observations and retain mutation authority.
"""

from __future__ import annotations

import asyncio
import dataclasses as dc
import logging
import os
import socket
import typing as typ
from pathlib import Path

from rust_prover_tools.observability import log_event

from .manager import Snapshot

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from dbus_next import Message
    from dbus_next.aio import MessageBus

_CONNECT_SECONDS = 4
_BUS = "org.freedesktop.DBus"
_ROOT = "/org/freedesktop/systemd1"
_SERVICE = "org.freedesktop.systemd1"


class Wire(typ.Protocol):
    """Operations addressed exclusively to the pinned bus owner."""

    async def lookup(self, unit: str) -> str | None:
        """Check ownership without loading. Owner loss invalidates the bus.

        Raises
        ------
        ConnectionError
            Lost owner or invalid reply.
        RuntimeError
            Manager error other than confirmed absence.
        """

    async def inspect(self, unit: str) -> Snapshot:
        """Read both property sets after the same ownership check.

        Raises
        ------
        ConnectionError
            Lost owner, absent unit or invalid reply.
        RuntimeError
            Manager rejected the request.
        """

    async def send(self, method: str, unit: str) -> None:
        """Transmit one manager request without retry."""

    def close(self) -> None:
        """Disconnect the bus."""


def _invalid() -> typ.Never:
    """Reject ambiguous replies and owner changes."""
    log_event(logging.getLogger(__name__), "scope.bus", state="invalid")
    message = "invalid systemd bus reply or lost manager ownership"
    raise ConnectionError(message)


def _unit_path(reply: Message) -> str:
    """Reject empty or malformed success before certifying absence."""
    if reply.signature != "o" or not reply.body:
        _invalid()
    path = reply.body[0]
    if not isinstance(path, str) or not path.startswith(_ROOT + "/unit/"):
        _invalid()
    return path


@dc.dataclass
class Bus:
    """Use a unique destination even if a new manager takes the public name."""

    connection: MessageBus
    owner: str = ""
    lost: bool = False

    def changed(self, message: Message) -> None:
        """Invalidate permanently even if the original owner later returns."""
        if (message.sender, message.member) == (
            _BUS,
            "NameOwnerChanged",
        ) and message.body[:1] == [_SERVICE]:
            log_event(logging.getLogger(__name__), "scope.bus", state="owner-change")
            self.lost = True

    def close(self) -> None:
        """Disconnect without replaying any outstanding call."""
        self.lost = True
        self.connection.disconnect()

    async def _call(self, method: str, arg: str, path: str = _ROOT) -> typ.Any:  # ruff: ignore[any-type] - wire variant
        """Bound each exchange and accept absence only from GetUnit."""
        if self.lost:
            _invalid()
        from dbus_next import Message

        dest, interface = self.owner, _SERVICE + ".Manager"
        if method in {"GetNameOwner", "AddMatch"}:
            dest, interface, path = _BUS, _BUS, "/org/freedesktop/DBus"
        elif method == "GetAll":
            interface = _BUS + ".Properties"
        body = [arg, "fail"] if method == "StopUnit" else [arg]
        request = Message(
            destination=dest,
            interface=interface,
            path=path,
            member=method,
            signature="s" * len(body),
            body=body,
        )
        async with asyncio.timeout(3):
            reply = await self.connection.call(request)
        return self._decode(method, dest, reply)

    def _decode(self, method: str, dest: str, reply: Message | None) -> typ.Any:  # ruff: ignore[any-type] - wire variant
        """Treat only a precise manager error as confirmed absence."""
        from dbus_next import MessageType

        if self.lost or reply is None:
            _invalid()
        if reply.sender != dest:
            _invalid()
        if reply.message_type == MessageType.ERROR:
            if (method, reply.error_name) == ("GetUnit", _SERVICE + ".NoSuchUnit"):
                return None
            raise RuntimeError(reply.error_name)
        if method == "GetUnit":
            return _unit_path(reply)
        return reply.body[0] if reply.body else None

    async def pin(self) -> None:
        """Subscribe before establishing the unique destination."""
        self.connection.add_message_handler(self.changed)
        await self._call(
            "AddMatch",
            f"type='signal',sender='{_BUS}',member='NameOwnerChanged',arg0='{_SERVICE}'",
        )
        self.owner = await self._call("GetNameOwner", _SERVICE)
        if not self.owner.startswith(":"):
            _invalid()

    async def _check(self) -> None:
        """Do not trust the previous owner merely because it still replies."""
        if await self._call("GetNameOwner", _SERVICE) != self.owner:
            log_event(logging.getLogger(__name__), "scope.bus", state="owner-change")
            self.lost = True
            _invalid()

    async def lookup(self, unit: str) -> str | None:
        """Check ownership without loading. See Wire.lookup for failure modes."""
        await self._check()
        return await self._call("GetUnit", unit)

    async def send(self, method: str, unit: str) -> None:
        """One exchange with the original destination."""
        await self._check()
        await self._call(method, unit)

    async def inspect(self, unit: str) -> Snapshot:
        """Translate both property sets. See Wire.inspect for failure modes."""
        path = await self.lookup(unit)
        if not path:
            _invalid()
        props = await self._call("GetAll", _SERVICE + ".Unit", path)
        scope = await self._call("GetAll", _SERVICE + ".Scope", path)
        invocation = bytes(props["InvocationID"].value)
        if props["Id"].value != unit or not any(invocation):
            _invalid()
        return Snapshot(
            invocation.hex(),
            props["ActiveState"].value,
            scope["Result"].value,
            props["ActiveEnterTimestampMonotonic"].value,
            props["InactiveEnterTimestampMonotonic"].value,
            scope["ControlGroup"].value,
            {key: item.value for key, item in scope.items()},
            props["Description"].value,
        )


async def _auth_line(channel: socket.socket) -> str:
    """Reject EOF and oversized replies before the client can spin."""
    line = bytearray()
    loop = asyncio.get_running_loop()
    for _ in range(8192):
        byte = await loop.sock_recv(channel, 1)
        if not byte:
            raise ConnectionError
        line.extend(byte)
        if line.endswith(b"\r\n"):
            return line[:-2].decode()
    raise ConnectionError


async def open_wire(*, environment: cabc.Mapping[str, str] | None = None) -> Bus:
    """Dispose of partial connections if authentication or pinning fails."""
    from dbus_next.aio import MessageBus

    class AsyncSocketBus(MessageBus):
        """Adapt dbus-next 0.2.3's synchronous construction hook on this loop."""

        def _setup_socket(self) -> None:
            """Defer connecting until the event loop can own the deadline."""
            transport, options = self._bus_address[0]
            if transport != "unix":
                _invalid()
            self.address = options.get("path") or "\0" + options["abstract"]
            self._sock = socket.socket(
                socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_NONBLOCK
            )
            self._stream = self._sock.makefile("rwb")
            self._fd = self._sock.fileno()

        async def _auth_readline(self) -> str:
            """Use the bounded reader in place of the pinned client's EOF loop."""
            return await _auth_line(self._sock)

        async def establish(self) -> None:
            """Close both file owners when connection setup fails."""
            try:
                await asyncio.get_running_loop().sock_connect(self._sock, self.address)
                await self.connect()
            except BaseException:
                self._loop.remove_reader(self._fd)
                self._loop.remove_writer(self._fd)
                self._stream.close()
                self._sock.close()
                raise

    address = _address(os.environ if environment is None else environment)
    async with asyncio.timeout(_CONNECT_SECONDS):
        connection = AsyncSocketBus(bus_address=address)
        await connection.establish()
        wire = Bus(connection)
        try:
            await wire.pin()
        except BaseException:
            wire.close()
            raise
        return wire


def _address(environment: cabc.Mapping[str, str]) -> str:
    """Resolve the selected user bus without consulting a host bus."""
    address = environment.get("DBUS_SESSION_BUS_ADDRESS")
    if not address:
        runtime = environment.get("XDG_RUNTIME_DIR")
        if not runtime:
            message = "user bus address and runtime directory are unavailable"
            raise ConnectionError(message)
        address = "unix:path=" + str(Path(runtime) / "bus")
    return address
