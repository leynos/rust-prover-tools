"""Reconcile observations and emit pure lifecycle actions for the coordinator.

Keep first stop causes independent of launcher status and verifier outcomes.
"""

from __future__ import annotations

import dataclasses as dc
import enum


class ManagerResult(enum.StrEnum):
    """Classify adapter results without discarding the raw evidence."""

    SUCCESS = "success"
    OOM = "oom-kill"
    OTHER = "other"
    UNKNOWN = "unknown"

    @classmethod
    def from_raw(cls, value: str | None) -> ManagerResult:
        """Keep unfamiliar present results distinct from absent evidence."""
        if value is None:
            return cls.UNKNOWN
        return {"success": cls.SUCCESS, "oom-kill": cls.OOM}.get(value, cls.OTHER)


class Request(enum.StrEnum):
    """Stop requests originating in the reporter."""

    WATCHDOG = "watchdog"
    CANCEL = "cancel"
    EVIDENCE = "evidence"


class Cause(enum.StrEnum):
    """Positive observations that can explain a stop."""

    WATCHDOG = "watchdog"
    CANCEL = "cancel"
    EVIDENCE = "evidence"
    RUNTIME = "runtime"
    OOM = "oom-kill"


class Verifier(enum.StrEnum):
    """Explicit classifications supplied by a proof adapter."""

    PASS = enum.auto()
    FAIL = enum.auto()


class Primary(enum.StrEnum):
    """Primary diagnostic categories preserved across evidence failures."""

    WATCHDOG = "watchdog"
    CANCEL = "cancel"
    RUNTIME = "runtime"
    OOM = "oom-kill"
    VERIFIER = "verifier"
    INTERRUPTED = "interrupted"
    INFRASTRUCTURE = "infrastructure"


@dc.dataclass(frozen=True, slots=True)
class Stops:
    """Keep local intent separate from the first attributable cause."""

    request: Request | None = None
    cause: Cause | None = None

    def observe(
        self,
        request: Request | None = None,
        *,
        runtime: bool = False,
        oom: bool = False,
    ) -> Stops:
        """Record one monitor turn with confirmed runtime expiry first."""
        event = Cause(request) if request is not None else None
        if runtime:
            event = Cause.RUNTIME
        elif oom:
            event = Cause.OOM
        return Stops(self.request or request, self.cause or event)


@dc.dataclass(frozen=True, slots=True)
class Outcome:
    """Keep the caller's exit or signal independent of both terminal verdicts."""

    verifier: Verifier | None
    # Keep the raw systemd Result, including values introduced by newer managers.
    manager: str | None
    status: int | None
    _: dc.KW_ONLY
    cleaned: bool
    stops: Stops = Stops()
    interrupted: bool = False
    setup_failed: bool = False
    evidence_failed: bool = False

    @property
    def passed(self) -> bool:
        """Require positive agreement from every mandatory observation."""
        return all((
            self.verifier is Verifier.PASS,
            ManagerResult.from_raw(self.manager) is ManagerResult.SUCCESS,
            self.status == 0,
            self.cleaned,
            self.stops == Stops(),
            not self.interrupted,
            not self.setup_failed,
            not self.evidence_failed,
        ))

    @property
    def infrastructure_failure(self) -> bool:
        """Surface missing terminal evidence even alongside a proof failure."""
        unattributed = (
            ManagerResult.from_raw(self.manager) is not ManagerResult.SUCCESS
            and self.stops.cause is None
        )
        return any((
            self.primary is Primary.INFRASTRUCTURE,
            self.manager is None,
            self.status is None,
            not self.cleaned,
            self.setup_failed,
            self.evidence_failed,
            unattributed,
        ))

    @property
    def primary(self) -> Primary | None:
        """Preserve verifier failure ahead of secondary diagnostics."""
        if self.passed:
            return None
        if self.verifier is Verifier.FAIL:
            return Primary.VERIFIER
        if self.interrupted and self.stops.cause is None:
            return Primary.INTERRUPTED
        event = self.stops.cause or self.stops.request
        return (
            Primary.INFRASTRUCTURE
            if event == Cause.EVIDENCE
            else Primary(event or Primary.INFRASTRUCTURE)
        )


@dc.dataclass(frozen=True, kw_only=True)
class Progress:
    """Emit lifecycle actions from receipt knowledge and one observed event."""

    submitted: bool = False
    known: bool = False
    diagnostic: bool = False

    def launch(self, *, published: bool) -> str:
        """Permit scheduling only after successful intent publication."""
        return "submit" if self.submitted and published else "abort"

    def reconcile(self) -> str:
        """Require a fresh hold for every potentially submitted attempt."""
        return "acquire" if self.submitted else "clean"

    def absent(self) -> str:
        """Before the first confirmed incarnation creation may still be late."""
        return "clean" if self.known else "wait"

    @staticmethod
    def active(*, stopping: bool, requested: bool) -> str:
        """Only emit a first stop in a held active phase."""
        return "stop" if stopping and not requested else "wait"

    def terminal(self, *, failed: bool, published: bool) -> str:
        """Preserve diagnostic failure until its evidence is durable."""
        if self.diagnostic and failed:
            return "reset" if published else "retain"
        return "release"
