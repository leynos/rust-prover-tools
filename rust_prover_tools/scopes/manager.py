"""Restrict mutating operations to a verified, connection-bound reference."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ
from pathlib import Path


@dc.dataclass(frozen=True, slots=True)
class Snapshot:
    """One unit observation, retaining the raw manager settings."""

    invocation: str
    state: str
    result: str
    active_us: int
    inactive_us: int
    group: str
    settings: dict[str, object]
    token: str


def controls(facts: Snapshot) -> tuple[set[str], int | None]:
    """Read delegation and memory for the scope.

    Parameters
    ----------
    facts : Snapshot
        Current identity and control group from the held scope.

    Returns
    -------
    tuple[set[str], int | None]
        Delegated controllers and current unit memory in bytes. An unreadable
        optional memory.current sample yields None.

    Raises
    ------
    OSError
        The parent controller file cannot be read, so delegation is unknown.
    ValueError
        The memory sample is malformed.
    """
    group = Path("/sys/fs/cgroup") / facts.group.lstrip("/")
    controllers = (
        (group.parent / "cgroup.subtree_control").read_text(encoding="utf-8").split()
    )
    try:
        memory = int((group / "memory.current").read_text(encoding="utf-8"))
    except OSError:
        return set(controllers), None
    return set(controllers), memory


class Held(typ.Protocol):
    """Authority to operate on one referenced incarnation."""

    async def read(self) -> Snapshot:
        """Check the identity and return a current observation."""
        ...

    async def stop(self) -> None:
        """Request one stop."""
        ...

    async def reset(self) -> None:
        """Reset a harvested failed unit."""
        ...

    async def release(self) -> None:
        """Revoke this handle."""
        ...


class Manager(typ.Protocol):
    """One persistent user manager connection."""

    async def acquire(
        self, unit: str, token: str, invocation: str | None
    ) -> Held | None:
        """Return None only for confirmed absence."""
        ...

    async def absent(self, unit: str) -> bool:
        """Perform a non-loading lookup."""
        ...

    def close(self) -> None:
        """Drop all holds."""
        ...


class Wire(typ.Protocol):
    """Operations addressed exclusively to the pinned bus owner."""

    async def lookup(self, unit: str) -> str | None:
        """Resolve the loaded path."""
        ...

    async def inspect(self, unit: str) -> Snapshot:
        """Read both Unit and Scope properties."""
        ...

    async def send(self, method: str, unit: str) -> None:
        """Transmit one manager request without retry."""
        ...

    def close(self) -> None:
        """Disconnect the bus."""
        ...


def _reject() -> typ.Never:
    """Uncertainty never grants authority."""
    message = "scope reference or identity invalid"
    raise RuntimeError(message)


@dc.dataclass
class Session:
    """Serialize access to references shared by a single bus peer."""

    wire: Wire
    refs: set[str] = dc.field(default_factory=set, init=False)
    closed: bool = dc.field(default=False, init=False)
    lock: asyncio.Lock = dc.field(default_factory=asyncio.Lock, init=False)

    def close(self) -> None:
        """Invalidate all local handles even if disconnect fails."""
        if not self.closed:
            self.closed = True
            self.refs.clear()
            self.wire.close()

    async def absent(self, unit: str) -> bool:
        """Unknown and disconnected lookups propagate as errors."""
        if self.closed:
            _reject()
        return await self.wire.lookup(unit) is None

    async def acquire(
        self, unit: str, token: str, invocation: str | None
    ) -> Held | None:
        """Take the reference first so name reuse cannot race the identity read."""
        async with self.lock:
            if await self.absent(unit):
                return None
            if unit in self.refs or not token:
                _reject()
            try:
                await self.wire.send("RefUnit", unit)
            except BaseException:
                self.close()
                raise
            self.refs.add(unit)
            handle = _Reference(self, unit, token, invocation)
            try:
                handle.invocation = (await handle.read()).invocation
            except BaseException:
                await handle.drop()
                raise
            return handle


@dc.dataclass
class _Reference:
    """One local capability, never revived by acquiring the same name again."""

    session: Session
    unit: str
    token: str
    invocation: str | None
    released: bool = False

    async def read(self) -> Snapshot:
        """Reject stale handles, changed descriptions and replaced invocations."""
        if self.released or self.session.closed:
            _reject()
        facts = await self.session.wire.inspect(self.unit)
        if facts.token != self.token or not facts.invocation:
            _reject()
        if self.invocation is not None and facts.invocation != self.invocation:
            _reject()
        return facts

    async def _change(self, method: str) -> None:
        """Exclude unref while validating and sending one destructive call."""
        async with self.session.lock:
            await self.read()
            await self.session.wire.send(method, self.unit)

    async def stop(self) -> None:
        """Stop by exact name, retaining the hold."""
        await self._change("StopUnit")

    async def reset(self) -> None:
        """Reset only the referenced failure."""
        await self._change("ResetFailedUnit")

    async def release(self) -> None:
        """Exclude concurrent destructive calls."""
        async with self.session.lock:
            await self.drop()

    async def drop(self) -> None:
        """Drop once under the session lock, disconnecting on ambiguity."""
        if self.released or self.session.closed:
            return
        self.released = True
        self.session.refs.remove(self.unit)
        try:
            await self.session.wire.send("UnrefUnit", self.unit)
        except BaseException:
            self.session.close()
            raise


async def connect() -> Manager:
    """Open the Linux bus only on explicit scope selection."""
    from .bus import open_wire

    return Session(await open_wire())
