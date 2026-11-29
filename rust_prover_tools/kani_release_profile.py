"""Frozen identities of the qualified Kani releases on Linux x86_64.

Each profile pairs both metadata values the release installs: the exact rustc
identity and the exact Rustup toolchain identifier. It also records the LLVM
runtime filename and the accepted `kani-driver kani --version` responses. A
release joins this set only after its publisher digests and runtime identities
have been measured; the profile is selected from the installation's own
metadata, never from its directory name.
"""

from __future__ import annotations

import dataclasses as dc
import typing as typ

from rust_prover_tools.errors import ProverToolError

if typ.TYPE_CHECKING:
    from pathlib import Path

__all__ = (
    "KANI_RELEASE_PROFILES",
    "KANI_RELEASE_VERSIONS",
    "KaniReleaseProfile",
    "select_release_profile",
)


@dc.dataclass(frozen=True, slots=True)
class KaniReleaseProfile:
    """Exact identities of one qualified Kani release on Linux x86_64.

    Attributes
    ----------
    version : str
        Kani release version.
    rustc_identity : str
        Exact output of the selected toolchain's `rustc --version` and of
        `kani-compiler --version`.
    toolchain : str
        Exact `RUSTUP_TOOLCHAIN` identifier.
    llvm_runtime : str
        Matching LLVM runtime filename below `toolchain/lib`.
    verifier_identities : tuple[str, ...]
        Accepted exact outputs of `kani-driver kani --version`.
    """

    version: str
    rustc_identity: str
    toolchain: str
    llvm_runtime: str
    verifier_identities: tuple[str, ...]


KANI_RELEASE_PROFILES: typ.Final[tuple[KaniReleaseProfile, ...]] = (
    KaniReleaseProfile(
        version="0.67.0",
        rustc_identity="rustc 1.93.0-nightly (53732d5e0 2025-11-20)",
        toolchain="nightly-2025-11-21-x86_64-unknown-linux-gnu",
        llvm_runtime="libLLVM.so.21.1-rust-1.93.0-nightly",
        # 0.67.0 emitted both spellings across the measured driver builds.
        verifier_identities=("kani 0.67.0", "cargo-kani 0.67.0"),
    ),
    KaniReleaseProfile(
        version="0.68.0",
        rustc_identity="rustc 1.100.0-nightly (8925ea358 2026-08-20)",
        toolchain="nightly-2026-08-21-x86_64-unknown-linux-gnu",
        llvm_runtime="libLLVM.so.23.1-rust-1.100.0-nightly",
        # The driver appends the bundled CBMC version when the release `bin`
        # directory is on PATH, as it is in the prepared child environment.
        verifier_identities=("Kani Rust Verifier 0.68.0 (cargo plugin)\nCBMC 6.11.0",),
    ),
)

KANI_RELEASE_VERSIONS: typ.Final[tuple[str, ...]] = tuple(
    profile.version for profile in KANI_RELEASE_PROFILES
)


def select_release_profile(root: Path) -> KaniReleaseProfile:
    """Select one qualified release from the installation's own metadata.

    Both metadata values must match the same profile. A version from one
    release and a toolchain from another match nothing, so mixed installations
    are rejected rather than silently assigned the first version they name.

    Parameters
    ----------
    root : Path
        Selected release installation root.

    Returns
    -------
    KaniReleaseProfile
        The single profile whose compiler and toolchain identities match.

    Raises
    ------
    ProverToolError
        The metadata is missing, unreadable, or outside the qualified set.
    """
    try:
        identity = (root / "rustc-version").read_text(encoding="utf-8").strip()
        toolchain = (
            (root / "rust-toolchain-version").read_text(encoding="utf-8").strip()
        )
    except (OSError, UnicodeError) as exc:
        msg = "Kani exec requires a complete, explicitly selected release installation"
        raise ProverToolError(msg) from exc
    for profile in KANI_RELEASE_PROFILES:
        if (identity, toolchain) == (profile.rustc_identity, profile.toolchain):
            return profile
    qualified = ", ".join(KANI_RELEASE_VERSIONS)
    msg = (
        "Kani release compiler identity is outside the qualified releases "
        f"({qualified}): rustc-version={identity!r}, "
        f"rust-toolchain-version={toolchain!r}"
    )
    raise ProverToolError(msg)
