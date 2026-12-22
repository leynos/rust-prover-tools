"""Define immutable caller inputs, evidence and observer contracts.

Policy and decisions provide the values persisted by storage and lifecycle.
"""

from __future__ import annotations

import dataclasses as dc
import typing as typ
from types import MappingProxyType

from .decisions import Outcome, Stops

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from rust_prover_tools.supervision.launch_command import LaunchCommand
    from rust_prover_tools.supervision.models import OutputLine

    from .decisions import Request, Verifier
    from .policy import ScopePolicy


@dc.dataclass(frozen=True, slots=True)
class ScopeAttempt:
    """Identify a single invocation by run and ordinal, including repeated paths."""

    run: str
    ordinal: int
    command: LaunchCommand
    directory: Path
    diagnostic: bool = False

    def __post_init__(self) -> None:
        """Freeze caller-owned environment entries before asynchronous submission."""
        if not self.run or self.ordinal < 0:
            message = "invalid scope attempt identity"
            raise ValueError(message)
        if not self.command.argv or not self.command.argv[0]:
            message = "empty scope command"
            raise ValueError(message)
        env = self.command.env
        if env is not None:
            env = dc.replace(env, values=MappingProxyType(dict(env.values)))
            object.__setattr__(self, "command", dc.replace(self.command, env=env))


class Observer(typ.Protocol):
    """The caller owns the finished prover-specific observation."""

    def line(self, line: OutputLine) -> None:
        """Consume a bounded live line."""
        ...

    def finish(self) -> object:
        """Return the observation for classification."""
        ...


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ScopeEvidence:
    """Keep immutable observations even when publication or settlement fails."""

    run: str
    ordinal: int
    unit: str
    token: str
    policy: ScopePolicy
    diagnostic: bool
    capture: str
    started_us: int
    boot: str
    version: int = 1
    submitted: bool = False
    invocation: str | None = None
    status: int | None = None
    verifier: Verifier | None = None
    manager: str | None = None
    active_us: int | None = None
    inactive_us: int | None = None
    unit_memory_bytes: int | None = None
    stops: Stops = dc.field(default_factory=Stops)
    cleaned: bool = False
    interrupted: bool = False
    setup_failed: bool = False
    errors: tuple[str, ...] = ()
    journal: tuple[str, ...] = ()
    journal_state: str = "absent"
    escalated: bool = False

    def _observe(self, *, runtime: bool, killed: bool) -> ScopeEvidence:
        """Keep escalation independent of the first attributed stop cause."""
        return dc.replace(
            self,
            stops=self.stops.observe(runtime=runtime),
            escalated=self.escalated or killed,
        )

    @property
    def outcome(self) -> Outcome:
        """Apply the same decision table to live and recovered records."""
        return Outcome(
            self.verifier,
            self.manager,
            self.status,
            cleaned=self.cleaned,
            stops=self.stops,
            interrupted=self.interrupted,
            setup_failed=self.setup_failed,
            evidence_failed=bool(self.errors),
        )


type Classifier = cabc.Callable[[object, ScopeEvidence], Verifier | None]
type Cancellation = cabc.Callable[[], bool | Request]


class Callbacks(typ.TypedDict, total=False):
    """Optional keyword-only ports for a single invocation."""

    observer: Observer | None
    classify: Classifier | None
    cancellation: Cancellation | None
