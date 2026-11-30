"""Supervise one harness attempt: stream, sample, watch, and stop.

One attempt is a launcher task and one monitor loop. The monitor owns every
decision, which is what keeps the first stop reason first: it samples on its
own interval, heartbeats on its own interval, checks the deadline and the host
memory floor, and stops the child for the first reason that applies. Later
ticks see that a stop is already recorded and do nothing.

Output is observed, not captured. Each line is timestamped, bounded, forwarded
to the evidence sinks, kept as the attempt's last output, and offered to the
adapter's progress reader. Nothing retains the log.

The attempt never decides what its result *means*; it returns the termination
and resource evidence, and the adapter classifies it.
"""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ

from rust_prover_tools.supervision.attempt_cgroup import (
    finish_cgroup,
    start_cgroup,
)
from rust_prover_tools.supervision.attempt_evidence import (
    AttemptEvidence,
    AttemptSettlement,
)
from rust_prover_tools.supervision.attempt_monitor import AttemptMonitor
from rust_prover_tools.supervision.attempt_state import (
    cancellation_pending,
    elapsed_since,
    join_reporting_cancellation,
    raise_after_cleanup,
    resolved_reason,
    settle_retaining_error,
    stopped_result,
    waiter_failed,
)
from rust_prover_tools.supervision.clock import TaskCancellations
from rust_prover_tools.supervision.events import output_record
from rust_prover_tools.supervision.models import (
    CgroupObservation,
    HarnessSpec,
    LaunchResult,
    OutputLine,
    ResourceSample,
    StopReason,
)

if typ.TYPE_CHECKING:
    import datetime as dt

    from rust_prover_tools.supervision.config import SupervisionConfig
    from rust_prover_tools.supervision.launcher import (
        CommandBuilder,
        RunningHarness,
    )
    from rust_prover_tools.supervision.protocols import (
        CancellationProbe,
        CgroupReader,
        Clock,
        HarnessAdapter,
        HarnessLauncher,
        InterruptSource,
        LineObserver,
        ResourceProbe,
        RunningHarnessHandle,
        Sleeper,
    )
    from rust_prover_tools.supervision.results import HarnessClassification
    from rust_prover_tools.supervision.sinks import Diagnostics

__all__ = ("AttemptSupervisor",)


@dc.dataclass(slots=True)
class AttemptSupervisor:
    """Run and watch one harness invocation.

    Attributes
    ----------
    spec : HarnessSpec
        Identity to run.
    config : SupervisionConfig
        Per-harness policy.
    clock : Clock
        Time source.
    launcher : HarnessLauncher
        Process boundary. Any object with ``start`` returning a
        `RunningHarness` shape works, including the production Cuprum launcher
        and a scripted double.
    probe : ResourceProbe
        Resource sampler.
    cgroup : CgroupReader
        Shared cgroup evidence reader.
    diagnostics : Diagnostics
        Live evidence destinations.
    run_id : str
        Owning run identifier.
    build : CommandBuilder
        Composes the argv and environment for the identity.
    adapter : HarnessAdapter
        Prover adapter supplying the observer and the classifier.
    sleeper : Sleeper
        Pause between monitor ticks.
    interrupts : InterruptSource | None
        Signal source, when the caller installs one.
    cancellations : CancellationProbe
        Reader for the running task's cancellation count.
    """

    spec: HarnessSpec
    config: SupervisionConfig
    clock: Clock
    launcher: HarnessLauncher
    probe: ResourceProbe
    cgroup: CgroupReader
    diagnostics: Diagnostics
    run_id: str
    build: CommandBuilder
    adapter: HarnessAdapter
    sleeper: Sleeper
    interrupts: InterruptSource | None = None
    cancellations: CancellationProbe = dc.field(
        default_factory=lambda: typ.cast("CancellationProbe", TaskCancellations())
    )
    _samples: list[ResourceSample] = dc.field(default_factory=list)
    _last_output: str | None = None
    _last_output_elapsed: float | None = None
    _started_monotonic: float | None = None
    _stop_reason: StopReason | None = None
    _stop_detail: str = ""
    _observer: LineObserver | None = None
    _interrupted: tuple[AttemptEvidence, HarnessClassification] | None = None
    _completed: tuple[AttemptEvidence, HarnessClassification] | None = None
    _settled: LaunchResult | None = None

    async def run(self) -> tuple[AttemptEvidence, HarnessClassification]:
        """Run the attempt, returning its evidence and classification.

        The attempt owns the child until it has settled. A monitor failure, a
        stop, or a cancellation of this coroutine all leave through the same
        cleanup: stop and join the owned child before reporting or re-raising,
        releasing the observer whatever ended the attempt.
        """
        started_at = self.clock.now()
        started_monotonic = self.clock.monotonic()
        # Output arrival uses the monitor's clock origin, not the launcher's.
        self._started_monotonic = started_monotonic
        self._observer = self.adapter.observer(self.spec)
        failure: BaseException | None = None
        try:
            cgroup_start = start_cgroup(self.cgroup)
            running = typ.cast(
                "RunningHarness",
                self.launcher.start(self.spec, self.build, self._on_line),
            )
            try:
                result = await self._drive(running, started_at, started_monotonic)
            except BaseException as error:
                # The child has already been stopped and joined by `_drive`.
                # Record the original failure first: reporting the interrupted
                # attempt may itself fail, and that must not replace the
                # reason the attempt ended.
                failure = error
                try:
                    evidence = self._evidence(
                        stopped_result(self._settled),
                        started_at,
                        started_monotonic,
                        cgroup_start,
                    )
                    self._interrupted = (evidence, self._classify(evidence))
                except Exception as secondary:  # ruff: ignore[blind-except] - noted
                    error.add_note(
                        f"reporting the interrupted attempt also failed: {secondary}"
                    )
                raise
            evidence = self._evidence(
                result, started_at, started_monotonic, cgroup_start
            )
            # Keep the completed pair before the observer is released: a
            # cleanup failure must not erase evidence the attempt produced.
            self._completed = (evidence, self._classify(evidence))
            return self._completed
        finally:
            # `classify` no longer owns the spool, so the boundary that opened
            # the observer releases it. `failure` is the exception escaping
            # `run`, if any, so cleanup never has to infer it.
            self._release_observer(failure)

    def _classify(self, evidence: AttemptEvidence) -> HarnessClassification:
        """Finish the observer and classify the attempt from its observation."""
        observation = typ.cast("LineObserver[typ.Any]", self._observer).finish()
        return self.adapter.classify(evidence, observation)

    def _release_observer(self, failure: BaseException | None) -> None:
        """Close the observer, preserving any failure already unwinding.

        A close failure while a cancellation or monitor fault is propagating
        is attached to `failure` as a note rather than raised, so the original
        failure remains the one the caller sees. On an otherwise successful
        attempt the same failure propagates: losing the evidence file is a
        real error, not a benign cleanup detail.
        """
        if self._observer is None:
            return
        try:
            self._observer.close()
        except Exception as error:
            if failure is None:
                raise
            failure.add_note(f"closing the verifier log spool also failed: {error}")

    @property
    def attempt(self) -> tuple[AttemptEvidence, HarnessClassification] | None:
        """The attempt's evidence and classification, however it ended.

        A completed pair is recorded before the observer is released, so a
        cleanup failure cannot erase it; an interrupted pair is recorded
        before the original failure is re-raised.

        Returns
        -------
        tuple[AttemptEvidence, HarnessClassification] | None
            The pair to record, or `None` when no attempt produced evidence.
        """
        if self._completed is not None:
            return self._completed
        return self._interrupted

    @property
    def interrupted(self) -> tuple[AttemptEvidence, HarnessClassification] | None:
        """The evidence of an attempt a cancellation stopped, when one exists.

        Returns
        -------
        tuple[AttemptEvidence, HarnessClassification] | None
            The stopped attempt's evidence and its classification, or `None`
            when the attempt did not end in cancellation.
        """
        return self._interrupted

    async def _drive(  # ruff: ignore[complex-structure] - the waiter guard is one branch
        self,
        running: RunningHarnessHandle,
        started_at: dt.datetime,
        started_monotonic: float,
    ) -> LaunchResult:
        """Drive the monitor and join the child before returning or raising."""
        waiter = asyncio.get_running_loop().create_task(running.wait())
        monitor = asyncio.get_running_loop().create_task(
            self._monitor(running, started_at, started_monotonic)
        )
        failure: BaseException | None = None
        waiter_error: BaseException | None = None
        result: LaunchResult | None = None
        cancelled = False
        baseline = self.cancellations.cancelling()
        settlement_error: BaseException | None = None
        try:
            try:
                await asyncio.wait(
                    {waiter, monitor}, return_when=asyncio.FIRST_COMPLETED
                )
            except asyncio.CancelledError:
                # Cancelling this task ends the initial wait as a settled
                # child would; still inspect the monitor for a saved fault.
                cancelled = True
            if monitor.done():
                # The monitor owns every stop decision, so once it has failed
                # nothing else will stop the child. Stop it here, then join it
                # below before the failure is surfaced.
                failure = monitor.exception()
                if failure is not None:
                    self._request_stop(running, "the supervisor monitor failed")
            if not cancelled:
                try:
                    result = await waiter
                except asyncio.CancelledError:
                    # A cancelled waiter is still this attempt's interruption.
                    cancelled = True
                except BaseException as error:  # ruff: ignore[blind-except] - retained
                    # The failure is raised after cleanup, not swallowed.
                    waiter_error = error
        finally:
            monitor.cancel()
            # Failures are re-raised after settlement, never from a join, so
            # cleanup cannot lose the child's evidence; cancellations are kept.
            cancelled = await join_reporting_cancellation(monitor) or cancelled
            # A fault landing during cleanup is still reported as primary.
            if failure is None and waiter_failed(monitor):
                failure = monitor.exception()
                self._request_stop(running, "the supervisor monitor failed")
            # A launcher that raised stopped the child from inside because
            # its callback failed; record that as the supervisor's own stop.
            if waiter_failed(waiter):
                self._request_stop(running, "the supervisor stopped the run")
            if not running.done and running.stop_reason is None:
                self._request_stop(running, "the supervisor stopped the run")
            joined, settlement_error = await settle_retaining_error(running)
            self._settled = joined
            waiter.cancel()
            cancelled = await join_reporting_cancellation(waiter) or cancelled
        raise_after_cleanup(failure, settlement_error, waiter_error)
        pending = cancellation_pending(
            recorded=cancelled,
            baseline=baseline,
            current_count=self.cancellations.cancelling(),
        )
        if pending:
            # The caller stopped the attempt, so it is interrupted even when
            # the child happened to settle first.
            self._request_stop(running, "the supervisor stopped the run")
            raise asyncio.CancelledError
        return joined if result is None else result

    def _on_line(self, line: object) -> None:
        """Forward one decoded line to the sinks and remember it."""
        typed = typ.cast("OutputLine", line)
        self._last_output = typed.text
        self._last_output_elapsed = elapsed_since(
            self._started_monotonic, self.clock.monotonic()
        )
        if self._observer is not None:
            self._observer.observe(typed)
        self.diagnostics.emit(
            output_record(run_id=self.run_id, spec=self.spec, line=typed)
        )

    def _request_stop(self, running: RunningHarnessHandle, detail: str) -> None:
        """Record the first stop reason and request it from the launcher.

        A stop the supervisor initiates itself, because its monitor failed or
        its caller cancelled it, is still an interruption of the child. Setting
        the reason here keeps the reported result `interrupted` instead of
        letting the launcher's cancellation look like an ordinary exit.
        """
        if self._stop_reason is None:
            self._stop_reason = StopReason.INTERRUPTED
            self._stop_detail = detail
        running.stop(StopReason.INTERRUPTED)

    async def _monitor(
        self,
        running: RunningHarnessHandle,
        started_at: dt.datetime,
        started_monotonic: float,
    ) -> None:
        """Run the attempt monitor until the child ends or a limit stops it."""
        monitor = self._monitor_for()
        try:
            await monitor.run(running, started_at, started_monotonic)
        finally:
            # Samples and a decided stop are evidence even when the monitor
            # was cancelled or raised, so they are copied whatever ended it.
            self._samples = monitor.samples
            if monitor.stop_reason is not None and self._stop_reason is None:
                self._stop_reason = monitor.stop_reason
                self._stop_detail = monitor.stop_detail

    def _monitor_for(self) -> AttemptMonitor:
        """Build the monitor for this attempt."""
        return AttemptMonitor(
            spec=self.spec,
            config=self.config,
            clock=self.clock,
            probe=self.probe,
            sleeper=self.sleeper,
            diagnostics=self.diagnostics,
            run_id=self.run_id,
            interrupts=self.interrupts,
            observer=lambda: self._observer,
            last_output_elapsed=lambda: self._last_output_elapsed,
        )

    def _evidence(
        self,
        result: LaunchResult,
        started_at: dt.datetime,
        started_monotonic: float,
        cgroup_start: CgroupObservation,
    ) -> AttemptEvidence:
        """Assemble the attempt's termination and resource evidence."""
        return AttemptSettlement(
            spec=self.spec,
            stop_reason=resolved_reason(self._stop_reason, result),
            result=result,
            started_at=started_at,
            finished_at=self.clock.now(),
            duration=max(0.0, self.clock.monotonic() - started_monotonic),
            samples=tuple(self._samples),
            cgroup=finish_cgroup(self.cgroup, cgroup_start),
            last_output=self._last_output,
            stop_detail=self._stop_detail,
        ).to_evidence()
