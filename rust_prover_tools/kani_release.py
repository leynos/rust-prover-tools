"""Explicit, admission-preserving execution of a qualified Kani release.

This route never downloads, installs, or changes the selected installation.
Kani 0.67.0 and 0.68.0 on Linux x86_64 are the qualified releases; snapshot
execution remains separate from this legacy boundary. The installation's own
`rustc-version` and `rust-toolchain-version` metadata select exactly one
release profile, and that profile supplies every expected identity. Cargo
configuration and compiler flags are validated by the feature helpers before
Cuprum runs the selected release.
"""

from __future__ import annotations

import dataclasses as dc
import logging
import os
import platform
import stat
import sys
import time
import typing as typ
from functools import partial

from rust_prover_tools.commands import CommandSpec, run_command
from rust_prover_tools.errors import CommandFailedError, ProverToolError
from rust_prover_tools.kani_exec_routing import admission_chain, runtime_search_path
from rust_prover_tools.kani_release_config import (
    VerificationConfig,
    backend_overrides,
    check_verification_config,
    checked_resolve,
    checked_stat,
)
from rust_prover_tools.kani_release_flags import verification_flags

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

__all__ = (
    "KANI_RELEASE_PROFILES",
    "KANI_RELEASE_VERSIONS",
    "KaniExecOptions",
    "KaniReleaseProfile",
    "exec_kani",
    "prepare_kani_command",
)

_LOGGER = logging.getLogger(__name__)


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


def _status_class(status: int) -> str:
    """Describe outcomes without including commands or captured user payload."""
    if status == 0:
        return "success"
    return "signal" if status < 0 else "nonzero"


def _emit_stage_event(
    stage: str,
    started: float,
    fields: cabc.Mapping[str, object],
    release: str,
) -> None:
    """Emit one bounded event for a completed stage, without private payloads.

    Every record on this logger carries the same fields, so an application sink
    can read ``stage`` without inspecting the message. A caller may add counts
    that describe a decision, but never names, paths, arguments, or output.
    """
    _LOGGER.info(
        "Kani execution stage completed",
        extra={
            "stage": stage,
            "release": release,
            "duration_seconds": time.monotonic() - started,
            **fields,
        },
    )


def _observe_stage[T](
    stage: str,
    operation: cabc.Callable[[], T],
    *,
    release: str,
    status_of: cabc.Callable[[T], int] | None = None,
) -> T:
    """Emit one opt-in structured event for a boundary stage, without payloads."""
    started = time.monotonic()
    status, category = "failure", "unexpected"
    try:
        result = operation()
    except CommandFailedError as exc:
        status, category = _status_class(exc.exit_code), "command"
        raise
    except ProverToolError:
        category = "validation"
        raise
    else:
        status = _status_class(status_of(result) if status_of else 0)
        category = "none" if status == "success" else "command"
        return result
    finally:
        # INFO keeps the normal CLI output unchanged unless the application
        # explicitly enables logging. Never attach exception text or traceback.
        _emit_stage_event(
            stage,
            started,
            {"status_class": status, "error_category": category},
            release,
        )


@dc.dataclass(frozen=True, slots=True)
class KaniExecOptions:
    """An explicit installed release, proof cwd, and literal verifier argv."""

    installation: Path
    cwd: Path
    arguments: tuple[str, ...]


def _select_release_profile(root: Path) -> KaniReleaseProfile:
    """Select one qualified release from the installation's own metadata.

    Both metadata values must match the same profile. A version from one
    release and a toolchain from another match nothing, so mixed installations
    are rejected rather than silently assigned the first version they name.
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


def _is_executable(path: Path) -> bool:
    """Distinguish missing/non-regular assets before checking execute access."""
    metadata = checked_stat(path)
    if metadata is None:
        return False
    return stat.S_ISREG(metadata.st_mode) and os.access(path, os.X_OK)


def _validate_installation(root: Path, profile: KaniReleaseProfile) -> None:
    """Validate the measured ABI metadata and required runtime assets."""
    if sys.platform != "linux" or platform.machine() != "x86_64":
        qualified = ", ".join(KANI_RELEASE_VERSIONS)
        msg = f"Kani exec currently qualifies only Linux x86_64 releases: {qualified}"
        raise ProverToolError(msg)
    for relative in (
        "bin/kani-driver",
        "bin/kani-compiler",
        "toolchain/bin/rustc",
        "toolchain/bin/cargo",
    ):
        path = root / relative
        if not _is_executable(path):
            msg = f"Kani release executable is missing or not executable: {path}"
            raise ProverToolError(msg)
    driver = root / "bin/kani-driver"
    if checked_resolve(driver) != driver:
        msg = "Kani driver must reside in the selected installation bin directory"
        raise ProverToolError(msg)
    toolchain = checked_resolve(root / "toolchain")
    for executable in ("cargo", "rustc"):
        resolved = checked_resolve(root / "toolchain/bin" / executable)
        if resolved.parent != toolchain / "bin":
            msg = "Kani executable must remain in the selected toolchain bin directory"
            raise ProverToolError(msg)
    runtime = root / "toolchain/lib" / profile.llvm_runtime
    metadata = checked_stat(runtime)
    if metadata is None or not stat.S_ISREG(metadata.st_mode):
        msg = "Kani release matching LLVM runtime is missing"
        raise ProverToolError(msg)


def _validate_arguments(arguments: tuple[str, ...]) -> None:
    """Reject routes that could install or change the checked Cargo context."""
    forbidden = ("--config", "--profile", "--manifest-path")
    has_forbidden_route = arguments[:1] == ("setup",) or any(
        arg.split("=", 1)[0] in forbidden for arg in arguments
    )
    if not arguments or has_forbidden_route:
        msg = (
            "Kani exec needs verifier arguments without setup, --config, "
            "--profile, or --manifest-path"
        )
        raise ProverToolError(msg)


def _apply_backend_overrides(
    child: dict[str, str],
    config: VerificationConfig,
    release: str,
) -> None:
    """Pin every accepted profile backend to LLVM inside the child only.

    Cargo reads `CARGO_PROFILE_<NAME>_CODEGEN_BACKEND` in preference to profile
    tables in configuration files and manifests, so the selected release always
    compiles with its own backend regardless of what the repository asked for.
    """
    started = time.monotonic()
    spellings = {selection.profile for selection in config.selections}
    variables = backend_overrides(config)
    child.update(variables)
    if not config.selections:
        # No profile selected a backend, so there is no decision to report. An
        # event per run would be noise and would make the stage log depend on
        # an unrelated empty repository.
        return
    # Report the decision without naming profiles, paths, or configuration
    # values. A collision means two spellings share one normalized variable;
    # one profile declared in several files is a duplicate, not a collision.
    # The event keeps the stage schema so a sink can read every record alike.
    _emit_stage_event(
        "backend_overrides",
        started,
        {
            "status_class": "success",
            "error_category": "none",
            "operation": "backend_overrides",
            "selection_count": len(config.selections),
            "variable_count": len(variables),
            "collision_count": len(spellings) - len(variables),
        },
        release,
    )


def _prepare_kani_command(
    options: KaniExecOptions,
    environment: cabc.Mapping[str, str],
    *,
    root: Path | None = None,
    profile: KaniReleaseProfile | None = None,
) -> CommandSpec:
    """Build the validated verifier command for an already selected release."""
    if root is None:
        root = checked_resolve(options.installation)
    directory = checked_stat(options.cwd)
    if directory is None or not stat.S_ISDIR(directory.st_mode):
        msg = "Kani exec requires an existing proof working directory"
        raise ProverToolError(msg)
    cwd = checked_resolve(options.cwd)
    if profile is None:
        profile = _select_release_profile(root)
    _validate_installation(root, profile)
    _validate_arguments(options.arguments)
    config = check_verification_config(cwd, environment)
    flags = verification_flags(environment)
    child = dict(environment)
    _apply_backend_overrides(child, config, profile.version)
    child["LD_LIBRARY_PATH"] = runtime_search_path(
        root / "toolchain/lib", child.get("LD_LIBRARY_PATH", "")
    )
    child["RUSTFLAGS"] = " ".join(flags)
    # Cuprum overlays rather than replaces the environment. Both spellings
    # carry equivalent sanitized flags; Kani synthesizes encoded flags from the
    # plain spelling before launching its bundled Cargo.
    child["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(flags)
    path_prefix = (
        str(root / "toolchain/bin"),
        str(root / "bin"),
        str(root / "pyroot/bin"),
    )
    for variable, prefix in (
        ("PATH", path_prefix),
        ("PYTHONPATH", (str(root / "pyroot"),)),
    ):
        inherited = child.get(variable)
        child[variable] = os.pathsep.join((*prefix, inherited) if inherited else prefix)
    child["RUSTUP_TOOLCHAIN"] = profile.toolchain
    return CommandSpec(
        (str(root / "bin/kani-driver"), "kani", *options.arguments), cwd=cwd, env=child
    )


def prepare_kani_command(
    options: KaniExecOptions, environment: cabc.Mapping[str, str]
) -> CommandSpec:
    """Construct a child-scoped verifier command after routing validation.

    Parameters
    ----------
    options : KaniExecOptions
        Explicit release installation, proof cwd, and literal arguments.
    environment : Mapping[str, str]
        Injected inherited environment; wrapper values are retained verbatim.

    Returns
    -------
    CommandSpec
        Validated Cuprum specification with normalized verification flags.

    Raises
    ------
    ProverToolError
        Installation, arguments, or configuration cannot be qualified safely.
    """
    return _prepare_kani_command(options, environment)


def _checked_identity(
    spec: CommandSpec,
    argv: tuple[str, ...],
    expected: str,
    tool: str,
) -> None:
    """Query a selected tool without masking nonzero status or identity drift."""
    result = run_command(CommandSpec(argv, cwd=spec.cwd, env=spec.env))
    if result.exit_code != 0:
        raise CommandFailedError(argv[0], result.exit_code, result.stderr)
    actual = result.stdout.strip()
    if actual != expected:
        msg = (
            f"Kani {tool} identity does not match the qualified release "
            f"metadata: expected {expected!r}, found {actual!r}"
        )
        raise ProverToolError(msg)


def _checked_verifier(spec: CommandSpec, profile: KaniReleaseProfile) -> None:
    """Accept only the qualified driver's complete version response."""
    version = run_command(
        CommandSpec((spec.argv[0], "kani", "--version"), cwd=spec.cwd, env=spec.env)
    )
    if version.exit_code != 0:
        raise CommandFailedError(spec.argv[0], version.exit_code, version.stderr)
    output = (version.stdout + version.stderr).strip()
    if output not in profile.verifier_identities:
        expected = " or ".join(repr(value) for value in profile.verifier_identities)
        msg = (
            "Kani selected verifier identity is outside the qualified "
            f"{profile.version} release: expected {expected}, found {output!r}"
        )
        raise ProverToolError(msg)


def exec_kani(options: KaniExecOptions, environment: cabc.Mapping[str, str]) -> int:
    """Validate identities and stream a qualified release invocation through Cuprum.

    Parameters
    ----------
    options : KaniExecOptions
        Explicit release and proof invocation.
    environment : Mapping[str, str]
        Injected inherited environment, including admission wrappers.

    Returns
    -------
    int
        Child status, including negative signal status, without success masking.

    Raises
    ------
    ProverToolError
        The release identity or verification route could not be qualified.
    CommandFailedError
        An identity query failed before proof execution.
    """
    root = checked_resolve(options.installation)
    profile = _select_release_profile(root)
    spec = _observe_stage(
        "validation",
        partial(
            _prepare_kani_command,
            options,
            environment,
            root=root,
            profile=profile,
        ),
        release=profile.version,
    )
    chain = admission_chain(environment)
    for stage, relative, tool in (
        ("rustc_identity", "toolchain/bin/rustc", "rustc"),
        ("compiler_identity", "bin/kani-compiler", "compiler"),
    ):
        _observe_stage(
            stage,
            partial(
                _checked_identity,
                spec,
                (*chain, str(root / relative), "--version"),
                profile.rustc_identity,
                tool,
            ),
            release=profile.version,
        )
    _observe_stage(
        "verifier_identity",
        partial(_checked_verifier, spec, profile),
        release=profile.version,
    )
    return _observe_stage(
        "proof",
        partial(run_command, dc.replace(spec, echo=True)),
        release=profile.version,
        status_of=lambda result: result.exit_code,
    ).exit_code
