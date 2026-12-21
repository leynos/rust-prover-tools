"""Model held authority against an independent two-name manager map."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, rule

from rust_prover_tools.scopes.manager import Session, Snapshot

if typ.TYPE_CHECKING:
    from rust_prover_tools.scopes.manager import Held


@dc.dataclass
class Oracle:
    """Track actual incarnations separately from the client's receipt history."""

    units: dict[str, str] = dc.field(default_factory=dict)
    refs: set[str] = dc.field(default_factory=set)
    expected: dict[str, str] = dc.field(default_factory=dict)
    actions: list[str] = dc.field(default_factory=list)
    online: bool = True
    lost: bool = False

    async def lookup(self, unit: str) -> str | None:
        """Only explicit absence is negative evidence."""
        if not self.online:
            raise ConnectionError
        return unit if unit in self.units else None

    async def inspect(self, unit: str) -> Snapshot:
        """Report the current token and invocation, regardless of expectation."""
        token = self.units[unit]
        return Snapshot("current", "active", "success", 1, 0, "/cg", {}, token)

    async def send(self, method: str, unit: str) -> None:
        """Judge every side effect against live authority, even on lost replies."""
        if method == "RefUnit":
            self.refs.add(unit)
        elif method == "UnrefUnit":
            self.refs.remove(unit)
        else:
            assert self.online, "disconnected destructive call"
            assert unit in self.refs, "mutation without a reference"
            assert self.units[unit] == self.expected[unit], "foreign stop"
            self.actions.append(method)
            if self.lost:
                raise TimeoutError

    def close(self) -> None:
        """Drop all references on connection loss."""
        self.refs.clear()
        self.online = False


NAMES = st.sampled_from(("a.scope", "b.scope"))


class History(RuleBasedStateMachine):
    """Interleave two concurrent attempts and stale cleanup requests."""

    def __init__(self) -> None:
        """Begin with no receipts and no authority."""
        super().__init__()
        self.bus = Oracle()
        self.client = Session(self.bus)
        self.held: dict[str, Held] = {}
        self.serial = 0

    @rule(unit=NAMES, acknowledged=st.booleans())
    def submit(self, unit: str, *, acknowledged: bool) -> None:
        """Model creation even without acknowledgement."""
        if unit not in self.bus.refs:
            self.serial += 1
            self.bus.units[unit] = str(self.serial)
            if acknowledged:
                self.bus.expected[unit] = str(self.serial)

    @rule(unit=NAMES)
    def collect(self, unit: str) -> None:
        """Keep held incarnations through collection."""
        if unit not in self.bus.refs:
            self.bus.units.pop(unit, None)

    @rule(unit=NAMES)
    def recover(self, unit: str) -> None:
        """Try to reacquire with the last acknowledged receipt."""
        if unit in self.held:
            return
        token = self.bus.expected.get(unit, "unknown")
        op = self.client.acquire(unit, token, None)
        if unit not in self.bus.units:
            assert asyncio.run(op) is None, "unexpected handle for absent unit"
        elif self.bus.units[unit] != token:
            with pytest.raises(RuntimeError):
                asyncio.run(op)
            assert unit not in self.bus.refs, "mismatch leaked a hold"
        else:
            held = asyncio.run(op)
            assert held is not None, "missing authorized handle"
            self.held[unit] = held

    @rule(unit=NAMES, action=st.sampled_from(("stop", "reset", "release")))
    def act(self, unit: str, action: str) -> None:
        """Stop, reset or release a held name independently of its sibling."""
        if unit in self.held:
            held = self.held[unit]
            if action == "release":
                asyncio.run(held.release())
                del self.held[unit]
            else:
                asyncio.run(held.stop() if action == "stop" else held.reset())

    @rule(unit=NAMES)
    def lose_reply(self, unit: str) -> None:
        """Lose the reply after an authorized request and count submissions."""
        if unit in self.held:
            before = len(self.bus.actions)
            self.bus.lost = True
            try:
                with pytest.raises(TimeoutError):
                    asyncio.run(self.held[unit].stop())
            finally:
                self.bus.lost = False
            assert len(self.bus.actions) == before + 1, "lost reply replayed a mutation"

    @rule()
    def interrupt(self) -> None:
        """Deny previous handles on a new connection."""
        self.client.close()
        for held in self.held.values():
            with pytest.raises(RuntimeError):
                asyncio.run(held.stop())
        self.held.clear()
        self.bus.online = True
        self.client = Session(self.bus)


TestHistory = History.TestCase
TestHistory.settings = settings(max_examples=100, stateful_step_count=40, deadline=None)


def test_reuse() -> None:
    """Replacing a token before stop must veto the destructive call."""
    bus = Oracle(units={"a": "original"}, expected={"a": "original"})
    held = asyncio.run(Session(bus).acquire("a", "original", None))
    assert held is not None, "missing original hold"
    bus.units["a"] = "replacement"
    with pytest.raises(RuntimeError):
        asyncio.run(held.stop())
    assert not bus.actions, "foreign action"


def test_lost_reply() -> None:
    """A missing stop reply cannot cause an automatic retry."""
    bus = Oracle(units={"a": "id"}, expected={"a": "id"}, lost=True)
    held = asyncio.run(Session(bus).acquire("a", "id", None))
    assert held is not None, "missing initial hold"
    with pytest.raises(TimeoutError):
        asyncio.run(held.stop())
    assert bus.actions == ["StopUnit"], "stop replayed"


def test_unknown_is_not_absent() -> None:
    """Propagate a lookup failure instead of certifying cleanup."""
    with pytest.raises(ConnectionError):
        asyncio.run(Session(Oracle(online=False)).absent("a"))


def test_stale_invocation() -> None:
    """Revoke a hold on a mismatched persisted invocation."""
    bus = Oracle(units={"a": "original"})
    with pytest.raises(RuntimeError):
        asyncio.run(Session(bus).acquire("a", "original", "old"))
    assert not bus.refs, "stale invocation retained a hold"


def test_released_handle() -> None:
    """Keep the original capability revoked when the name is reacquired."""
    bus = Oracle(units={"a": "id"}, expected={"a": "id"})
    client = Session(bus)
    first = asyncio.run(client.acquire("a", "id", None))
    assert first is not None, "missing original hold"
    asyncio.run(first.release())
    assert asyncio.run(client.acquire("a", "id", None)) is not None, (
        "reacquisition failed"
    )
    with pytest.raises(RuntimeError):
        asyncio.run(first.reset())
    assert not bus.actions, "released handle mutated unit"
