"""Prebuilt Kani binary installation.

The installer selects a version- and target-indexed release record, downloads
the pinned frontend archive and the matching Kani native bundle, verifies
both pinned SHA-256 digests, extracts only the `cargo-kani` and `kani`
executables, and then runs `cargo kani setup` with the verified local bundle.
The post-install version probe must report the selected release version.
Compiling Kani from source remains available through the opt-in `--compile`
fallback in `rust_prover_tools.kani`.
"""

from __future__ import annotations

import contextlib
import dataclasses as dc
import logging
import os
import platform
import typing as typ
from pathlib import Path
from time import monotonic

from rust_prover_tools.binary_assets import (
    KANI_PREBUILT_RELEASES,
    PREBUILT_KANI_VERSIONS,
    KaniPrebuiltRelease,
    kani_prebuilt_release,
)
from rust_prover_tools.commands import CommandSpec, run_checked
from rust_prover_tools.downloads import download_pinned
from rust_prover_tools.errors import ProverToolError
from rust_prover_tools.kani_archive import extract_frontend
from rust_prover_tools.observability import log_event
from rust_prover_tools.path_resolution import resolve_configured_path
from rust_prover_tools.platforms import HostLibc, detect_host_libc, kani_target
from rust_prover_tools.versions import parse_tool_version

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = (
    "KaniBinaryInstallOptions",
    "default_kani_cache_dir",
    "default_kani_install_dir",
    "install_kani_binary",
)

_LOGGER = logging.getLogger(__name__)


@dc.dataclass(frozen=True, slots=True)
class KaniBinaryInstallOptions:
    """Options for installing prebuilt Kani binaries.

    Attributes
    ----------
    repo_root : Path
        Repository root used to resolve relative cache and install paths.
    version : str
        Requested Kani version. It must match a pinned prebuilt release for
        this host.
    version_file : Path
        Version file named in status messages.
    is_override : bool
        Whether the version came from an explicit override rather than the
        version file.
    install_dir : Path | None
        Directory for `cargo-kani` and `kani`. Defaults to Cargo's binary
        directory.
    cache_dir : Path | None
        Directory for verified release archives. Defaults to
        `.cache/kani` below the repository root.
    should_setup : bool
        Whether to run `cargo kani setup --use-local-bundle`.
    should_verify : bool
        Whether to run `cargo kani --version`.
    """

    repo_root: Path
    version: str
    version_file: Path
    is_override: bool = False
    install_dir: Path | None = None
    cache_dir: Path | None = None
    should_setup: bool = True
    should_verify: bool = True


def default_kani_install_dir() -> Path:
    """Return Cargo's binary directory.

    Returns
    -------
    Path
        `$CARGO_HOME/bin`, or `$HOME/.cargo/bin` when `CARGO_HOME` is unset.
    """
    cargo_home = os.environ.get("CARGO_HOME")
    if cargo_home:
        return Path(cargo_home).expanduser() / "bin"
    return Path.home() / ".cargo" / "bin"


def default_kani_cache_dir(repo_root: Path) -> Path:
    """Return the default Kani archive cache directory.

    Parameters
    ----------
    repo_root : Path
        Repository root.

    Returns
    -------
    Path
        `.cache/kani` below the repository root.
    """
    return repo_root / ".cache" / "kani"


def _prebuilt_targets() -> tuple[str, ...]:
    """Return every target with a qualified prebuilt Kani release."""
    return tuple(
        dict.fromkeys(release.target for release in KANI_PREBUILT_RELEASES.values())
    )


def _select_release(version: str) -> KaniPrebuiltRelease:
    """Select the complete release record for this host and version.

    Raises
    ------
    ProverToolError
        The host has no qualified target, the version is not qualified, or the
        version is qualified on other targets but not this one.
    """
    target = kani_target()
    if target is None:
        qualified = ", ".join(_prebuilt_targets())
        msg = (
            "prebuilt Kani binaries are not available for "
            f"{platform.system()} {platform.machine().lower()}; qualified "
            f"targets are {qualified}. "
            "Re-run with --compile to build Kani from source."
        )
        raise ProverToolError(msg)
    release = kani_prebuilt_release(version, target)
    if release is not None:
        return release
    fallback = "Re-run with --compile to build Kani from source."
    if version not in PREBUILT_KANI_VERSIONS:
        available = ", ".join(PREBUILT_KANI_VERSIONS)
        msg = (
            f"no pinned prebuilt Kani binaries for {version}; the bundled "
            f"prebuilt releases are {available}. {fallback}"
        )
        raise ProverToolError(msg)
    msg = f"no pinned prebuilt Kani binaries for {version} on {target}. {fallback}"
    raise ProverToolError(msg)


def _require_host_glibc(
    release: KaniPrebuiltRelease,
    libc: HostLibc,
) -> None:
    """Refuse a host whose C library cannot run the release's frontend.

    Raises
    ------
    ProverToolError
        The release records a glibc floor and the host is below it, uses musl,
        or has a C library that could not be identified.
    """
    required = release.min_glibc
    if required is None:
        return
    need = f"glibc {required[0]}.{required[1]} or newer"
    fix = (
        "Re-run with --compile to build Kani from source, or use a newer host "
        "such as Ubuntu 24.04."
    )
    if libc.family == "glibc" and libc.version is not None:
        if libc.version >= required:
            return
        have = f"glibc {libc.version[0]}.{libc.version[1]}"
    elif libc.family == "musl":
        have = "musl libc"
    else:
        have = "a C library that could not be identified"
    log_event(
        _LOGGER,
        "kani.install.refused",
        reason="host_glibc",
        version=release.version,
        libc_family=libc.family,
        host_glibc=(
            f"{libc.version[0]}.{libc.version[1]}" if libc.version is not None else ""
        ),
        required_glibc=f"{required[0]}.{required[1]}",
    )
    msg = (
        f"the prebuilt Kani {release.version} frontend for {release.target} "
        f"needs {need}; this host has {have}. {fix}"
    )
    raise ProverToolError(msg)


def install_kani_binary(
    options: KaniBinaryInstallOptions,
    *,
    libc_lookup: cabc.Callable[[], HostLibc] | None = None,
) -> tuple[str, ...]:
    """Install the selected prebuilt Kani release.

    Parameters
    ----------
    options : KaniBinaryInstallOptions
        Version, paths, and optional setup and verification flags.
    libc_lookup : Callable[[], HostLibc] | None
        Replacement for the host C library check, for tests.

    Returns
    -------
    tuple[str, ...]
        User-facing status messages for completed steps.

    Raises
    ------
    ProverToolError
        Raised for an unsupported host or target, an unpinned version, an
        host glibc below the release's floor, an invalid archive, a download
        limit, a version mismatch, or a filesystem failure.
    CommandFailedError
        Raised when `cargo kani setup` or `cargo kani --version` fails.
    """
    release = _select_release(options.version)
    _require_host_glibc(release, (libc_lookup or detect_host_libc)())
    install_dir = resolve_configured_path(
        options.install_dir,
        options.repo_root,
        default_kani_install_dir(),
    )
    cache_dir = resolve_configured_path(
        options.cache_dir,
        options.repo_root,
        default_kani_cache_dir(options.repo_root),
    )
    source = f"from {options.version_file}" if not options.is_override else "(override)"
    started = monotonic()
    log_event(_LOGGER, "kani.install.start", version=options.version)
    lines = [f"Installing Kani {options.version} prebuilt binaries {source}."]
    with _phase("download"):
        frontend, bundle = _download_assets(cache_dir, release)
    lines.append(
        f"Extracting Kani {options.version} binaries into {install_dir}.",
    )
    with _phase("extract"):
        extracted_bytes = extract_frontend(
            frontend,
            install_dir,
            asset=release.frontend,
        )

    if options.should_setup:
        lines.append(f"Running cargo kani setup for Kani {options.version}.")
        with _phase("setup"):
            _run_setup(install_dir, bundle, release)

    if options.should_verify:
        lines.append("Verifying cargo kani is callable.")
        with _phase("verify"):
            verifier_output = _run_verify(install_dir, options.version)
        if verifier_output:
            lines.append(verifier_output)

    log_event(
        _LOGGER,
        "kani.install.complete",
        version=options.version,
        bytes=extracted_bytes,
        elapsed_seconds=monotonic() - started,
    )
    return tuple(lines)


@contextlib.contextmanager
def _phase(reason: str) -> cabc.Generator[None]:
    """Record one bounded installer failure category for the enclosed step."""
    try:
        yield
    except ProverToolError:
        log_event(_LOGGER, "kani.install.failed", reason=reason)
        raise


def _download_assets(
    cache_dir: Path,
    release: KaniPrebuiltRelease,
) -> tuple[Path, Path]:
    """Download both archives for one selected release into the cache."""
    frontend = download_pinned(
        release.frontend,
        cache_dir / release.frontend.name,
    )
    bundle = download_pinned(
        release.bundle,
        cache_dir / release.bundle.name,
    )
    return frontend, bundle


def _path_env(install_dir: Path) -> dict[str, str]:
    """Return a PATH overlay that makes the extracted Kani binaries visible."""
    entries = [str(install_dir)]
    inherited = os.environ.get("PATH")
    if inherited:
        entries.append(inherited)
    return {"PATH": os.pathsep.join(entries)}


def _run_setup(
    install_dir: Path,
    bundle: Path,
    release: KaniPrebuiltRelease,
) -> None:
    """Run `cargo kani setup` with the verified local bundle."""
    run_checked(
        CommandSpec(
            (
                "cargo",
                "kani",
                "setup",
                "--use-local-bundle",
                str(bundle),
            ),
            env=_path_env(install_dir),
        ),
    )
    log_event(_LOGGER, "kani.setup.complete", asset=release.bundle.name)


def _run_verify(install_dir: Path, version: str) -> str:
    """Run and authenticate `cargo kani --version` against the selection."""
    result = run_checked(
        CommandSpec(
            ("cargo", "kani", "--version"),
            env=_path_env(install_dir),
        ),
    )
    output = "\n".join((result.stdout, result.stderr))
    actual = parse_tool_version(output, tool_name="Kani")
    if actual != version:
        msg = (
            "installed Kani version does not match the selected release: "
            f"expected {version}, found {actual}"
        )
        raise ProverToolError(msg)
    log_event(_LOGGER, "kani.verify.complete")
    return result.stdout.strip()
