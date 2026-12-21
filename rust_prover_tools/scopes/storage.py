"""Commit a private scope receipt without truncating the previous generation."""

from __future__ import annotations

import dataclasses as dc
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

from .decisions import Cause, Request, Stops, Verifier
from .models import ScopeAttempt, ScopeEvidence
from .policy import ScopePolicy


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


def prepare(item: ScopeAttempt, policy: ScopePolicy) -> ScopeEvidence:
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
    item.directory.mkdir(mode=0o700)
    sync_directory(item.directory.parent)
    capture = item.directory.absolute() / "output.log"
    capture.touch(mode=0o600, exist_ok=False)
    record = ScopeEvidence(
        run=item.run,
        ordinal=item.ordinal,
        unit=f"proof-{secrets.token_hex(16)}.scope",
        token=secrets.token_hex(24),
        policy=policy,
        diagnostic=item.diagnostic,
        capture=str(capture),
        started_us=time.monotonic_ns() // 1000,
        boot=_boot(),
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
