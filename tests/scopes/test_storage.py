"""Reject ambiguous recovery flags before opening a bus."""

from __future__ import annotations

import dataclasses as dc
import json
import typing as typ
from unittest import mock

if typ.TYPE_CHECKING:
    from pathlib import Path

import pytest

from rust_prover_tools.scopes import ScopeEvidence, ScopePolicy, storage


@pytest.mark.parametrize(
    "field",
    ["cleaned", "submitted", "diagnostic", "interrupted", "setup_failed", "escalated"],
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


@pytest.mark.parametrize("stage", ["write", "file_sync", "replace", "directory_sync"])
def test_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str) -> None:
    """A fresh reader sees a whole generation at every durability boundary."""
    path = tmp_path / "receipt"
    old = ScopeEvidence(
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
    storage.publish(path, old)
    new = dc.replace(old, submitted=True)
    target, name = {
        "write": (storage.json, "dumps"),
        "file_sync": (storage.os, "fsync"),
        "replace": (type(path), "replace"),
        "directory_sync": (storage, "sync_directory"),
    }[stage]
    with monkeypatch.context() as patch:
        patch.setattr(target, name, mock.Mock(side_effect=OSError(stage)))
        with pytest.raises(OSError, match=stage):
            storage.publish(path, new)
    expected = new if stage == "directory_sync" else old
    assert storage.load(path) == expected, "reader observed a torn generation"
    assert list(tmp_path.iterdir()) == [path], "temporary record leaked"
    assert path.stat().st_mode & 0o077 == 0, "receipt is not private"
