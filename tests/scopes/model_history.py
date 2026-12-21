"""Model held authority against an independent two-name manager map."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, rule

from rust_prover_tools.scopes.decisions import Progress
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
    failed: set[str] = dc.field(default_factory=set)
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
        state = "failed" if token in self.failed else "active"
        return Snapshot("current", state, "success", 1, 0, "/cg", {}, token)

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
            failed = self.units[unit] in self.failed
            expected = "ResetFailedUnit" if failed else "StopUnit"
            assert method == expected, "mutation in the wrong manager phase"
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
        self.progress: dict[str, Progress] = {}
        self.sent: set[tuple[str, str]] = set()
        self.seen: set[str] = set()

    @rule(unit=NAMES, acknowledged=st.booleans())
    def submit(self, unit: str, *, acknowledged: bool) -> None:
        """Model creation even without acknowledgement."""
        if unit not in self.bus.refs:
            self.serial += 1
            intent = Progress(submitted=True, diagnostic=True)
            assert intent.launch(published=True) == "submit", "missing submission"
            assert intent.launch(published=False) == "abort", "unrecorded launch"
            self.bus.expected[unit] = str(self.serial)
            self.progress[unit] = intent
            self.bus.units[unit] = str(self.serial)
            if not acknowledged:
                self.interrupt()

    @rule(unit=NAMES)
    def replace_unheld(self, unit: str) -> None:
        """Allow independent foreign reuse without changing the saved token."""
        if unit not in self.bus.refs:
            self.serial += 1
            self.bus.units[unit] = str(self.serial)

    @rule(unit=NAMES)
    def collect(self, unit: str) -> None:
        """Keep held incarnations through collection."""
        if unit not in self.bus.refs:
            self.bus.units.pop(unit, None)

    @rule(unit=NAMES)
    def recover(self, unit: str) -> None:
        """Try to reacquire with the last persisted receipt."""
        if unit in self.held:
            return
        token = self.bus.expected.get(unit, "unknown")
        state = self.progress.get(unit, Progress())
        if state.reconcile() == "clean":
            assert unit not in self.bus.expected, "lost a submitted attempt"
            return
        assert unit in self.bus.expected, "unsubmitted recovery"
        op = self.client.acquire(unit, token, None)
        if unit not in self.bus.units:
            expected = "clean" if token in self.seen else "wait"
            assert state.absent() == expected, "incorrect settlement after absence"
            assert asyncio.run(op) is None, "unexpected handle for absent unit"
        elif self.bus.units[unit] != token:
            with pytest.raises(RuntimeError):
                asyncio.run(op)
            assert unit not in self.bus.refs, "mismatch leaked a hold"
        else:
            held = asyncio.run(op)
            assert held is not None, "missing authorized handle"
            self.held[unit] = held
            self.seen.add(token)
            self.progress[unit] = dc.replace(state, known=True)

    @rule(unit=NAMES, action=st.sampled_from(("stop", "reset", "release")))
    def act(self, unit: str, action: str) -> None:
        """Settle an attempt independently of its sibling."""
        if unit not in self.held:
            return
        if action == "release":
            asyncio.run(self.held.pop(unit).release())
        else:
            self.dispatch(unit, action)

    def dispatch(self, unit: str, action: str) -> None:
        """Check the emitted operation and model durable dispatch reservations."""
        state = self.progress[unit]
        key = (self.bus.expected[unit], action)
        if action == "stop" and key[0] in self.bus.failed:
            return
        if action == "stop":
            emitted = state.active(stopping=True, requested=key in self.sent)
        else:
            self.bus.failed.add(key[0])
            assert state.terminal(failed=True, published=False) == "retain", (
                "early reset"
            )
            emitted = state.terminal(failed=True, published=True)
        if key in self.sent:
            if action == "stop":
                assert emitted == "wait", "repeat stop"
            return
        assert emitted == action, "wrong destructive action"
        self.sent.add(key)
        held = self.held[unit]
        asyncio.run(held.stop() if emitted == "stop" else held.reset())

    @rule(unit=NAMES, action=st.sampled_from(("stop", "reset")))
    def lose_reply(self, unit: str, action: str) -> None:
        """Lose the reply, interrupt and resume the same generation."""
        if unit not in self.held:
            return
        token = self.bus.expected[unit]
        if (token, action) in self.sent:
            return
        if token in self.bus.failed and action == "stop":
            return
        before = len(self.bus.actions)
        self.bus.lost = True
        with pytest.raises(TimeoutError):
            self.dispatch(unit, action)
        self.bus.lost = False
        self.interrupt()
        self.recover(unit)
        self.dispatch(unit, action)
        assert len(self.bus.actions) == before + 1, "mutation replayed on recovery"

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


def test_unacknowledged() -> None:
    """A missing launch reply preserves the pre-submission token."""
    history = History()
    history.submit("a.scope", acknowledged=False)
    history.recover("a.scope")
    assert "a.scope" in history.held, "lost submission intent"
    history.interrupt()
