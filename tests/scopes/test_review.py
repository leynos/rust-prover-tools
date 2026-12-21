"""Verify review regressions through the production lifecycle and adapters."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ
from unittest import mock

import pytest

from rust_prover_tools.scopes import Request, lifecycle, run_scoped, storage

from .test_lifecycle import POLICY, attempt, install

if typ.TYPE_CHECKING:
    from pathlib import Path


def test_private_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Live diagnostics expose bounded state and category fields only."""
    script = install(monkeypatch, "observer")
    observer = mock.Mock()
    observer.line.side_effect = ValueError("private payload")
    with caplog.at_level("DEBUG"):
        result = asyncio.run(run_scoped(attempt(tmp_path), POLICY, observer=observer))
    assert result.stops.request is Request.EVIDENCE, "missing explicit stop reason"
    assert not result.interrupted, "evidence stop became cancellation"
    assert script.calls.count("StopUnit") == 1, "wrong stop count"
    events: list[dict[str, object]] = [
        typ.cast("dict[str, object]", row.event_data)
        for row in caplog.records
        if hasattr(row, "event_data")
    ]
    assert {
        "scope.run.start",
        "scope.run.complete",
        "scope.state",
        "scope.request",
        "scope.error",
    } <= {row["event"] for row in events}, "missing lifecycle events"
    for row in events:
        assert not any(
            secret in str(row)
            for secret in (result.unit, result.token, str(tmp_path), "private payload")
        ), "private content in event"


def test_internal_ports() -> None:
    """Construct distinct internal ports without changing the public interface."""
    ports = lifecycle._Ports(clock=lambda: 123)
    assert ports.clock() == 123, "clock injection ignored"


def test_evidence_reason_roundtrip(tmp_path: Path) -> None:
    """Persist evidence intent independently of a prior manager runtime cause."""
    from rust_prover_tools.scopes import Cause, Primary, Stops, Verifier

    record = lifecycle.storage.prepare(attempt(tmp_path), POLICY)
    stops = Stops().observe(Request.EVIDENCE)
    outcome = dc.replace(record, stops=stops, cleaned=True, manager="success", status=0)
    path = tmp_path / "attempt/scope.json"
    storage.publish(path, outcome)
    assert storage.load(path).stops == stops, "lost the public reason"
    assert outcome.outcome.primary is Primary.INFRASTRUCTURE, "incorrect attribution"
    assert (
        dc.replace(outcome, verifier=Verifier.FAIL).outcome.primary is Primary.VERIFIER
    ), "masked verifier failure"
    assert (
        Stops().observe(runtime=True).observe(Request.EVIDENCE).cause is Cause.RUNTIME
    ), "overwrote prior cause"


@pytest.mark.parametrize(("limit", "allowed"), [(0, False), (40, True), (-1, True)])
def test_nice_preflight(
    monkeypatch: pytest.MonkeyPatch, limit: int, *, allowed: bool
) -> None:
    """Reject unavailable priorities before creating a launcher task."""
    import resource

    monkeypatch.setattr(resource, "getrlimit", lambda _: (limit, limit))
    monkeypatch.setattr(lifecycle.launcher.os, "getpriority", lambda *_: 0)
    policy = dc.replace(POLICY, nice=-1)
    monkeypatch.setattr(
        lifecycle.launcher.Path, "read_text", lambda *_a, **_kw: "CapEff: 0"
    )
    if allowed:
        lifecycle.launcher._priority(policy)
    else:
        with pytest.raises(PermissionError, match="priority limit"):
            lifecycle.launcher._priority(policy)
        monkeypatch.setattr(
            lifecycle.launcher.Path, "read_text", lambda *_a, **_kw: "CapAmb: 00800000"
        )
        lifecycle.launcher._priority(policy)


def test_priority_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Distinguish a refused priority from a generic launch failure."""
    import resource

    monkeypatch.setattr(
        lifecycle.manager, "connect", mock.AsyncMock(return_value=mock.Mock())
    )
    monkeypatch.setattr(resource, "getrlimit", lambda _: (0, 0))
    monkeypatch.setattr(lifecycle.launcher.os, "getpriority", lambda *_: 0)
    monkeypatch.setattr(lifecycle.launcher, "_can_raise_priority", lambda: False)
    result = asyncio.run(run_scoped(attempt(tmp_path), dc.replace(POLICY, nice=-1)))
    assert not result.submitted, "priority failure scheduled a launch"
    assert "execution: PriorityDeniedError" in result.errors, (
        "missing priority diagnostic"
    )
