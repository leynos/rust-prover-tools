"""Collect bounded optional manager evidence for lifecycle attribution.

Filter each row by boot, invocation, unit and the attempt time window.
"""

from __future__ import annotations

import asyncio
import dataclasses as dc
import json
import logging
import re
import typing as typ

from rust_prover_tools.commands import CommandSpec, run_command
from rust_prover_tools.observability import log_event

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from cuprum import LineEvent

    from rust_prover_tools.commands import CommandResult

    from .models import ScopeEvidence

    _Runner = cabc.Callable[[CommandSpec], CommandResult]

_INVALID_ROW = (ValueError, KeyError, TypeError)
_LIMIT = 16384
_COUNT = 32
_RUNTIME = "Scope reached runtime time limit. Stopping."
_FIELDS = "_BOOT_ID,USER_UNIT,USER_INVOCATION_ID,INVOCATION_ID,_COMM,MESSAGE"
_KILL = re.compile(r"Killing process [0-9]+ \(.*\) with signal SIGKILL\.")


def _message(record: ScopeEvidence, line: str) -> str | None:
    """Match the target's invocation, never the logging manager's own ID."""
    try:
        row = json.loads(line)
        timestamp = int(row["__MONOTONIC_TIMESTAMP"])
    except _INVALID_ROW:
        return None
    if not all((
        record.started_us <= timestamp <= (record.inactive_us or 0),
        row.get("_BOOT_ID") == record.boot.replace("-", ""),
        row.get("USER_UNIT") == record.unit,
        row.get("_COMM") == "systemd",
        _matches_invocation(record, row),
    )):
        return None
    message = row.get("MESSAGE")
    return message if isinstance(message, str) else ""


def _matches_invocation(record: ScopeEvidence, row: dict[str, object]) -> bool:
    """Reject contradictory invocation labels while tolerating absent fields."""
    return all(
        row.get(key, record.invocation) == record.invocation
        for key in ("USER_INVOCATION_ID", "INVOCATION_ID")
    )


def filter_lines(record: ScopeEvidence, lines: cabc.Iterable[str]) -> ScopeEvidence:
    """Retain a bounded extract and require positive manager stop evidence.

    Parameters
    ----------
    record : ScopeEvidence
        Attempt identity and monotonic observation window.
    lines : Iterable[str]
        JSON rows in journal order, capped at 32 rows and 16,384 UTF-8 bytes
        including newlines. Invalid or unrelated rows still consume the budget.

    Returns
    -------
    ScopeEvidence
        Matched messages, stop evidence and completeness classification.

    Raises
    ------
    UnicodeEncodeError
        A supplied row cannot be encoded as UTF-8.
    """
    messages = []
    remaining = _LIMIT
    truncated = False
    for index, line in enumerate(lines):
        remaining -= len(line.encode()) + 1
        if remaining < 0 or index >= _COUNT:
            truncated = True
            break
        message = _message(record, line)
        if message is None:
            continue
        if not message:
            truncated = True
        else:
            messages.append(message)
    return _attribute(record, messages, truncated=truncated)


def _attribute(
    record: ScopeEvidence, messages: list[str], *, truncated: bool
) -> ScopeEvidence:
    """Distinguish a manager kill from an expired timer."""
    state = "complete" if messages else "absent"
    if truncated:
        state = "truncated"
    prefix = record.unit + ": "
    runtime = prefix + _RUNTIME in messages
    killed = any(_is_kill(prefix, m) for m in messages)
    return dc.replace(
        record._observe(runtime=runtime, killed=killed),
        journal=tuple(messages),
        journal_state=state,
    )


def _query(
    runner: _Runner, record: ScopeEvidence, *selectors: str
) -> tuple[list[str], bool]:
    """Bound each read and report byte overflow without retaining the excess."""
    lines: list[str] = []
    remaining = _LIMIT

    def append(event: LineEvent) -> None:
        """Never retain stderr, unbounded fields or more than one overflow marker."""
        nonlocal remaining
        if event.stream == "stdout" and remaining >= 0:
            remaining -= len(event.text.encode()) + 1
            if remaining >= 0:
                lines.append(event.text)

    spec = _command(record, selectors, append)
    result = runner(spec)
    if result.exit_code:
        raise OSError(result.exit_code)
    return lines, remaining < 0


def _probe(record: ScopeEvidence, runner: _Runner) -> tuple[ScopeEvidence, list[str]]:
    """Preserve the bounded tail before a second read can time out."""
    lines, overflow = _query(
        runner,
        record,
        "--user-unit=" + record.unit,
        f"--lines={_COUNT + 1}",
        "--reverse",
    )
    # Charge the newest rows first, then present matches chronologically.
    extract = filter_lines(record, lines)
    if overflow:
        extract = dc.replace(extract, journal_state="truncated")
    return dc.replace(extract, journal=extract.journal[::-1]), lines


async def collect(
    record: ScopeEvidence, *, _runner: _Runner = run_command
) -> ScopeEvidence:
    """Limit journal latency independently of the caller's settlement budget.

    Parameters
    ----------
    record : ScopeEvidence
        Attempt with a boot identifier and an upper time bound.
    _runner : Callable
        Private command runner for both reads.

    Returns
    -------
    ScopeEvidence
        Unchanged when boot or inactive_us is falsy. A failed initial read
        yields an unreadable journal. A failed supplement preserves the tail.
        Both failures log the exception category without the message.

    Raises
    ------
    asyncio.CancelledError
        Cancellation propagates to the coordinator.
    """
    if not record.inactive_us or not record.boot:
        return record
    record = dc.replace(record, escalated=False, journal=())
    result = dc.replace(record, journal_state="unreadable")
    # Keep the last successful read. Caller cancellation still propagates.
    logger = logging.getLogger(__name__)
    try:
        async with asyncio.timeout(2):
            result, lines = await asyncio.to_thread(_probe, record, _runner)
            if result.journal_state == "truncated":
                result = await asyncio.to_thread(_supplement, result, lines, _runner)
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - optional evidence
        log_event(logger, "scope.error", stage="journal", category=type(exc).__name__)
    log_event(logger, "scope.journal", state=result.journal_state)
    return result


def _supplement(
    record: ScopeEvidence, lines: list[str], runner: _Runner
) -> ScopeEvidence:
    """Recover a displaced runtime row within the original capture limits."""
    message = f"{record.unit}: {_RUNTIME}"
    if message in record.journal:
        return record
    rows, _ = _query(
        runner,
        record,
        "USER_UNIT=" + record.unit,
        "_COMM=systemd",
        "MESSAGE=" + message,
        "--lines=1",
    )
    if not rows or _message(record, rows[0]) != message:
        return record
    extract = filter_lines(record, [rows[0], *lines])
    return dc.replace(
        extract, journal=(message, *extract.journal[:0:-1]), journal_state="truncated"
    )


def _command(
    record: ScopeEvidence,
    selectors: tuple[str, ...],
    append: cabc.Callable[[LineEvent], None],
) -> CommandSpec:
    """Use one boot, timeout and output format for both selectors."""
    return CommandSpec(
        argv=(
            "journalctl",
            "--user",
            "--no-pager",
            "--output=json",
            "--output-fields=" + _FIELDS,
            "--boot=" + record.boot.replace("-", ""),
            *selectors,
        ),
        timeout_seconds=1,
        on_line=append,
        capture=False,
    )


def _is_kill(prefix: str, message: str) -> bool:
    """Only explicit kill notices for this scope establish escalation."""
    return (
        message.startswith(prefix)
        and _KILL.fullmatch(message[len(prefix) :]) is not None
    )
