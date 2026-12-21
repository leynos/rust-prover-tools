"""Reject ambiguous recovery flags before opening a bus."""

from __future__ import annotations

import json
import typing as typ

if typ.TYPE_CHECKING:
    from pathlib import Path

import pytest

from rust_prover_tools.scopes import ScopeEvidence, ScopePolicy, storage


@pytest.mark.parametrize(
    "field", ["cleaned", "submitted", "diagnostic", "interrupted", "setup_failed"]
)
def test_invalid_flag(tmp_path: Path, field: str) -> None:
    """A nonempty string must never certify cleanup or permit a reset."""
    path = tmp_path / "receipt"
    record = ScopeEvidence(
        run="r",
        ordinal=1,
        unit="unit.scope",
        token=tmp_path.name,
        policy=ScopePolicy(1, 1),
        diagnostic=False,
        capture="log",
        started_us=1,
        boot="boot",
    )
    storage.publish(path, record)
    raw = json.loads(path.read_bytes())
    raw[field] = "false"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match=field):
        storage.load(path)
