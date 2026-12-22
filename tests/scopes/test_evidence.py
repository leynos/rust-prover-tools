"""Check attribution and bounds using captured journal-shaped lines only."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import json
import time
import typing as typ

import cuprum
import pytest

from rust_prover_tools.commands import CommandResult, CommandSpec
from rust_prover_tools.scopes import Cause, Request, ScopeEvidence, ScopePolicy, journal

if typ.TYPE_CHECKING:
    from pathlib import Path

RECORD = ScopeEvidence(
    run="proof",
    ordinal=1,
    unit="a.scope",
    token=__name__,
    policy=ScopePolicy(100, 10),
    diagnostic=False,
    capture="output.log",
    started_us=5,
    boot="aa-bb",
    inactive_us=110,
    invocation="123",
    manager="timeout",
)
RUNTIME = "a.scope: Scope reached runtime time limit. Stopping."
KILL = "a.scope: Killing process 321 (solver) with signal SIGKILL."


def _line(**changes: object) -> str:
    """Emulate manager metadata distinct from the referenced scope."""
    return json.dumps(
        {
            "_BOOT_ID": "aabb",
            "__MONOTONIC_TIMESTAMP": "105",
            "USER_UNIT": "a.scope",
            "_SYSTEMD_INVOCATION_ID": "manager",
            "USER_INVOCATION_ID": "123",
            "_COMM": "systemd",
            "MESSAGE": RUNTIME,
        }
        | changes
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"_BOOT_ID": "old"},
        {"USER_UNIT": "other.scope"},
        {"USER_INVOCATION_ID": "stale"},
        {"__MONOTONIC_TIMESTAMP": "4"},
        {"__MONOTONIC_TIMESTAMP": "111"},
        {"__MONOTONIC_TIMESTAMP": "bad"},
        {"_COMM": "solver"},
    ],
)
def test_unrelated(changes: dict[str, str]) -> None:
    """Never infer a runtime stop from a different unit or attempt.

    Parameters
    ----------
    changes : dict[str, str]
        Metadata fields that put the event outside the window or identity.
    """
    result = journal.filter_lines(RECORD, [_line(**changes)])
    assert not result.journal, "unrelated manager message was retained"
    assert result.stops.cause is None, "foreign runtime stop attributed"


def test_attribution() -> None:
    """Keep a prior watchdog primary even with a later runtime and kill."""
    earlier = dc.replace(RECORD, stops=RECORD.stops.observe(Request.WATCHDOG))
    lines = [_line(), _line(MESSAGE=KILL)]
    result = journal.filter_lines(earlier, lines)
    assert result.journal == (RUNTIME, KILL), "missing relevant records"
    assert result.stops == earlier.stops, "runtime replaced a prior stop"
    assert result.escalated, "missing explicit kill"
    runtime = journal.filter_lines(RECORD, lines[:1])
    assert runtime.stops.cause is Cause.RUNTIME, "runtime evidence ignored"
    assert not runtime.escalated, "deadline inferred a kill"


@pytest.mark.parametrize("state", ["absent", "complete", "unreadable", "truncated"])
def test_probe(monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """Require a bounded command and preserve the original verdict.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Substitute a bounded journal stream.
    state : str
        Expected evidence quality.
    """

    def fake(spec: CommandSpec) -> CommandResult:
        """Supply bounded and oversized streams without opening the real journal."""
        assert "--boot=aabb" in spec.argv, "missing boot"
        assert "--user-unit=a.scope" in spec.argv, "missing unit"
        assert spec.timeout_seconds, "unbounded probe"
        assert not spec.capture, "unbounded output"
        assert spec.on_line, "missing collector"
        if state == "unreadable":
            raise OSError
        if state != "absent":
            spec.on_line(cuprum.LineEvent("stdout", 0.0, _line()))
        if state == "truncated":
            spec.on_line(cuprum.LineEvent("stdout", 0.1, "x" * 100_000))
        return CommandResult(stdout="", stderr="", exit_code=0)

    monkeypatch.setattr(journal, "run_command", fake)
    result = asyncio.run(journal.collect(RECORD))
    assert result.journal_state == state, "incorrect journal quality"
    assert result.manager == RECORD.manager, "overwrote manager result"
    assert not result.errors, "optional journal vetoed mandatory evidence"


def test_truncated_message() -> None:
    """JSON null represents a field exceeding journalctl's display limit."""
    result = journal.filter_lines(RECORD, [_line(MESSAGE=None), _line()])
    assert result.journal_state == "truncated", "partial journal presented as complete"
    assert result.journal == (RUNTIME,), "valid runtime evidence was lost"


def test_failed_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    """An incomplete query must not certify a runtime stop.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Return a failed query after delivering a matching line.
    """

    def fail(spec: CommandSpec) -> CommandResult:
        """Stream a single matching entry before a non-zero exit."""
        assert spec.on_line, "missing collector"
        spec.on_line(cuprum.LineEvent("stdout", 0.0, _line()))
        return CommandResult(stdout="", stderr="", exit_code=1)

    monkeypatch.setattr(journal, "run_command", fail)
    result = asyncio.run(journal.collect(RECORD))
    assert result.journal_state == "unreadable", "nonzero exit ignored"
    assert result.stops.cause is None, "failed query attributed a stop"


@pytest.mark.parametrize(("rows", "state"), [(32, "complete"), (33, "truncated")])
def test_row_limit(rows: int, state: str) -> None:
    """Keep the count boundary and discard the overflow witness row.

    Parameters
    ----------
    rows : int
        Number of matching rows supplied to the bounded filter.
    state : str
        Expected completeness classification.
    """
    result = journal.filter_lines(RECORD, [_line()] * rows)
    assert result.journal_state == state, "journal row limit classification"
    assert len(result.journal) == 32, "journal retained an overflow row"


@pytest.mark.parametrize(("size", "state"), [(16384, "complete"), (16385, "truncated")])
def test_byte_limit(monkeypatch: pytest.MonkeyPatch, size: int, state: str) -> None:
    """Mark overflow only when the encoded row crosses the journal byte cap.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Replace the bounded command runner with a controlled one-row stream.
    size : int
        Encoded bytes plus the newline charged by the collector.
    state : str
        Expected completeness classification.
    """
    base = _line()
    line = base[:-1] + ',"padding":"' + ("x" * (size - len(base.encode()) - 14)) + '"}'
    assert len(line.encode()) + 1 == size, (
        "fixture did not reach requested byte boundary"
    )

    def fake(spec: CommandSpec) -> CommandResult:
        """Stream one row and complete the bounded command normally."""
        assert spec.on_line, "probe has no bounded row collector"
        spec.on_line(cuprum.LineEvent("stdout", 0.0, line))
        return CommandResult(stdout="", stderr="", exit_code=0)

    monkeypatch.setattr(journal, "run_command", fake)
    result = asyncio.run(journal.collect(RECORD))
    assert result.journal_state == state, "journal byte limit classification"


@pytest.mark.parametrize("lookup", ["found", "foreign", "failed", "timeout"])
def test_runtime_before_kill_burst(
    monkeypatch: pytest.MonkeyPatch, lookup: str
) -> None:
    """A full tail of kills cannot displace the positive runtime observation."""
    rows = [_line()] + [_line(MESSAGE=KILL)] * 40

    def query(spec: CommandSpec) -> CommandResult:
        """Emulate journalctl filtering before it selects the newest rows."""
        count = next(arg for arg in spec.argv if arg.startswith("--lines="))
        matches = rows
        if f"MESSAGE={RUNTIME}" in spec.argv:
            if lookup == "timeout":
                time.sleep(2.1)  # Exceed the shared deadline in the worker thread.
            if lookup == "failed":
                return CommandResult(stdout="", stderr="", exit_code=1)
            matches = (
                rows[:1] if lookup == "found" else [_line(USER_INVOCATION_ID="other")]
            )
        assert spec.on_line, "missing bounded journal receiver"
        for row in matches[-int(count.split("=")[1]) :]:
            spec.on_line(cuprum.LineEvent("stdout", 0.0, row))
        return CommandResult(stdout="", stderr="", exit_code=0)

    monkeypatch.setattr(journal, "run_command", query)
    result = asyncio.run(journal.collect(RECORD))
    expected = Cause.RUNTIME if lookup == "found" else None
    assert result.stops.cause is expected, "incorrect runtime attribution"
    assert result.escalated, "lost escalation"
    assert KILL in result.journal, "lost kill evidence"
    assert (RUNTIME in result.journal) == (lookup == "found"), "runtime message"
    assert len(result.journal) <= 32, "unbounded extract"
    assert result.journal_state == "truncated", "overflow must stay visible"


def test_decision_queries(tmp_path: Path) -> None:
    """Budget and progress queries never publish or dispatch manager actions."""
    from unittest import mock

    from rust_prover_tools.scopes import lifecycle

    publish = mock.Mock()
    ports = lifecycle._Ports(clock=lambda: 2_000_000_000, publish=publish)
    held = mock.Mock()
    run = lifecycle._Run(tmp_path, RECORD, ports=ports, held=held)
    assert run.remaining(7) == 5, "deadline ignored the injected clock"
    assert run.progress().known == bool(RECORD.invocation), "wrong identity"
    assert run._runtime() > 0, "missing runtime allowance"
    assert not held.mock_calls, "unexpected manager dispatch"
    publish.assert_not_called()
