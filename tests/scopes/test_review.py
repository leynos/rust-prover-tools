"""Verify review regressions through the production lifecycle and adapters."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ
from pathlib import Path
from unittest import mock

import pytest

from rust_prover_tools.scopes import Request, lifecycle, run_scoped, storage

from .test_library import install_wire, invocation
from .test_lifecycle import POLICY, attempt, install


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


@pytest.mark.parametrize("event", ["denied", "lost", "retained", "limit", "unlimited"])
def test_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str) -> None:
    """Only a successful helper priority check may release the payload."""
    import resource

    item = invocation(tmp_path, monkeypatch, "kani", event)
    install_wire(item, monkeypatch)
    limit = {"limit": 40, "unlimited": -1}.get(event, 0)
    monkeypatch.setattr(resource, "getrlimit", lambda _: (limit, limit))
    monkeypatch.setattr(lifecycle.launcher.os, "getpriority", lambda *_: 0)
    read = Path.read_text

    def status(path: Path, **options: str) -> str:
        """Model effective-only and ambient capability sets without privileges."""
        if path == Path("/proc/thread-self/status"):
            return {"lost": "CapEff: 800000", "retained": "CapAmb: 800000"}.get(
                event, "CapEff: 0"
            )
        return read(path, **options)

    monkeypatch.setattr(Path, "read_text", status)
    helper = tmp_path / "helper.py"
    source = Path(lifecycle.launcher.__file__).with_name("helper.py")
    effect = "raise PermissionError" if event == "lost" else "pass"
    helper.write_text(
        f"import os,runpy\ndef apply(*args): {effect}\n"
        f"os.setpriority=apply\nrunpy.run_path({str(source)!r}, run_name='__main__')",
        encoding="utf-8",
    )
    monkeypatch.setattr(lifecycle.launcher, "__file__", str(helper))
    result = asyncio.run(run_scoped(item, dc.replace(POLICY, nice=-1)))
    refused = event in {"denied", "lost"}
    assert result.submitted == (event != "denied"), "wrong launch boundary"
    assert (tmp_path / "done").exists() != refused, "incorrect payload release"
    assert ("execution: PriorityDeniedError" in result.errors) == refused, (
        "priority diagnostic"
    )
