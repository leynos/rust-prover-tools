"""Opt-in evidence that Kani 0.68.0 verifies the release-path fixtures.

These cases run the real 0.68.0 release through `prover-tools kani exec` rather
than a stub. The compiler-floor fixture requires Rust 1.94 or newer, which the
Rust 1.100 toolchain bundled by 0.68.0 satisfies, and the build-script fixture
proves that a build script's environment reaches the compiler. Set
`PROVER_TOOLS_KANI_068_INSTALLATION` to the installation root to run them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_INSTALLATION = os.environ.get("PROVER_TOOLS_KANI_068_INSTALLATION")
_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "kani_snapshot" / "proofs"

pytestmark = pytest.mark.skipif(
    not _INSTALLATION,
    reason="set PROVER_TOOLS_KANI_068_INSTALLATION to run release-path fixtures",
)

#: Caller state that would change the compiler invocation being measured.
_IGNORED = frozenset({
    "RUSTC_WRAPPER",
    "RUSTC_WORKSPACE_WRAPPER",
    "RUSTDOC",
    "RUSTFLAGS",
    "CARGO_ENCODED_RUSTFLAGS",
    "RUSTUP_TOOLCHAIN",
    "CARGO_BUILD_RUSTC_WRAPPER",
    "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER",
    "CARGO_BUILD_RUSTDOC",
    "CARGO_PROFILE_DEV_CODEGEN_BACKEND",
})


def _clean_environment(tmp_path: Path) -> dict[str, str]:
    """Return an environment with caller Cargo roots and routing removed."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in _IGNORED and not key.startswith("CARGO_")
    }
    environment["CARGO_HOME"] = str(tmp_path / "cargo-home")
    return environment


def _run_fixture(tmp_path: Path, fixture: str, harness: str) -> None:
    """Copy one fixture and verify its named harness through the release path."""
    installation = Path(_INSTALLATION or "")
    project = tmp_path / fixture
    shutil.copytree(_FIXTURES / fixture, project)
    completed = subprocess.run(
        (
            sys.executable,
            "-m",
            "rust_prover_tools.cli",
            "kani",
            "exec",
            "--installation",
            str(installation),
            "--cwd",
            str(project),
            "--extra-arg=--harness",
            f"--extra-arg={harness}",
        ),
        cwd=Path(__file__).resolve().parents[1],
        env=_clean_environment(tmp_path),
        capture_output=True,
        text=True,
        check=False,
        timeout=900,
    )
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert "VERIFICATION:- SUCCESSFUL" in output, output
    assert harness in output, output


def test_compiler_floor_fixture_verifies(tmp_path: Path) -> None:
    """The 0.68.0 toolchain compiles and verifies the 1.94 floor fixture."""
    _run_fixture(tmp_path, "compiler_floor", "bounded_adjacent_pairs_are_exact")


def test_build_script_fixture_verifies(tmp_path: Path) -> None:
    """The release runs a build script whose environment reaches the compiler."""
    _run_fixture(tmp_path, "build-rs-works", "check")
