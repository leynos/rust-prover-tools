"""Check attribution and bounds using captured journal-shaped lines only."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import json
import time
import typing as typ
from unittest import mock

import cuprum
import pytest

from rust_prover_tools.commands import CommandResult, CommandSpec
from rust_prover_tools.scopes import Cause, Request, journal, lifecycle

from .test_decisions import RECORD

if typ.TYPE_CHECKING:
    from pathlib import Path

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
    with mock.patch.object(journal, "run_command") as runner:
        result = journal.filter_lines(earlier, lines)
        runner.assert_not_called()
    assert result.journal == (RUNTIME, KILL), "missing relevant records"
    assert result.stops == earlier.stops, "runtime replaced a prior stop"
    assert result.escalated, "missing explicit kill"
    runtime = journal.filter_lines(RECORD, lines[:1])
    assert runtime.stops.cause is Cause.RUNTIME, "runtime evidence ignored"
    assert not runtime.escalated, "deadline inferred a kill"


def _events(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    """Select structured event data without formatting raw log messages."""
    return [
        typ.cast("dict[str, object]", row.event_data)
        for row in caplog.records
        if hasattr(row, "event_data")
    ]


@pytest.mark.parametrize(
    "state", ["absent", "complete", "unreadable", "truncated", "failed"]
)
def test_probe(state: str, caplog: pytest.LogCaptureFixture) -> None:
    """Require a bounded command and preserve the original verdict.

    Parameters
    ----------
    state : str
        Expected evidence quality.
    caplog : pytest.LogCaptureFixture
        Observe the bounded journal state event.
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
        return CommandResult(stdout="", stderr="", exit_code=int(state == "failed"))

    with caplog.at_level("DEBUG"):
        result = asyncio.run(journal.collect(RECORD, _runner=fake))
    events = _events(caplog)
    assert any(
        e.get("event") == "scope.journal" and e.get("state") == result.journal_state
        for e in events
    )
    assert RECORD.unit not in repr(events), "unit leaked into journal events"
    if state == "failed":
        assert result.stops.cause is None, "failed query attributed a stop"
        state = "unreadable"
    assert result.journal_state == state, "incorrect journal quality"
    assert result.manager == RECORD.manager, "overwrote manager result"
    assert not result.errors, "optional journal vetoed mandatory evidence"


def test_truncated_message() -> None:
    """JSON null represents a field exceeding journalctl's display limit."""
    result = journal.filter_lines(RECORD, [_line(MESSAGE=None), _line()])
    assert result.journal_state == "truncated", "partial journal presented as complete"
    assert result.journal == (RUNTIME,), "valid runtime evidence was lost"


@pytest.mark.parametrize(
    ("rows", "size", "state"),
    [
        (32, 0, "complete"),
        (33, 0, "truncated"),
        (1, 16384, "complete"),
        (1, 16385, "truncated"),
    ],
)
def test_limits(rows: int, size: int, state: str) -> None:
    """Charge each row including its newline against both capture limits.

    Parameters
    ----------
    rows : int
        Number of rows emitted by the injected command runner.
    size : int
        Bytes including the newline. Zero selects the row-count cases.
    state : str
        Expected completeness of the retained evidence.
    """
    line = _line().ljust(size - 1)
    if size:
        assert len(line.encode()) + 1 == size, "incorrect fixture boundary"

    def fake(spec: CommandSpec) -> CommandResult:
        """Stream the requested number of rows through the command boundary."""
        assert spec.on_line, "probe has no bounded row collector"
        for _ in range(rows):
            spec.on_line(cuprum.LineEvent("stdout", 0.0, line))
        return CommandResult(stdout="", stderr="", exit_code=0)

    result = asyncio.run(journal.collect(RECORD, _runner=fake))
    assert result.journal_state == state, "journal limit classification"
    if not size:
        assert len(result.journal) == 32, "journal retained an overflow row"


@pytest.mark.parametrize("lookup", ["found", "single", "foreign", "failed", "timeout"])
def test_runtime_before_kill_burst(lookup: str) -> None:
    """A full tail of kills cannot displace the positive runtime observation."""
    rows = [_line()] + [_line(MESSAGE=KILL)] * 40
    if lookup == "single":
        rows = [_line(), *[_line(_COMM="other")] * 31, _line(MESSAGE=KILL)]
    found = lookup in {"found", "single"}

    def query(spec: CommandSpec) -> CommandResult:
        """Emulate journalctl filtering before it selects the newest rows."""
        count = next(arg for arg in spec.argv if arg.startswith("--lines="))
        matches = rows
        if f"MESSAGE={RUNTIME}" in spec.argv:
            if lookup == "timeout":
                time.sleep(2.1)  # Exceed the shared deadline in the worker thread.
            if lookup == "failed":
                return CommandResult(stdout="", stderr="", exit_code=1)
            matches = rows[:1] if found else [_line(USER_INVOCATION_ID="other")]
        assert spec.on_line, "missing bounded journal receiver"
        tail = matches[-int(count.split("=")[1]) :]
        for row in reversed(tail) if "--reverse" in spec.argv else tail:
            spec.on_line(cuprum.LineEvent("stdout", 0.0, row))
        return CommandResult(stdout="", stderr="", exit_code=0)

    result = asyncio.run(journal.collect(RECORD, _runner=query))
    expected = Cause.RUNTIME if found else None
    assert result.stops.cause is expected, "incorrect runtime attribution"
    assert result.escalated, "lost escalation"
    assert result.journal[-1] == KILL, "lost final kill evidence"
    assert (RUNTIME in result.journal) == (found), "runtime message"
    assert len(result.journal) <= 32, "unbounded extract"
    assert result.journal_state == "truncated", "overflow must stay visible"


def test_decision_queries(tmp_path: Path) -> None:
    """Budget and progress queries never publish or dispatch manager actions."""
    publish = mock.Mock()
    ports = lifecycle._Ports()
    ports.files.clock = lambda: 2_000_000_000
    ports.files.publish = publish
    held = mock.Mock()
    receipt = lifecycle._Receipt(tmp_path, RECORD, ports.files)
    run = lifecycle._Run(receipt, ports.runtime, held=held)
    assert ports.files.remaining(7) == 5, "deadline ignored the injected clock"
    assert receipt.progress().known == bool(RECORD.invocation), "wrong identity"
    assert run._runtime() > 0, "missing runtime allowance"
    assert run.receipt.record.outcome == RECORD.outcome, "query changed the outcome"
    assert not held.mock_calls, "unexpected manager dispatch"
    publish.assert_not_called()
