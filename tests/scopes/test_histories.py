"""Compare coordinator histories with the one-dispatch and first-cause rules."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ

import pytest

from rust_prover_tools.scopes import lifecycle, storage
from rust_prover_tools.scopes.decisions import Cause, Request

from .test_evidence import _events
from .test_lifecycle import Script, attempt, install, requires_linux

if typ.TYPE_CHECKING:
    from pathlib import Path

    from rust_prover_tools.scopes import ScopeEvidence, manager


@pytest.mark.parametrize("method", ["StopUnit", "ResetFailedUnit"])
@requires_linux
def test_restart_after_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    """Restart at the send boundary with no acknowledgement in the receipt."""
    reset = method == "ResetFailedUnit"
    first = install("reset" if reset else "late")
    item = dc.replace(attempt(tmp_path), diagnostic=reset)
    path = item.directory / "scope.json"
    prefix: list[bytes] = []

    async def lose(operation: str, unit: str) -> None:
        """Save exactly what a replacement reporter would see at dispatch."""
        if operation == method:
            prefix.append(path.read_bytes())
            first.done.set()
            raise ConnectionError
        await Script.send(first, operation, unit)

    monkeypatch.setattr(first, "send", lose)
    result = asyncio.run(first.run(item))
    assert result.submitted, "launch intent was lost"
    assert result.errors, "dispatch failure went unrecorded"
    assert len(prefix) == 1, "expected one original dispatch"
    path.write_bytes(prefix[0])
    second = install("restart")
    second.identity = first.identity

    async def inspect(unit: str) -> manager.Snapshot:
        """Keep the original incarnation visible into the next settlement."""
        second.calls.append("read")
        if reset:
            second.state = "failed"
        elif second.calls.count("read") > 3:
            second.state = "inactive"
        return await Script.inspect(second, unit)

    monkeypatch.setattr(second, "inspect", inspect)
    recovered = asyncio.run(lifecycle._recover_scope(second.ports, path))
    assert "RefUnit" in second.calls, "restart did not acquire the unit"
    assert "UnrefUnit" in second.calls, "restart leaked its reference"
    assert method not in second.calls, "restart replayed an uncertain dispatch"
    assert recovered == storage.load(path), "receipt differs from recovery"


@pytest.mark.parametrize("order", ["runtime", "tie", "watchdog"])
@requires_linux
def test_watchdog_order(tmp_path: Path, order: str) -> None:
    """Compare live and terminal observations across the watchdog boundary."""
    script = install("monitor")

    async def collect(record: ScopeEvidence) -> ScopeEvidence:
        """Expose the runtime event either live or only after StopUnit."""
        await asyncio.sleep(0)
        script.calls.append("observation:" + script.state)
        visible = order != "watchdog" or script.state == "inactive"
        live = script.state != "inactive"
        return dc.replace(
            record,
            stops=record.stops.observe(runtime=visible),
            escalated=live,
            journal=("kill",) if live else (),
            journal_state="complete" if live else "unreadable",
        )

    def request() -> bool | Request:
        """Delay the watchdog one turn for the runtime-first history."""
        if not script.gate.is_set():
            return False
        if order == "runtime" and script.state == "active":
            script.state = "deactivating"
            return False
        script.calls.append("watchdog")
        return Request.WATCHDOG

    script.ports.runtime.collect = collect
    record = asyncio.run(script.run(attempt(tmp_path), cancellation=request))
    assert record.escalated, "terminal read lost live escalation"
    assert record.journal == ("kill",), "lost bounded live evidence"
    assert record.journal_state == "unreadable", "terminal failure hidden"
    expected = Cause.WATCHDOG if order == "watchdog" else Cause.RUNTIME
    assert record.stops.cause == expected, "incorrect first cause"
    assert record.stops.request == Request.WATCHDOG, "lost the local request"
    events = [
        e
        for e in script.calls
        if e.startswith(("watchdog", "observation:", "StopUnit"))
    ]
    expected_events = (["observation:deactivating"] if order == "runtime" else []) + [
        "watchdog",
        "observation:" + ("deactivating" if order == "runtime" else "active"),
        "StopUnit",
        "observation:inactive",
    ]
    assert events == expected_events, f"wrong stop/observation order for {order}"


@requires_linux
def test_overlapping_recovery(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Wait for the first publication before loading a competing recovery.

    Parameters
    ----------
    tmp_path : Path
        Private attempt directory parent shared by both recoveries.
    caplog : pytest.LogCaptureFixture
        Observe the single recovery operation.
    """
    from unittest import mock

    first = install("recover")
    item = attempt(tmp_path)
    record = asyncio.run(first.run(item, cancellation=lambda: True))
    path = item.directory / "scope.json"
    storage.publish(path, dc.replace(record, cleaned=False, submitted=True))
    first.identity = (record.unit, record.token)
    second = install("restart")
    load = mock.Mock(wraps=storage.load)
    second.ports.files.load = load

    async def overlap() -> None:
        """Hold the first owner at lookup while the second requests recovery."""
        async with asyncio.timeout(3), asyncio.TaskGroup() as group:
            owner = group.create_task(lifecycle._recover_scope(first.ports, path))
            await first.gate.wait()
            waiter = group.create_task(lifecycle._recover_scope(second.ports, path))
            await asyncio.sleep(0)
            first.proceed.set()
            load.assert_not_called()
        assert owner.result().cleaned, "first recovery did not settle"
        assert waiter.result() == owner.result(), "stale recovery replaced evidence"
        assert storage.load(path) == owner.result(), "terminal receipt changed"
        assert not second.calls, "replayed manager operations"

    with caplog.at_level("DEBUG"):
        asyncio.run(overlap())
    events = _events(caplog)
    names = [e.get("event") for e in events]
    assert names.count("scope.recover.start") == 1, "duplicate recovery"
    assert names.count("scope.recover.complete") == 1, "missing settlement"
    assert record.token not in repr(events), "recovery exposed the token"
