"""Compare coordinator histories with the one-dispatch and first-cause rules."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ

import pytest

from rust_prover_tools.scopes import lifecycle, recover_scope, run_scoped, storage
from rust_prover_tools.scopes.decisions import Cause, Request

from .test_lifecycle import POLICY, Script, attempt, install

if typ.TYPE_CHECKING:
    from pathlib import Path

    from rust_prover_tools.scopes import ScopeEvidence, manager


@pytest.mark.parametrize("method", ["StopUnit", "ResetFailedUnit"])
def test_restart_after_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    """Restart at the send boundary with no acknowledgement in the receipt."""
    reset = method == "ResetFailedUnit"
    first = install(monkeypatch, "reset" if reset else "late")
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
    result = asyncio.run(run_scoped(item, POLICY))
    assert result.submitted, "launch intent was lost"
    assert result.errors, "dispatch failure went unrecorded"
    assert len(prefix) == 1, "expected one original dispatch"
    path.write_bytes(prefix[0])
    second = install(monkeypatch, "restart")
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
    recovered = asyncio.run(recover_scope(path))
    assert "RefUnit" in second.calls, "restart did not acquire the unit"
    assert "UnrefUnit" in second.calls, "restart leaked its reference"
    assert method not in second.calls, "restart replayed an uncertain dispatch"
    assert recovered == storage.load(path), "receipt differs from recovery"


@pytest.mark.parametrize("order", ["runtime", "tie", "watchdog"])
def test_watchdog_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    """Compare live and terminal observations across the watchdog boundary."""
    script = install(monkeypatch, "monitor")

    async def collect(record: ScopeEvidence) -> ScopeEvidence:
        """Expose the runtime event either live or only after StopUnit."""
        await asyncio.sleep(0)
        script.calls.append("observation:" + script.state)
        visible = order != "watchdog" or script.state == "inactive"
        return dc.replace(record, stops=record.stops.observe(runtime=visible))

    def request() -> bool | Request:
        """Delay the watchdog one turn for the runtime-first history."""
        if not script.gate.is_set():
            return False
        if order == "runtime" and script.state == "active":
            script.state = "deactivating"
            return False
        script.calls.append("watchdog")
        return Request.WATCHDOG

    lifecycle._Ports().collect = collect
    record = asyncio.run(run_scoped(attempt(tmp_path), POLICY, cancellation=request))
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
