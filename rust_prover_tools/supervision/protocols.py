"""The seams that make supervised execution testable without a live prover.

Every dependency the runner cannot control — time, process launch, resource
inspection, signal delivery, evidence destinations — is a protocol here. The
production implementations are small; the test doubles are smaller still, and
neither the runner nor an adapter needs to know which it received.

The launcher seam the runner accepts is `HarnessLauncher`: its `start` returns a
live `RunningHarnessHandle`, which the supervisor awaits, samples, and stops
through `stop` and `settle`. That handle is not an inconvenience to avoid; it is
the interface `ExecutionEnvironment.launcher` and `AttemptSupervisor.launcher`
require, because the supervisor must read `done` and `group_id` while the child
runs. An implementation of the finished-outcome shape cannot be injected there.

`Launcher` and `Stopper` describe that finished-outcome alternative. Nothing in
this package accepts them, so they are retained only as a record of the shape a
future synchronous boundary could expose, not as an injection point. Implement
`HarnessLauncher` to supply a launcher to the runner.
"""

from __future__ import annotations

import typing as typ

if typ.TYPE_CHECKING:
    import asyncio
    import collections.abc as cabc
    import datetime as dt
    from pathlib import Path

    from rust_prover_tools.supervision.attempt_evidence import AttemptEvidence
    from rust_prover_tools.supervision.launcher import LaunchCommand
    from rust_prover_tools.supervision.models import (
        CgroupMembership,
        CgroupMemory,
        HarnessSpec,
        LaunchResult,
        OutputLine,
        ResourceSample,
        StopReason,
    )
    from rust_prover_tools.supervision.results import (
        HarnessClassification,
        RunReport,
    )

__all__ = (
    "CancellationProbe",
    "CgroupReader",
    "Clock",
    "EvidenceSink",
    "HarnessAdapter",
    "HarnessLauncher",
    "InterruptSource",
    "Launcher",
    "LineConsumer",
    "LineObserver",
    "ObservationT",
    "ObservationT_co",
    "ReportWriter",
    "ResourceProbe",
    "RunningHarnessHandle",
    "Sleeper",
    "Stopper",
)

#: The finished observation one adapter classifies.
ObservationT = typ.TypeVar("ObservationT")

#: The observation type an observer produces, used where only the return matters.
ObservationT_co = typ.TypeVar("ObservationT_co", covariant=True)


class Clock(typ.Protocol):
    """The wall-clock and monotonic sources a run reads."""

    def now(self) -> dt.datetime:
        """Return the current timezone-aware UTC time."""
        ...

    def monotonic(self) -> float:
        """Return a monotonic second count, for durations only."""
        ...


class Sleeper(typ.Protocol):
    """The pause a monitor loop makes between checks."""

    async def sleep(self, seconds: float) -> None:
        """Wait for `seconds`, or return early when the run is stopping."""
        ...


class LineObserver(typ.Protocol[ObservationT_co]):
    """A per-attempt observer that accumulates prover evidence as it streams."""

    @property
    def last_progress(self) -> str | None:
        """Last recognised prover progress line, or `None` before one is seen."""
        ...

    def observe(self, line: OutputLine) -> None:
        """Consume one decoded child output line."""
        ...

    def finish(self) -> ObservationT_co:
        """Return the immutable observation of everything the attempt showed."""
        ...

    def close(self) -> None:
        """Release any resource the observer holds, tolerating a repeat."""
        ...


class HarnessAdapter(typ.Protocol[ObservationT]):
    """A prover adapter: live observation plus outcome classification."""

    def observer(self, spec: HarnessSpec) -> LineObserver[ObservationT]:
        """Return a fresh observer for one attempt of `spec`."""
        ...

    def classify(
        self,
        evidence: AttemptEvidence,
        observation: ObservationT,
    ) -> HarnessClassification:
        """Classify one settled attempt from its evidence and observation."""
        ...


class LineConsumer(typ.Protocol):
    """A destination for one decoded child output line."""

    def __call__(self, spec: HarnessSpec, line: object) -> None:
        """Consume one `OutputLine` for `spec`."""
        ...


class RunningHarnessHandle(typ.Protocol):
    """The supervisor's view of one running child."""

    @property
    def done(self) -> bool:
        """Whether the child has finished, whether normally or after a stop."""
        ...

    @property
    def group_id(self) -> int | None:
        """The child's process-group ID, when the run has reported one."""
        ...

    @property
    def stop_reason(self) -> StopReason | None:
        """The stop the supervisor requested, if any."""
        ...

    def stop(self, reason: StopReason) -> None:
        """Request a stop for `reason`, keeping the first request."""
        ...

    async def wait(self) -> LaunchResult:
        """Wait for the child to finish and return its termination evidence."""
        ...

    async def settle(self) -> LaunchResult:
        """Join the child after a stop, whatever ended it."""
        ...

    @property
    def settled_status(self) -> LaunchResult:
        """The status the group settled with, ignoring any recorder failure."""
        ...


class HarnessLauncher(typ.Protocol):
    """Starts one harness invocation and returns a handle to it.

    The supervisor calls `start` from its coroutine, awaits the handle's
    `wait`, reads `done` and `group_id` while it runs, and calls `stop` with
    the first stop reason. An implementation must launch the child in its own
    process group, forward one bounded `OutputLine` per decoded line, and
    settle the group when the handle's task is cancelled.
    """

    def start(
        self,
        spec: HarnessSpec,
        build: cabc.Callable[[HarnessSpec], LaunchCommand],
        on_line: cabc.Callable[[object], None],
    ) -> RunningHarnessHandle:
        """Start one invocation and return its running handle.

        Parameters
        ----------
        spec : HarnessSpec
            Identity the invocation belongs to.
        build : cabc.Callable[[HarnessSpec], LaunchCommand]
            Composes the argv, cwd, and environment for `spec`.
        on_line : cabc.Callable[[object], None]
            Receives one bounded `OutputLine` per decoded line, in order.

        Returns
        -------
        RunningHarnessHandle
            The active child. `stop` delivers the first stop request; `wait`
            returns the termination evidence after the group has settled.
        """
        ...


class Launcher(typ.Protocol):
    """An unused finished-outcome alternative to `HarnessLauncher`.

    The runner does not accept this shape. Implement `HarnessLauncher` instead;
    this protocol only records the outcome-returning interface.
    """

    async def run(
        self,
        spec: HarnessSpec,
        on_line: cabc.Callable[[object], None],
        stop: Stopper,
    ) -> LaunchResult:
        """Run one invocation to completion or to a requested stop.

        Parameters
        ----------
        spec : HarnessSpec
            Identity and attempt to run.
        on_line : cabc.Callable[[object], None]
            Receives one `OutputLine` per decoded child line, in arrival
            order. It is called synchronously from the drain loop, so it must
            not block.
        stop : Stopper
            Handle the supervisor uses to stop the child, and to learn whether
            a stop was requested before the child exited.

        Returns
        -------
        LaunchResult
            The child's status, or the launch failure.
        """
        ...


class Stopper(typ.Protocol):
    """The stop handle the unused `Launcher` protocol takes.

    `HarnessLauncher` needs no equivalent: its `start` returns a live handle
    whose `stop` and `settle` carry the same information.
    """

    @property
    def requested(self) -> StopReason | None:
        """The stop the supervisor has requested, if any."""
        ...

    def request(self, reason: StopReason) -> None:
        """Request a stop for `reason`, recording the first request only."""
        ...

    async def stopped(self) -> None:
        """Wait until the child has been stopped and reaped."""
        ...


class ResourceProbe(typ.Protocol):
    """Reads the process-group and host memory values for one sample."""

    def sample(
        self,
        spec: HarnessSpec,
        *,
        group_id: int | None,
        started_at: dt.datetime,
        started_monotonic: float,
    ) -> ResourceSample:
        """Return one resource sample for a running invocation.

        Parameters
        ----------
        spec : HarnessSpec
            Identity the sample belongs to.
        group_id : int | None
            Owned process-group ID, or `None` when the launcher reported none.
        started_at : datetime.datetime
            Wall-clock start of the invocation.
        started_monotonic : float
            Monotonic start of the invocation.

        Returns
        -------
        ResourceSample
            The measured values, with explained absences where a read failed.
        """
        ...


class CgroupReader(typ.Protocol):
    """Reads the shared cgroup evidence at the start and finish of a harness."""

    def discover(self) -> CgroupMembership:
        """Return the applicable cgroup v2 path, or the reason none was found."""
        ...

    def read(self, path: str | None) -> CgroupMemory:
        """Return one instant of the cgroup's memory files."""
        ...


class CancellationProbe(typ.Protocol):
    """Reports how many cancellations the running task has absorbed."""

    def cancelling(self) -> int:
        """Return the running task's cancellation count."""
        ...


class ReportWriter(typ.Protocol):
    """Publishes the final report and validates its destination."""

    def __call__(self, path: Path, report: RunReport) -> None:
        """Write `report` to `path`."""
        ...


class InterruptSource(typ.Protocol):
    """Reports whether a signal has asked the run to stop."""

    @property
    def signum(self) -> int | None:
        """The interrupting signal, or `None` while the run may continue."""
        ...

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """Bind the source to the run's event loop."""
        ...

    async def wait(self) -> None:
        """Wait until a signal asks the run to stop."""
        ...


class EvidenceSink(typ.Protocol):
    """A destination for versioned evidence records."""

    def write(self, record: dict[str, object]) -> None:
        """Write one record, flushed before returning."""
        ...

    def flush(self) -> None:
        """Flush everything written so far."""
        ...

    @property
    def offset(self) -> int:
        """The number of bytes written so far."""
        ...
