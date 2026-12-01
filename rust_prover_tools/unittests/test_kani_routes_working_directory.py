"""Hold route directory resolution to the injected process directory."""

from __future__ import annotations

import typing as typ
from pathlib import Path

import pytest

from rust_prover_tools.kani_routes import (
    LegacyRoute,
    SnapshotRoute,
    route_working_directory,
)


def _route(kind: str, directory: Path | None) -> LegacyRoute | SnapshotRoute:
    """Return one route of `kind` naming `directory`."""
    if kind == "legacy":
        assert directory is not None
        return LegacyRoute(installation=Path("/kani"), cwd=directory)
    return SnapshotRoute(pin=typ.cast("typ.Any", object()), cwd=directory)


@pytest.mark.parametrize("kind", ["legacy", "snapshot"])
@pytest.mark.parametrize("relative", [True, False])
def test_a_route_directory_is_resolved_against_the_injected_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    *,
    relative: bool,
) -> None:
    """A relative route directory is joined to the injected cwd, not Path.cwd()."""
    actual = tmp_path / "runner"
    injected = tmp_path / "work"
    actual.mkdir()
    injected.mkdir()
    monkeypatch.chdir(actual)
    directory = Path("project") if relative else injected / "project"

    resolved = route_working_directory(
        _route(kind, directory),
        process_cwd=injected,
    )

    assert resolved == (injected / "project" if relative else directory)


def test_a_snapshot_route_without_a_directory_uses_the_injected_cwd(
    tmp_path: Path,
) -> None:
    """The snapshot `cwd=None` fallback is preserved."""
    resolved = route_working_directory(
        SnapshotRoute(pin=typ.cast("typ.Any", object())),
        process_cwd=tmp_path,
    )

    assert resolved == tmp_path
