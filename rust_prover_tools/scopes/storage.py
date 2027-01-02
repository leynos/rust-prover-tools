"""Publish private receipts atomically and retain capture failures as evidence.

The lifecycle uses exclusive dispatch markers to avoid destructive replay.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses as dc
import json
import logging
import os
import secrets
import tempfile
import time
import typing as typ
from pathlib import Path

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from rust_prover_tools.supervision.models import OutputLine

    from .ports import _Ports

from rust_prover_tools.observability import log_event

from .decisions import Cause, Progress, Request, Stops, Verifier
from .models import ScopeAttempt, ScopeEvidence
from .policy import ScopePolicy

_LOG = logging.getLogger(__name__)


def sync_directory(path: Path) -> None:
    """Ensure the directory entry survives a crash.

    Parameters
    ----------
    path : Path
        Directory containing the changed entry.

    Raises
    ------
    OSError
        If opening, syncing or closing the directory fails.
    """
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(path: Path, evidence: ScopeEvidence) -> None:
    """Sync data before making the new generation visible.

    Parameters
    ----------
    path : Path
        Receipt inside the private attempt directory.
    evidence : ScopeEvidence
        Complete generation to publish.

    Raises
    ------
    OSError
        A directory sync can fail after replacement. Durability is then
        unconfirmed even though readers may already see the new version.
    """
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staging = Path(temp.name)
        try:
            temp.write(json.dumps(dc.asdict(evidence)).encode())
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            staging.replace(path)
            sync_directory(path.parent)
        finally:
            staging.unlink(missing_ok=True)


def load(path: Path) -> ScopeEvidence:
    """Decode only this version and restore typed values before recovery.

    Parameters
    ----------
    path : Path
        Receipt produced by this library.

    Returns
    -------
    ScopeEvidence
        Reconstructed observations and identity.

    Raises
    ------
    OSError
        If the receipt cannot be read.
    ValueError
        If the version, flag types or encoded values are invalid.
    KeyError, TypeError
        If the record shape is incomplete or incompatible.
    """
    data = json.loads(path.read_bytes())
    for field in (
        "cleaned",
        "submitted",
        "diagnostic",
        "interrupted",
        "setup_failed",
        "escalated",
    ):
        if type(data[field]) is not bool:
            message = f"invalid scope receipt flag: {field}"
            raise ValueError(message)
    if type(data["version"]) is not int or data["version"] != 1:
        message = "unknown scope receipt version"
        raise ValueError(message)
    data["policy"] = ScopePolicy(**data["policy"])
    stops = data["stops"]
    data["stops"] = Stops(
        Request(stops["request"]) if stops["request"] else None,
        Cause(stops["cause"]) if stops["cause"] else None,
    )
    if data["verifier"] is not None:
        data["verifier"] = Verifier(data["verifier"])
    return ScopeEvidence(
        **(data | {"errors": tuple(data["errors"]), "journal": tuple(data["journal"])})
    )


def _boot() -> str:
    """Bind the time window to the local boot."""
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()


@dc.dataclass
class _Inputs:
    """Supply identity and local boot observations for isolated preparation."""

    clock: cabc.Callable[[], int] = dc.field(default_factory=lambda: time.monotonic_ns)
    identity: cabc.Callable[[int], str] = secrets.token_hex
    boot: cabc.Callable[[], str] = _boot


def prepare(
    item: ScopeAttempt, policy: ScopePolicy, *, _inputs: _Inputs | None = None
) -> ScopeEvidence:
    """Reserve a private destination and durable identity before any submission.

    Parameters
    ----------
    item : ScopeAttempt
        Invocation with a fresh directory.
    policy : ScopePolicy
        Limits to persist alongside the identity.

    Returns
    -------
    ScopeEvidence
        Initial generation with no submission recorded.

    Raises
    ------
    OSError
        Creation, boot identification or durable publication failed.
    """
    inputs = _inputs or _Inputs()
    item.directory.mkdir(mode=0o700)
    sync_directory(item.directory.parent)
    capture = item.directory.absolute() / "output.log"
    capture.touch(mode=0o600, exist_ok=False)
    record = ScopeEvidence(
        run=item.run,
        ordinal=item.ordinal,
        unit=f"proof-{inputs.identity(16)}.scope",
        token=inputs.identity(24),
        policy=policy,
        diagnostic=item.diagnostic,
        capture=str(capture),
        started_us=inputs.clock() // 1000,
        boot=inputs.boot(),
    )
    publish(item.directory / "scope.json", record)
    return record


def reserve(path: Path, operation: str) -> bool:
    """Claim a dispatch durably even across simultaneous recovery attempts.

    Parameters
    ----------
    path : Path
        Original receipt in the private attempt directory.
    operation : str
        Marker filename for the stop or reset.

    Returns
    -------
    bool
        True only for the first caller after a successful directory sync.

    Raises
    ------
    OSError
        Creation or sync failed. Withhold dispatch even if the marker remains.
    """
    marker = path.with_name(operation)
    try:
        marker.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        return False
    sync_directory(marker.parent)
    return True


@contextlib.asynccontextmanager
async def _recovery_lock(path: Path) -> cabc.AsyncGenerator[None]:
    """Serialize readers on the stable attempt directory across atomic renames."""
    import fcntl

    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        async with asyncio.timeout(30):
            while True:
                try:
                    fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    await asyncio.sleep(0.05)
                else:
                    break
        yield
    finally:
        os.close(directory)


@dc.dataclass
class _Receipt:
    """Bind the receipt path, live record and optional capture stream."""

    path: Path
    record: ScopeEvidence
    ports: _Ports
    capture: typ.TextIO | None = dc.field(default=None, init=False)

    def merge_journal(self, result: ScopeEvidence) -> None:
        """Keep a bounded positive kill sample across later incomplete reads."""
        current = self.record
        # Retain one complete extract rather than concatenating overlapping reads.
        keep = current.escalated and not result.escalated
        state = result.journal_state
        if keep and state in {"complete", "absent"}:
            state = "truncated"
        self.record = dc.replace(
            current,
            stops=result.stops,
            escalated=current.escalated or result.escalated,
            journal=current.journal if keep else result.journal,
            journal_state=state,
        )

    def progress(self) -> Progress:
        """Project the latest durable identity and submission knowledge."""
        r = self.record
        return Progress(
            submitted=r.submitted, known=bool(r.invocation), diagnostic=r.diagnostic
        )

    def remaining(self, deadline: float) -> float:
        """Convert an injected monotonic deadline to an event-loop duration."""
        return deadline - self.ports.clock() / 1e9

    def event(self, state: str) -> None:
        """Publish a bounded category without unit identifiers or payloads."""
        log_event(_LOG, "scope.state", state=state, ordinal=self.record.ordinal)

    def error(self, stage: str, exc: BaseException) -> None:
        """Log only the stage and exception class to protect payloads."""
        category = type(exc).__name__
        log_event(_LOG, "scope.error", stage=stage, category=category)
        issue = f"{stage}: {category}"
        if issue not in self.record.errors:
            self.record = dc.replace(self.record, errors=(*self.record.errors, issue))

    def save(self) -> bool:
        """Record OSError and return False to veto consent if publication fails."""
        try:
            self.ports.publish(self.path, self.record)
        except OSError as exc:
            self.error("receipt", exc)
            return False
        return True

    def close_capture(self, stack: contextlib.ExitStack) -> None:
        """Close the capture stack without masking pending cancellation."""
        try:
            stack.close()
        except OSError as exc:
            self.error("capture close", exc)
            self.save()  # Report closure errors without masking cancellation.

    def write_capture(self, line: OutputLine) -> None:
        """Write and flush one tagged output line independently of observers."""
        if self.capture:
            try:
                self.capture.write(f"{line.stream} {line.text}\n")
                self.capture.flush()
            except OSError as exc:
                self.error("capture", exc)
