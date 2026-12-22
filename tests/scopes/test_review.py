"""Verify review regressions through the production lifecycle and adapters."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ
from pathlib import Path
from unittest import mock

import pytest

from rust_prover_tools.scopes import (
    Cause,
    Primary,
    Request,
    lifecycle,
    manager,
    run_scoped,
    storage,
)
from rust_prover_tools.scopes.decisions import ManagerResult
from rust_prover_tools.scopes.models import ScopeAttempt, ScopeEvidence
from rust_prover_tools.supervision.launch_command import (
    LaunchCommand,
    LaunchEnvironment,
)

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


def test_manager_result_classification() -> None:
    """Map present and missing manager results at the adapter boundary."""
    expected = {
        "success": ManagerResult.SUCCESS,
        "oom-kill": ManagerResult.OOM,
        "timeout": ManagerResult.OTHER,
        "failed": ManagerResult.OTHER,
        None: ManagerResult.UNKNOWN,
        "new-systemd-value": ManagerResult.OTHER,
    }
    for raw, kind in expected.items():
        assert ManagerResult.from_raw(raw) is kind, f"misclassified {raw!r}"


def test_manager_phase() -> None:
    """Classify all known states and fail closed for an unfamiliar state."""
    states = {
        "active": manager.Phase.LIVE,
        "deactivating": manager.Phase.STOPPING,
        "inactive": manager.Phase.TERMINAL,
        "failed": manager.Phase.TERMINAL,
        "future-state": manager.Phase.UNKNOWN,
    }
    for state, phase in states.items():
        assert manager.phase(state) is phase, f"misclassified {state!r}"


def test_scope_attempt_rejects_invalid_values(tmp_path: Path) -> None:
    """Reject invalid identity and executable fields before submission."""
    invalid = (("", 0, ("true",)), ("run", -1, ("true",)), ("run", 0, ("",)))
    for run, ordinal, argv in invalid:
        with pytest.raises(ValueError, match="scope"):
            ScopeAttempt(run, ordinal, LaunchCommand(argv), tmp_path / "attempt")

    values = {"VERUS_Z3_PATH": "initial"}
    actual = ScopeAttempt(
        "run", 0, LaunchCommand(("true",), env=LaunchEnvironment(values)), tmp_path
    )
    values["VERUS_Z3_PATH"] = "later"
    assert actual.command.env is not None, "environment was dropped"
    assert actual.command.env.values["VERUS_Z3_PATH"] == "initial", (
        "environment changed"
    )
    values_view = typ.cast("dict[str, str | None]", actual.command.env.values)
    with pytest.raises(TypeError):
        values_view["VERUS_Z3_PATH"] = "forbidden"


def test_evidence_reason_roundtrip(tmp_path: Path) -> None:
    """Persist evidence intent independently of a prior manager runtime cause."""
    from rust_prover_tools.scopes import Stops, Verifier

    record = storage.prepare(attempt(tmp_path), POLICY)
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


@pytest.mark.parametrize("sample", ["123", None])
def test_controls_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sample: str | None
) -> None:
    """Read controller and optional memory evidence from disposable files only."""
    from rust_prover_tools.scopes import manager

    root = tmp_path / "cgroup"
    group = root / "user" / "unit.scope"
    group.mkdir(parents=True)
    (group.parent / "cgroup.subtree_control").write_text(
        "cpu memory pids", encoding="utf-8"
    )
    if sample is not None:
        (group / "memory.current").write_text(sample, encoding="utf-8")
    monkeypatch.setattr(manager, "_CGROUP_ROOT", root)
    facts = manager.Snapshot(
        "a", "active", "success", 1, 0, "/user/unit.scope", {}, "t"
    )
    assert manager.controls(facts) == (
        {"cpu", "memory", "pids"},
        123 if sample else None,
    ), "controller or memory evidence changed"


def test_coordinator_uses_private_prepare_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use deterministic identity and boot inputs through a real coordinator."""
    install(monkeypatch, "oom")
    ports = lifecycle._Ports()
    inputs = storage._Inputs(lambda: 987000, lambda n: "a" * n, lambda: "boot")
    ports.prepare = lambda item, policy: storage.prepare(item, policy, _inputs=inputs)
    record = asyncio.run(run_scoped(attempt(tmp_path), POLICY))
    assert (record.started_us, record.boot, record.unit, record.token) == (
        987,
        "boot",
        "proof-" + "a" * 16 + ".scope",
        "a" * 24,
    ), "coordinator ignored private preparation inputs"
    saved = storage.load(attempt(tmp_path).directory / "scope.json")
    assert saved == record, "published evidence differs from the returned record"


def test_priority_inputs() -> None:
    """Reject insufficient process authority through the private priority seam."""
    from rust_prover_tools.scopes import launcher

    inputs = launcher._PriorityInputs(
        current=lambda: 0, limit=lambda: 0, capable=lambda: False
    )
    with pytest.raises(launcher.PriorityDeniedError):
        launcher._priority(dc.replace(POLICY, nice=-1), _inputs=inputs)
    inputs.capable = lambda: True
    launcher._priority(dc.replace(POLICY, nice=-1), _inputs=inputs)


def test_coordinator_oom_attribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preserve manager OOM through lifecycle settlement and public evidence."""
    script = install(monkeypatch, "oom")
    script.result = "oom-kill"
    record = asyncio.run(run_scoped(attempt(tmp_path), POLICY))
    assert record.manager == "oom-kill", "raw result was lost"
    assert record.stops.cause is Cause.OOM, "missing OOM stop cause"
    assert record.outcome.primary is Primary.OOM, "wrong primary outcome"


def test_journal_collect_preserves_concurrent_output_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep an observer error recorded when journal collection returns stale data."""
    script = install(monkeypatch, "oom")
    observer = mock.Mock()
    observer.line.side_effect = ValueError("private observer text")
    ports = lifecycle._Ports()

    async def collect(record: ScopeEvidence) -> ScopeEvidence:
        """Return a pre-error snapshot after invoking the live callback."""
        await asyncio.sleep(0)
        assert script.callback is not None, "missing output callback"
        script.callback(mock.Mock(stream="stdout", text="late line"))
        return record

    ports.collect = collect
    result = asyncio.run(run_scoped(attempt(tmp_path), POLICY, observer=observer))
    assert "observer: ValueError" in result.errors, "concurrent output error was lost"
