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

from cuprum.context import EnvMode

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
from rust_prover_tools.kani_release_events import (
    StageEvent,
    emit_stage_event,
    observe_stage,
)
from rust_prover_tools.kani_release_flags import verification_flags
from rust_prover_tools.kani_release_profile import (
    KANI_RELEASE_PROFILES,
    KANI_RELEASE_VERSIONS,
    KaniReleaseProfile,
    select_release_profile,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from rust_prover_tools.commands import CommandResult

__all__ = (
    "KANI_RELEASE_PROFILES",
    "KANI_RELEASE_VERSION",
    "KANI_RELEASE_VERSIONS",
    "KaniExecOptions",
    "KaniReleaseProfile",
    "checked_identity",
    "checked_verifier",
    "exec_kani",
    "prepare_kani_command",
    "prepare_kani_installation",
    "validate_kani_arguments",
)

_LOGGER = logging.getLogger(__name__)

#: Default release the supervised adapter is qualified for. Main's profile
#: registry carries the full qualified set; this name is the branch's adapter
#: default and the pre-profile spelling callers still import.
KANI_RELEASE_VERSION: typ.Final[str] = "0.67.0"


def validate_kani_arguments(arguments: tuple[str, ...]) -> None:
    """Validate a literal verifier argument vector.

    Kept as the public spelling of the internal validator so callers written
    against the earlier release module keep working unchanged.
    """
    _validate_arguments(arguments)


@dc.dataclass(frozen=True, slots=True)
class KaniExecOptions:
    """An explicit installed release, proof cwd, and literal verifier argv."""

    installation: Path
    cwd: Path
    arguments: tuple[str, ...]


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
    emit_stage_event(
        StageEvent("backend_overrides", release),
        _LOGGER,
        started,
        {
            "status_class": "success",
            "error_category": "none",
            "operation": "backend_overrides",
            "selection_count": len(config.selections),
            "variable_count": len(variables),
            "collision_count": len(spellings) - len(variables),
        },
    )


# One sealed preparation policy; the keyword-only seams are all required.
# pylint: disable-next=too-many-arguments
def _prepare_kani_command(  # ruff: ignore[too-many-parameters]
    options: KaniExecOptions,
    environment: cabc.Mapping[str, str],
    *,
    root: Path | None = None,
    profile: KaniReleaseProfile | None = None,
    validate_arguments: bool = True,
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
        profile = select_release_profile(root)
    _validate_installation(root, profile)
    if validate_arguments:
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


def prepare_kani_installation(
    options: KaniExecOptions, environment: cabc.Mapping[str, str]
) -> tuple[CommandSpec, Path]:
    """Build a validated command whose child environment is frozen.

    The supervised route derives every harness command from one qualification,
    so the environment is replaced rather than overlaid: a later host change
    cannot reach a derived command.
    """
    root = checked_resolve(options.installation)
    spec = _prepare_kani_command(
        options, environment, root=root, validate_arguments=False
    )
    return dc.replace(spec, env_mode=EnvMode.REPLACE), root


def checked_identity(
    spec: CommandSpec,
    argv: tuple[str, ...],
    expected: str,
    tool: str,
) -> None:
    """Query a selected tool without masking nonzero status or identity drift.

    The probe is derived from the qualified base rather than rebuilt, so its
    working directory, environment, and environment mode are exactly those the
    proof command will use.
    """
    result = run_command(dc.replace(spec, argv=argv))
    if result.exit_code != 0:
        raise CommandFailedError(argv[0], result.exit_code, result.stderr)
    actual = result.stdout.strip()
    if actual != expected:
        msg = (
            f"Kani {tool} identity does not match the qualified release "
            f"metadata: expected {expected!r}, found {actual!r}"
        )
        raise ProverToolError(msg)


def checked_verifier(spec: CommandSpec, profile: KaniReleaseProfile) -> None:
    """Accept only the qualified driver's complete version response."""
    version = run_command(dc.replace(spec, argv=(spec.argv[0], "kani", "--version")))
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


def _proof_status(result: object) -> int:
    """Return the child status from a proof-run command result."""
    return typ.cast("CommandResult", result).exit_code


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
    selected: KaniReleaseProfile | None = None

    def prepare() -> tuple[CommandSpec, KaniReleaseProfile, Path]:
        """Resolve, select and validate the release inside the observed stage."""
        nonlocal selected
        root = checked_resolve(options.installation)
        selected = select_release_profile(root)
        spec = _prepare_kani_command(
            options,
            environment,
            root=root,
            profile=selected,
        )
        return spec, selected, root

    spec, profile, root = observe_stage(
        StageEvent(
            "validation",
            lambda: selected.version if selected is not None else "unselected",
        ),
        _LOGGER,
        prepare,
    )
    chain = admission_chain(environment)
    for stage, relative, tool in (
        ("rustc_identity", "toolchain/bin/rustc", "rustc"),
        ("compiler_identity", "bin/kani-compiler", "compiler"),
    ):
        observe_stage(
            StageEvent(stage, profile.version),
            _LOGGER,
            partial(
                checked_identity,
                spec,
                (*chain, str(root / relative), "--version"),
                profile.rustc_identity,
                tool,
            ),
        )
    observe_stage(
        StageEvent("verifier_identity", profile.version),
        _LOGGER,
        partial(checked_verifier, spec, profile),
    )
    return observe_stage(
        StageEvent("proof", profile.version, _proof_status),
        _LOGGER,
        partial(run_command, dc.replace(spec, echo=True)),
    ).exit_code
