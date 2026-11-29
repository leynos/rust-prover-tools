"""Qualify one Kani release installation and run it with typed stage events.

Qualification is a single sequence: validate the installation and Cargo
routing, build the child environment, then probe the rustc, compiler, and
verifier identities. A supervised run performs that sequence once and derives
every harness invocation from the result, so no harness can observe a
different installation or environment from the one whose identities were
checked.

Stage events stay bounded: they carry a stage name, release, duration, status
class, and error category, never a path, argument list, or captured output.
"""

from __future__ import annotations

import dataclasses as dc
import logging
import typing as typ
from functools import partial

from rust_prover_tools import kani_release
from rust_prover_tools.errors import CommandFailedError, ProverToolError
from rust_prover_tools.kani_exec_routing import admission_chain
from rust_prover_tools.kani_release import KaniExecOptions, prepare_kani_command
from rust_prover_tools.kani_release_config import checked_resolve
from rust_prover_tools.kani_release_events import StageEvent
from rust_prover_tools.kani_release_events import observe_stage as _emit_stage
from rust_prover_tools.kani_release_profile import (
    KaniReleaseProfile,
    select_release_profile,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from rust_prover_tools.commands import CommandSpec

_LOGGER = logging.getLogger(__name__)

__all__ = (
    "QualifiedKaniCommand",
    "exec_kani",
    "qualify_kani_command",
    "qualify_kani_installation",
)


def _observe_stage[T](
    stage: str,
    operation: cabc.Callable[[], T],
    *,
    release: str,
    status_of: cabc.Callable[[T], int] | None = None,
) -> T:
    """Run `operation` under one bounded stage event.

    `release` must be the version of the profile the caller has selected. A
    stage that runs before selection reports ``unselected`` so a failed
    selection never claims an unidentified release.
    """
    event = StageEvent(
        stage=stage,
        release=release,
        status_of=typ.cast("cabc.Callable[[object], int] | None", status_of),
    )
    return _emit_stage(event, _LOGGER, operation)


def _prepare_installation(
    options: KaniExecOptions,
    environment: cabc.Mapping[str, str],
) -> tuple[CommandSpec, Path]:
    """Build a validated command and freeze its child environment."""
    return kani_release.prepare_kani_installation(options, environment)


@dc.dataclass(frozen=True, slots=True)
class QualifiedKaniCommand:
    """A Kani installation whose environment and identities were checked once.

    Attributes
    ----------
    spec : CommandSpec
        Fully composed specification including the literal arguments supplied
        at qualification time.
    base_argv : tuple[str, ...]
        Driver and subcommand, without any verifier arguments.
    arguments : tuple[str, ...]
        Literal arguments supplied at qualification time.
    installation : Path
        Validated release root.
    chain : tuple[str, ...]
        Admission wrapper chain the identity probes used.
    release : str
        Version of the profile selected from the installation metadata.
    """

    spec: CommandSpec
    base_argv: tuple[str, ...]
    arguments: tuple[str, ...]
    installation: Path
    chain: tuple[str, ...]
    release: str

    def command(self, arguments: cabc.Sequence[str]) -> CommandSpec:
        """Return one invocation derived from this qualified base.

        Parameters
        ----------
        arguments : Sequence[str]
            Complete verifier argument vector for one harness.

        Returns
        -------
        CommandSpec
            The derived specification, preserving cwd, environment, and every
            other base property without rebuilding them.
        """
        return dc.replace(self.spec, argv=(*self.base_argv, *arguments))


def qualify_kani_command(
    options: KaniExecOptions, environment: cabc.Mapping[str, str]
) -> QualifiedKaniCommand:
    """Validate one release installation and probe its identities once.

    Parameters
    ----------
    options : KaniExecOptions
        Explicit release installation, proof cwd, and literal arguments.
    environment : Mapping[str, str]
        Injected inherited environment, including admission wrappers.

    Returns
    -------
    QualifiedKaniCommand
        A base whose environment and identities have been checked once.

    Raises
    ------
    ProverToolError
        The release identity or verification route could not be qualified.
    CommandFailedError
        An identity query failed before proof execution.
    """
    return _qualify(options, environment, validate_arguments=True)


def qualify_kani_installation(
    options: KaniExecOptions, environment: cabc.Mapping[str, str]
) -> QualifiedKaniCommand:
    """Validate a release installation for supervised per-harness execution.

    Unlike `qualify_kani_command`, the literal argument vector may be empty,
    because the supervisor supplies a composed selector for each harness and
    validates that composed vector before it runs. Installation, Cargo routing,
    environment, and identity contracts are identical.

    Parameters
    ----------
    options : KaniExecOptions
        Explicit release installation and proof cwd.
    environment : Mapping[str, str]
        Injected inherited environment, including admission wrappers.

    Returns
    -------
    QualifiedKaniCommand
        A base whose environment and identities have been checked once.

    Raises
    ------
    ProverToolError
        The release identity or verification route could not be qualified.
    """
    return _qualify(options, environment, validate_arguments=False)


def _qualify(
    options: KaniExecOptions,
    environment: cabc.Mapping[str, str],
    *,
    validate_arguments: bool,
) -> QualifiedKaniCommand:
    """Validate, probe, and return one qualified Kani base."""
    if validate_arguments:
        spec = _observe_stage(
            "validation",
            partial(prepare_kani_command, options, environment),
            release="unselected",
        )
        root = checked_resolve(options.installation)
    else:
        spec, root = _observe_stage(
            "validation",
            partial(_prepare_installation, options, environment),
            release="unselected",
        )
    profile = select_release_profile(root)
    chain = admission_chain(environment)
    for stage, relative in (
        ("rustc_identity", "toolchain/bin/rustc"),
        ("compiler_identity", "bin/kani-compiler"),
    ):
        _observe_stage(
            stage,
            partial(
                _checked_identity,
                spec,
                (*chain, str(root / relative), "--version"),
                profile.rustc_identity,
            ),
            release=profile.version,
        )
    _observe_stage(
        "verifier_identity",
        partial(_checked_verifier, spec, profile),
        release=profile.version,
    )
    return QualifiedKaniCommand(
        spec=spec,
        base_argv=(spec.argv[0], "kani"),
        arguments=options.arguments,
        installation=root,
        chain=chain,
        release=profile.version,
    )


def _checked_identity(spec: CommandSpec, argv: tuple[str, ...], expected: str) -> None:
    """Query a selected tool without masking nonzero status or identity drift."""
    # Derive the probe from the qualified base so cwd, environment, and the
    # environment mode are exactly those the proof command will use.
    result = kani_release.run_command(dc.replace(spec, argv=argv))
    if result.exit_code != 0:
        raise CommandFailedError(argv[0], result.exit_code, result.stderr)
    if result.stdout.strip() != expected:
        msg = (
            "Kani selected binary identity does not match the qualified "
            "release metadata"
        )
        raise ProverToolError(msg)


def _checked_verifier(spec: CommandSpec, profile: KaniReleaseProfile) -> None:
    """Accept only the qualified stable driver's complete version response."""
    version = kani_release.run_command(
        dc.replace(spec, argv=(spec.argv[0], "kani", "--version"))
    )
    if version.exit_code != 0:
        raise CommandFailedError(spec.argv[0], version.exit_code, version.stderr)
    if (version.stdout + version.stderr).strip() not in profile.verifier_identities:
        msg = (
            "Kani selected verifier identity is outside the qualified "
            f"{profile.version} release"
        )
        raise ProverToolError(msg)


def exec_kani(options: KaniExecOptions, environment: cabc.Mapping[str, str]) -> int:
    """Validate identities and stream a legacy release invocation through Cuprum.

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
    qualified = qualify_kani_command(options, environment)
    return _observe_stage(
        "proof",
        partial(kani_release.run_command, dc.replace(qualified.spec, echo=True)),
        release=qualified.release,
        status_of=lambda result: result.exit_code,
    ).exit_code
