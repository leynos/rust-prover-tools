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

    from .models import ScopeEvidence

_INVALID_ROW = (ValueError, KeyError, TypeError)
_LIMIT = 16384
_COUNT = 32
_FIELDS = "_BOOT_ID,USER_UNIT,USER_INVOCATION_ID,INVOCATION_ID,_COMM,MESSAGE"
_KILL = re.compile(r"Killing process [0-9]+ \(.*\) with signal SIGKILL\.")


def _message(record: ScopeEvidence, line: str) -> str | None:
    """Match the target's invocation, never the logging manager's own ID."""
    try:
        row = json.loads(line)
        timestamp = int(row["__MONOTONIC_TIMESTAMP"])
    except _INVALID_ROW:
        return None
    if not record.started_us <= timestamp <= (record.inactive_us or 0):
        return None
    if row.get("_BOOT_ID") != record.boot.replace("-", ""):
        return None
    if row.get("USER_UNIT") != record.unit or row.get("_COMM") != "systemd":
        return None
    if not _matches_invocation(record, row):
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
    """Retain a bounded extract and require positive manager stop evidence."""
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
    runtime = prefix + "Scope reached runtime time limit. Stopping." in messages
    killed = any(
        m.startswith(prefix) and _KILL.fullmatch(m[len(prefix) :]) for m in messages
    )
    return dc.replace(
        record,
        journal=tuple(messages),
        journal_state=state,
        stops=record.stops.observe(runtime=runtime),
        escalated=record.escalated or killed,
    )


def _probe(record: ScopeEvidence) -> ScopeEvidence:
    """Ask for one extra row to distinguish truncation from an exact fit."""
    lines: list[str] = []
    remaining = _LIMIT

    def append(event: LineEvent) -> None:
        """Never retain stderr, unbounded fields or more than one overflow marker."""
        nonlocal remaining
        if event.stream == "stdout" and remaining >= 0:
            remaining -= len(event.text.encode()) + 1
            if remaining >= 0:
                lines.append(event.text)

    spec = CommandSpec(
        argv=(
            "journalctl",
            "--user",
            "--no-pager",
            "--output=json",
            "--output-fields=" + _FIELDS,
            "--boot=" + record.boot.replace("-", ""),
            "--user-unit=" + record.unit,
            f"--lines={_COUNT + 1}",
        ),
        timeout_seconds=1,
        on_line=append,
        capture=False,
    )
    result = run_command(spec)
    if result.exit_code:
        return dc.replace(record, journal_state="unreadable")
    extract = filter_lines(record, lines)
    return dc.replace(extract, journal_state="truncated") if remaining < 0 else extract


async def collect(record: ScopeEvidence) -> ScopeEvidence:
    """Limit journal latency independently of the caller's settlement budget."""
    if not record.inactive_us or not record.boot:
        return record
    try:
        async with asyncio.timeout(2):
            result = await asyncio.to_thread(_probe, record)
    except Exception:  # ruff: ignore[blind-except] - optional adapter; must preserve mandatory evidence
        result = dc.replace(record, journal_state="unreadable")
    log_event(logging.getLogger(__name__), "scope.journal", state=result.journal_state)
    return result
