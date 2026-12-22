"""Bind mutations to a held identity on one pinned manager connection.

Translate policy units and effective settings at the lifecycle adapter boundary.
"""

from __future__ import annotations

import asyncio
import dataclasses as dc
import enum
import typing as typ
from pathlib import Path

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from .policy import ScopePolicy

from .decisions import ManagerResult

_US_PER_PERCENT = 10_000
_CGROUP_ROOT = Path("/sys/fs/cgroup")


class Phase(enum.StrEnum):
    """Domain phases used by the coordinator after adapter decoding."""

    LIVE = "live"
    STOPPING = "stopping"
    TERMINAL = "terminal"
    UNKNOWN = "unknown"


def phase(state: str) -> Phase:
    """Use UNKNOWN unless the manager reports a recognised state.

    Parameters
    ----------
    state : str
        Raw manager active state.

    Returns
    -------
    Phase
        LIVE for active, STOPPING for deactivating, TERMINAL for inactive or failed.
    """
    return {
        "active": Phase.LIVE,
        "deactivating": Phase.STOPPING,
        "inactive": Phase.TERMINAL,
        "failed": Phase.TERMINAL,
    }.get(state, Phase.UNKNOWN)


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

    @property
    def failed(self) -> bool:
        """Classify the failed terminal phase while retaining its raw state.

        Returns
        -------
        bool
            True only for the manager state ``failed``.
        """
        return self.state == "failed"

    @property
    def result_kind(self) -> ManagerResult:
        """Classify the manager result without changing receipt evidence.

        Returns
        -------
        ManagerResult
            An empty result means UNKNOWN. Other values use from_raw.
        """
        return ManagerResult.from_raw(self.result or None)


def controls(facts: Snapshot) -> tuple[set[str], int | None]:
    """Read delegation and memory for the scope.

    Parameters
    ----------
    facts : Snapshot
        Current identity and control group from the held scope.

    Returns
    -------
    tuple[set[str], int | None]
        Delegated controllers and memory bytes, or None for unreadable memory.

    Raises
    ------
    OSError
        The parent controller file cannot be read, so delegation is unknown.
    ValueError
        The memory sample is malformed.
    """
    group = _CGROUP_ROOT / facts.group.lstrip("/")
    subtree = group.parent / "cgroup.subtree_control"
    controllers = subtree.read_text(encoding="utf-8").split()
    try:
        memory = int((group / "memory.current").read_text(encoding="utf-8"))
    except OSError:
        return set(controllers), None
    return set(controllers), memory


class Held(typ.Protocol):
    """Authority to operate on one referenced incarnation."""

    async def read(self) -> Snapshot:
        """Check the identity and return a current observation."""

    async def stop(self) -> None:
        """Request one stop."""

    async def reset(self) -> None:
        """Reset a harvested failed unit."""

    async def release(self) -> None:
        """Revoke this handle."""


class Manager(typ.Protocol):
    """One persistent user manager connection."""

    async def acquire(
        self, unit: str, token: str, invocation: str | None
    ) -> Held | None:
        """Return None only for confirmed absence."""

    async def absent(self, unit: str) -> bool:
        """Perform a non-loading lookup."""

    def close(self) -> None:
        """Drop all holds."""


class Wire(typ.Protocol):
    """Operations addressed exclusively to the pinned bus owner."""

    async def lookup(self, unit: str) -> str | None:
        """Resolve the loaded path."""

    async def inspect(self, unit: str) -> Snapshot:
        """Read both Unit and Scope properties."""

    async def send(self, method: str, unit: str) -> None:
        """Transmit one manager request without retry."""

    def close(self) -> None:
        """Disconnect the bus."""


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
        """Invalidate every handle before disconnecting the wire once.

        Returns
        -------
        None
            Repeated calls leave the session closed, even after disconnect failure.
        """
        if not self.closed:
            self.closed = True
            self.refs.clear()
            self.wire.close()

    async def absent(self, unit: str) -> bool:
        """Check without loading. Owner loss invalidates the bus.

        Parameters
        ----------
        unit : str
            Exact unit name to look up.

        Returns
        -------
        bool
            True only for confirmed absence.

        Raises
        ------
        RuntimeError
            The session was closed or the manager rejected the lookup.
        ConnectionError
            The wire cannot verify the owner or the reply.
        """
        if self.closed:
            _reject()
        return await self.wire.lookup(unit) is None

    async def acquire(
        self, unit: str, token: str, invocation: str | None
    ) -> Held | None:
        """Acquire a reference before checking the unit's identity.

        Parameters
        ----------
        unit : str
            Unique systemd unit name to inspect.
        token : str
            Expected private description token.
        invocation : str or None
            Expected invocation ID when already recorded.

        Returns
        -------
        Held or None
            A handle bound to the verified unit, or None when the unit is absent.

        Raises
        ------
        RuntimeError
            The bus is closed, ownership is ambiguous or identity mismatches.
        ConnectionError
            The manager connection or unit lookup fails.
        """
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


@dc.dataclass(frozen=True)
class Settings:
    """Translate a domain policy at the manager boundary."""

    policy: ScopePolicy

    def properties(self) -> dict[str, str]:
        """Render resource policy as systemd-run property strings.

        Returns
        -------
        dict[str, str]
            Requested systemd properties. Payload priority is applied separately.
        """
        result = {
            "RuntimeMaxSec": f"{self.policy.runtime_us}us",
            "TimeoutStopSec": f"{self.policy.grace_us}us",
            "OOMPolicy": "kill",
        }
        for key, (_, value) in self._limits().items():
            if value is not None:
                result[key] = f"{value}%" if key == "CPUQuota" else str(value)
        return result

    def _limits(self) -> dict[str, tuple[str, int | None]]:
        """Pair optional property names with the controller that enforces them."""
        return {
            "CPUQuota": ("cpu", self.policy.cpu_percent),
            "MemoryMax": ("memory", self.policy.memory_bytes),
            "MemorySwapMax": ("memory", self.policy.swap_bytes),
            "TasksMax": ("pids", self.policy.tasks),
            "IOWeight": ("io", self.policy.io_weight),
        }

    def _expected(self, controllers: cabc.Collection[str]) -> dict[str, object]:
        """Translate requested units only for delegated controllers."""
        expected: dict[str, object] = {
            "RuntimeMaxUSec": self.policy.runtime_us,
            "TimeoutStopUSec": self.policy.grace_us,
            "OOMPolicy": "kill",
        }
        for key, (controller, value) in self._limits().items():
            if value is None:
                continue
            if controller not in controllers:
                message = f"missing delegated controller: {controller}"
                raise ValueError(message)
            if key == "CPUQuota":
                expected["CPUQuotaPerSecUSec"] = value * _US_PER_PERCENT
            else:
                expected[key] = value
        return expected

    def verify(
        self, settings: cabc.Mapping[str, object], controllers: cabc.Collection[str]
    ) -> None:
        """Require delegated controllers and exact values before consent.

        Parameters
        ----------
        settings : Mapping[str, object]
            Unwrapped properties read from the selected scope.
        controllers : Collection[str]
            Controllers enabled for the scope's parent.

        Raises
        ------
        ValueError
            A requested controller is unavailable or a property differs.
        """
        for key, setting in self._expected(controllers).items():
            actual = settings.get(key)
            if type(actual) is not type(setting) or actual != setting:
                message = f"missing or rejected scope property: {key}"
                raise ValueError(message)
