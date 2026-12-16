"""Behavioural tests for the Kani frontend build checks.

`tools/kani-frontend/verify.sh` holds the checks the build workflow relies on:
the two-build comparison, the proof that the archive holds the built
executables, the recorded-version check, and the attestation job's digest
check. These tests run the real script against stub inputs, with a `cargo`
shim that prints the install record the script reads.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import typing as typ
from pathlib import Path

import pytest

from rust_prover_tools.kani_frontend_pack import pack_frontend
from tests.conftest import IS_MUTMUT_SANDBOX

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "kani-frontend" / "verify.sh"
VERSION = "0.67.0"
NAME = f"kani-verifier-{VERSION}-x86_64-unknown-linux-gnu.tar.gz"

pytestmark = pytest.mark.skipif(
    IS_MUTMUT_SANDBOX,
    reason="mutmut's mutants/ sandbox does not copy tools/",
)


class Build(typ.NamedTuple):
    """Two stub build rounds and the environment that runs the script."""

    roots: tuple[Path, Path]
    outs: tuple[Path, Path]
    release: Path
    env: dict[str, str]


def _round(base: Path, label: str, *, kani: bytes) -> tuple[Path, Path]:
    """Create one stub build root and its packed output directory."""
    root = base / f"root-{label}"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "cargo-kani").write_bytes(b"cargo-kani-bytes")
    (root / "bin" / "kani").write_bytes(kani)
    out = base / f"out-{label}"
    out.mkdir()
    digest = pack_frontend(root / "bin", out / NAME)
    (out / "sha256").write_text(f"{digest}\n", encoding="utf-8")
    return root, out


def _shim(base: Path, recorded_version: str) -> dict[str, str]:
    """Return an environment whose `cargo install --list` reports a version."""
    shim = base / "shim"
    shim.mkdir()
    cargo = shim / "cargo"
    cargo.write_text(
        "#!/usr/bin/env bash\n"
        f"printf 'kani-verifier v{recorded_version}:\\n    cargo-kani\\n    kani\\n'\n",
        encoding="utf-8",
    )
    cargo.chmod(0o755)
    return {**os.environ, "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"}


def _build(
    tmp_path: Path, *, second_kani: bytes = b"kani-bytes", recorded: str = VERSION
) -> Build:
    """Create both rounds, the release directory and the shimmed environment."""
    one = _round(tmp_path, "one", kani=b"kani-bytes")
    two = _round(tmp_path, "two", kani=second_kani)
    return Build(
        (one[0], two[0]),
        (one[1], two[1]),
        tmp_path / "release",
        _shim(tmp_path, recorded),
    )


def _verify(build: Build, version: str = VERSION) -> subprocess.CompletedProcess[str]:
    """Run `verify.sh build` against the stub rounds."""
    return subprocess.run(
        [
            str(SCRIPT),
            "build",
            version,
            NAME,
            str(build.roots[0]),
            str(build.roots[1]),
            str(build.outs[0]),
            str(build.outs[1]),
            str(build.release),
        ],
        capture_output=True,
        text=True,
        env=build.env,
        check=False,
    )


def test_matching_builds_stage_the_archive_and_print_outputs(tmp_path: Path) -> None:
    """Agreeing builds publish the digest and a checksum file."""
    build = _build(tmp_path)
    done = _verify(build)
    assert done.returncode == 0, done.stderr
    digest = hashlib.sha256((build.release / NAME).read_bytes()).hexdigest()
    assert done.stdout.splitlines() == [f"sha256={digest}", f"archive={NAME}"]
    assert (build.release / f"{NAME}.sha256").read_text().split()[0] == digest


def test_disagreeing_digests_fail_and_stage_nothing(tmp_path: Path) -> None:
    """Two builds that differ stop the run before anything is staged."""
    done = _verify(_build(tmp_path, second_kani=b"different"))
    assert done.returncode == 1
    assert "the two builds disagree" in done.stderr
    assert not (tmp_path / "release").exists()


def test_a_recorded_version_that_differs_fails(tmp_path: Path) -> None:
    """The install record must name exactly the requested version."""
    done = _verify(_build(tmp_path, recorded="0.67.01"))
    assert done.returncode == 1
    assert "different kani-verifier" in done.stderr


def test_an_archive_that_is_not_the_built_executables_fails(tmp_path: Path) -> None:
    """Members must equal the built executables even if digests agree."""
    build = _build(tmp_path)
    (build.roots[0] / "bin" / "kani").write_bytes(b"swapped after packing")
    done = _verify(build)
    assert done.returncode == 1
    assert "differs from the built executable" in done.stderr


def test_a_malformed_version_fails(tmp_path: Path) -> None:
    """A version with a suffix is refused before any comparison."""
    done = _verify(_build(tmp_path), version="0.67.0-rc1")
    assert done.returncode == 1
    assert "three numeric components" in done.stderr


def test_archive_check_accepts_the_built_digest_and_refuses_another(
    tmp_path: Path,
) -> None:
    """The attestation job's digest check passes only on an exact match."""
    archive = tmp_path / NAME
    digest = pack_frontend(_build(tmp_path).roots[0] / "bin", archive)
    ok = subprocess.run(
        [str(SCRIPT), "archive", str(archive), digest],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0
    bad = subprocess.run(
        [str(SCRIPT), "archive", str(archive), "0" * 64],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 1
    assert "differs from the built digest" in bad.stderr
