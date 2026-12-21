"""Reject ambiguous recovery flags before opening a bus."""

from __future__ import annotations

import dataclasses as dc
import json
import typing as typ
from unittest import mock

if typ.TYPE_CHECKING:
    from pathlib import Path

import pytest

from rust_prover_tools.scopes import storage

from .test_evidence import RECORD


class TestReceiptStorage:
    """Check receipt validation and atomic publication boundaries."""

    @pytest.mark.parametrize(
        "field",
        [key for key, value in dc.asdict(RECORD).items() if isinstance(value, bool)],
    )
    def test_invalid_flag(self, tmp_path: Path, field: str) -> None:
        """A nonempty string must never certify cleanup or permit a reset.

        Parameters
        ----------
        tmp_path : Path
            Private receipt directory.
        field : str
            Flag to corrupt.
        """
        path = tmp_path / "receipt"
        record = dc.replace(RECORD, token=tmp_path.name)
        storage.publish(path, record)
        raw = json.loads(path.read_bytes())
        raw[field] = "false"
        path.write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(ValueError, match=field):
            storage.load(path)

    @pytest.mark.parametrize(
        "stage", ["write", "file_sync", "replace", "directory_sync"]
    )
    def test_restart(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
    ) -> None:
        """A fresh reader sees a whole generation at every durability boundary.

        Parameters
        ----------
        tmp_path : Path
            Private receipt directory.
        monkeypatch : pytest.MonkeyPatch
            Inject a single publication failure.
        stage : str
            Durability boundary to interrupt.
        """
        path = tmp_path / "receipt"
        old = dc.replace(RECORD, token=tmp_path.name)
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
