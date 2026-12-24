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
        """Classify one raw manager result while preserving unknown values.

        Parameters
        ----------
        value : str or None
            Raw systemd result property, or None when it was not observed.

        Returns
        -------
        ManagerResult
            UNKNOWN for None, SUCCESS for ``"success"``, OOM for
            ``"oom-kill"``, and OTHER for every other string.
        """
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
        """Record a request and the first attributable stop cause.

        Parameters
        ----------
        request : Request or None
            Reporter request observed during this monitor turn.
        runtime : bool
            Whether the finite runtime expired.
        oom : bool
            Whether the manager reported an out-of-memory kill.

        Returns
        -------
        Stops
            Updated request and first cause, preserving earlier observations.
        """
        event = Cause(request) if request is not None else None
        if runtime:
            event = Cause.RUNTIME
        elif oom:
            event = Cause.OOM
        return Stops(self.request or request, self.cause or event)


@dc.dataclass(frozen=True, slots=True)
class Outcome:
    """Keep the caller's exit or signal independent of both terminal verdicts.

    Parameters
    ----------
    verifier : Verifier or None
        Classified proof verdict, or None when unavailable.
    manager : str or None
        Raw systemd result, or None when unobserved.
    status : int or None
        Caller exit or signal status, or None when unavailable.
    cleaned : bool
        Whether cleanup was confirmed. Required keyword argument.
    stops : Stops, optional
        Stop observations, defaulting to an empty Stops record.
    interrupted : bool, default False
        Whether the reporter was interrupted.
    setup_failed : bool, default False
        Whether attempt setup failed.
    evidence_failed : bool, default False
        Whether evidence collection or publication failed.
    """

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
        """Whether every required proof and cleanup observation passed.

        Returns
        -------
        bool
            True when verifier, manager, launcher and cleanup evidence agree.
        """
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
        """Whether manager, launcher or evidence collection is incomplete.

        Returns
        -------
        bool
            True when a required infrastructure observation is missing or failed.
        """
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
        """The highest-priority outcome classification, when one exists.

        Returns
        -------
        Primary or None
            Primary failure cause, or None when the outcome passed.
        """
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


class Action(enum.StrEnum):
    """Closed set of effects the lifecycle policy may request."""

    SUBMIT = "submit"
    ABORT = "abort"
    ACQUIRE = "acquire"
    CLEAN = "clean"
    WAIT = "wait"
    STOP = "stop"
    RESET = "reset"
    RETAIN = "retain"
    RELEASE = "release"


@dc.dataclass(frozen=True, kw_only=True)
class Progress:
    """Emit lifecycle actions from receipt knowledge and one observed event.

    Parameters
    ----------
    submitted : bool, default False
        Whether launch intent allows for a submitted scope.
    known : bool, default False
        Whether the receipt identifies a particular invocation.
    diagnostic : bool, default False
        Whether to retain failed state until evidence is published.
    """

    submitted: bool = False
    known: bool = False
    diagnostic: bool = False

    def launch(self, *, published: bool) -> Action:
        """Choose whether launch may follow durable intent publication.

        Parameters
        ----------
        published : bool
            Whether the pre-launch receipt was durably written.

        Returns
        -------
        Action
            ``Action.SUBMIT`` when scheduling is authorized, otherwise ``Action.ABORT``.
        """
        return Action.SUBMIT if self.submitted and published else Action.ABORT

    def reconcile(self) -> Action:
        """Choose whether reconciliation must acquire the manager unit.

        Returns
        -------
        Action
            ``Action.ACQUIRE`` for a submitted attempt, otherwise ``Action.CLEAN``.
        """
        return Action.ACQUIRE if self.submitted else Action.CLEAN

    def absent(self) -> Action:
        """Choose whether absence is final or submission may still be late.

        Returns
        -------
        Action
            ``Action.CLEAN`` after a known incarnation, otherwise ``Action.WAIT``.
        """
        return Action.CLEAN if self.known else Action.WAIT

    @staticmethod
    def active(*, stopping: bool, requested: bool) -> Action:
        """Choose whether to issue the first stop for an active unit.

        Parameters
        ----------
        stopping : bool
            Whether cleanup or cancellation requests a stop.
        requested : bool
            Whether a stop has already been requested.

        Returns
        -------
        Action
            ``Action.STOP`` for a first requested stop, otherwise ``Action.WAIT``.
        """
        return Action.STOP if stopping and not requested else Action.WAIT

    def terminal(self, *, failed: bool, published: bool) -> Action:
        """Choose whether to reset a published diagnostic failure.

        Parameters
        ----------
        failed : bool
            Whether the manager reports a failed unit.
        published : bool
            Whether terminal evidence is durable.

        Returns
        -------
        Action
            ``Action.RESET``, ``Action.RETAIN`` or ``Action.RELEASE`` based on evidence.
        """
        if self.diagnostic and failed:
            return Action.RESET if published else Action.RETAIN
        return Action.RELEASE
