"""Hold repository-root resolution to one checked directory."""

from __future__ import annotations

import typing as typ

from rust_prover_tools.kani_cli_grammar import KANI_067
from rust_prover_tools.kani_harness_run import (
    KaniHarnessRunOptions,
    KaniPreparationDependencies,
    LegacyRoute,
    qualify_harnesses,
)
from rust_prover_tools.kani_inventory import (
    HarnessInventory,
    InventoryHarness,
    PackageInventory,
)
from rust_prover_tools.kani_routes import PreparedRoute
from rust_prover_tools.supervision import LaunchCommand

if typ.TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _inventory() -> HarnessInventory:
    """Return one package-qualified inventory entry."""
    return HarnessInventory((
        PackageInventory(
            "alpha",
            (
                InventoryHarness(
                    package="alpha",
                    target="alpha",
                    target_kind="lib",
                    harness="harnesses::a",
                    source="src/lib.rs",
                    line=1,
                ),
            ),
        ),
    ))


def _prepared() -> PreparedRoute:
    """Return a prepared route that composes a trivial command."""

    def build(harness: InventoryHarness) -> LaunchCommand:
        """Compose one command for `harness`."""
        del harness
        return LaunchCommand(("driver", "kani"))

    return PreparedRoute(grammar=KANI_067, kind="test", build=build)


def test_discovery_is_anchored_to_the_resolved_repository_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Discovery inspects the root the route check compared, not its spelling."""
    import rust_prover_tools.kani_harness_run as run_module

    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    seen: list[Path] = []
    inventory = _inventory()

    def record_discovery(
        root: Path,
        packages: object,
        *,
        metadata: object = None,
    ) -> HarnessInventory:
        """Record the workspace root discovery received."""
        del packages, metadata
        seen.append(root)
        return inventory

    monkeypatch.setattr(run_module, "discover_inventory", record_discovery)
    options = KaniHarnessRunOptions(
        repo_root=link,
        route=LegacyRoute(installation=tmp_path, cwd=link),
        packages=("alpha",),
    )
    dependencies = KaniPreparationDependencies(
        metadata=lambda root: (), prepare=lambda route: _prepared()
    )

    qualify_harnesses(options, dependencies)

    assert seen == [real.resolve()]
