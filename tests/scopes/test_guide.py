"""Run the published library calls with cancellation before submission."""

from __future__ import annotations

import functools
import runpy
import typing as typ
from pathlib import Path
from unittest import mock

from rust_prover_tools import scopes
from rust_prover_tools.scopes import manager
from tests.documentation_examples import load_examples

if typ.TYPE_CHECKING:
    import pytest


def test_scope_examples(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Connect both published calls through the same receipt without a manager.

    Parameters
    ----------
    tmp_path : Path
        Working directory for the two independent scripts.
    monkeypatch : pytest.MonkeyPatch
        Prevent submission and pass the saved path to recovery.
    """
    guide = Path("docs/users-guide.md").read_text(encoding="utf-8")
    examples = load_examples(guide)
    script = tmp_path / "guide.py"
    script.write_text(examples["scope-run"].body, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    connect = mock.AsyncMock(side_effect=AssertionError)
    monkeypatch.setattr(manager, "connect", connect)
    monkeypatch.setattr(
        scopes,
        "run_scoped",
        functools.partial(scopes.run_scoped, cancellation=lambda: True),
    )
    first = runpy.run_path(str(script))
    second = runpy.run_path(str(script))
    assert first["attempt"] != second["attempt"], "do not reuse an attempt"
    monkeypatch.setenv("SCOPE_RECEIPT", str(first["attempt"].directory / "scope.json"))
    script.write_text(examples["scope-recover"].body, encoding="utf-8")
    result = runpy.run_path(str(script))
    connect.assert_not_called()
    assert first["evidence"].interrupted, "the example must handle cancellation"
    assert result["recovered"] == first["evidence"], "wrong receipt path"
