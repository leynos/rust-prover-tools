"""Commit a private scope receipt without truncating the previous generation."""

from __future__ import annotations

import dataclasses as dc
import json
import os
import tempfile
from pathlib import Path

from .decisions import Cause, Request, Stops, Verifier
from .models import ScopeEvidence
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
