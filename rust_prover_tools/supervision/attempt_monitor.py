"""Drive one attempt's monitor loop: sampling, heartbeats, and limits.

The monitor owns every stop decision the supervisor makes on its own: the
deadline, the host-memory watchdog, and an installed interrupt source. It keeps
its own accumulated state so the attempt loop only has to join it and read the
outcome, which is what lets a cancelled or faulted run still report the samples
and the stop the monitor had already decided.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses as dc
import typing as typ

from rust_prover_tools.supervision.attempt_state import idle_seconds
from rust_prover_tools.supervision.events import (
    heartbeat_record,
    sample_record,
)
from rust_prover_tools.supervision.models import (
    ResourceSample,
    StopReason,
)
from rust_prover_tools.supervision.watchdog import (
    deadline_verdict,
    first_stop,
    watchdog_verdict,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt

    from rust_prover_tools.supervision.config import SupervisionConfig
    from rust_prover_tools.supervision.models import HarnessSpec
    from rust_prover_tools.supervision.protocols import (
        Clock,
        InterruptSource,
        LineObserver,
        ResourceProbe,
        RunningHarnessHandle,
        Sleeper,
    )
    from rust_prover_tools.supervision.sinks import Diagnostics

__all__ = ("AttemptMonitor",)


@dc.dataclass(slots=True)
class AttemptMonitor:
    """Watch one running child until it ends or a limit stops it.

    Attributes
    ----------
    spec : HarnessSpec
        Identity being supervised.
    config : SupervisionConfig
        Per-harness policy supplying the deadline and the watchdog floor.
    clock : Clock
        Monotonic source for elapsed time.
    probe : ResourceProbe
        Resource sampler.
    sleeper : Sleeper
        Pause between monitor ticks.
    diagnostics : Diagnostics
        Live evidence destinations.
    run_id : str
        Owning run identifier.
    interrupts : InterruptSource | None
        Signal source, when the caller installs one.
    observer : cabc.Callable[[], LineObserver | None]
        Returns the attempt's live observer, or `None` before one exists.
    last_output_elapsed : cabc.Callable[[], float | None]
        Returns when the last output line arrived, for idle accounting.
    samples : list[ResourceSample]
        Samples taken so far, in order.
    stop_reason : StopReason | None
        The stop this monitor decided, if any.
    stop_detail : str
        Bounded explanation of that stop.
    """

    spec: HarnessSpec
    config: SupervisionConfig
    clock: Clock
    probe: ResourceProbe
    sleeper: Sleeper
    diagnostics: Diagnostics
    run_id: str
    interrupts: InterruptSource | None
    observer: cabc.Callable[[], LineObserver | None]
    last_output_elapsed: cabc.Callable[[], float | None]
    samples: list[ResourceSample] = dc.field(default_factory=list)
    stop_reason: StopReason | None = None
    stop_detail: str = ""
    _next_sample: float = 0.0
    _next_heartbeat: float = 0.0

    async def run(
        self,
        running: RunningHarnessHandle,
        started_at: dt.datetime,
        started_monotonic: float,
    ) -> None:
        """Sample and heartbeat until the child ends or a limit stops it."""
        self._next_sample = self.config.sample_interval_seconds
        self._next_heartbeat = self.config.heartbeat_interval_seconds
        done = asyncio.get_running_loop().create_task(running.wait())
        interrupt = (
            None
            if self.interrupts is None
            else asyncio.get_running_loop().create_task(self.interrupts.wait())
        )
        # Track this monitor's own failure rather than asking `sys.exception()`:
        # the interpreter's exception state can still name an exception the
        # embedding caller is handling, and attaching a cleanup failure to that
        # unrelated exception would hide it.
        failure: BaseException | None = None
        try:
            while not done.done():
                elapsed = max(0.0, self.clock.monotonic() - started_monotonic)
                remaining = min(
                    self._next_sample - elapsed,
                    self._next_heartbeat - elapsed,
                    self.config.timeout_seconds - elapsed,
                )
                sleep = asyncio.get_running_loop().create_task(
                    self.sleeper.sleep(max(0.0, remaining))
                )
                waiters = (
                    {done, sleep} if interrupt is None else {done, sleep, interrupt}
                )
                try:
                    await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    sleep.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await sleep
                if done.done():
                    return
                if interrupt is not None and interrupt.done():
                    self._record_interruption(running)
                    return
                if self._tick(running, started_at, started_monotonic):
                    return
        except BaseException as error:
            failure = error
            raise
        finally:
            done.cancel()
            # A cancellation is the supervisor ending an attempt it owns, not
            # a fault of this monitor. A cleaner failure must therefore be
            # raised rather than noted on it: otherwise the cancelled monitor
            # looks clean, the attempt reports the child's result as a success,
            # and the failure disappears. With no cleaner failure the
            # cancellation simply continues.
            primary = None if isinstance(failure, asyncio.CancelledError) else failure
            await _join_cleanup(done, interrupt, primary)

    def _record_interruption(self, running: RunningHarnessHandle) -> None:
        """Record and deliver an interruption stop."""
        self.stop_reason = StopReason.INTERRUPTED
        self.stop_detail = "a signal interrupted the harness"
        running.stop(StopReason.INTERRUPTED)

    def _tick(
        self,
        running: RunningHarnessHandle,
        started_at: dt.datetime,
        started_monotonic: float,
    ) -> bool:
        """Take one sample, emit what is due, and apply the limits.

        Returns
        -------
        bool
            `True` when a stop was requested.
        """
        if running.done:
            return False
        elapsed = max(0.0, self.clock.monotonic() - started_monotonic)
        due = elapsed >= self._next_sample
        sample_taken = due or not self.samples
        if sample_taken:
            # A heartbeat can arrive before the first sampling deadline, and it
            # still needs a measurement. That baseline sample does not consume
            # a sample interval or emit a sample record; every intervening
            # heartbeat reuses the latest measurement, so a heartbeat faster
            # than the sampling interval cannot multiply resource scans.
            sample = self.probe.sample(
                self.spec,
                group_id=running.group_id,
                started_at=started_at,
                started_monotonic=started_monotonic,
            )
            # Retain the measurement before any diagnostic can fail: a
            # heartbeat write error must not erase the sample the interrupted
            # report needs.
            self.samples.append(sample)
        else:
            sample = self.samples[-1]
        recorded = False
        if due:
            self._next_sample += self.config.sample_interval_seconds
            recorded = True
        if elapsed >= self._next_heartbeat:
            self._next_heartbeat += self.config.heartbeat_interval_seconds
            observer = self.observer()
            # A reused measurement must not freeze the heartbeat's clock: only
            # a sample taken on this tick supplies its own timestamp and
            # elapsed time. Otherwise elapsed and idle disagree, and later
            # heartbeats repeat the old sample's time until sampling resumes.
            timestamp_utc, heartbeat_elapsed = (
                (sample.timestamp_utc, sample.elapsed_seconds)
                if sample_taken
                else (self.clock.now(), elapsed)
            )
            self.diagnostics.emit(
                heartbeat_record(
                    run_id=self.run_id,
                    sample=sample,
                    timestamp_utc=timestamp_utc,
                    elapsed_seconds=heartbeat_elapsed,
                    idle_seconds=idle_seconds(self.last_output_elapsed(), elapsed),
                    last_progress=(
                        None if observer is None else observer.last_progress
                    ),
                )
            )
        verdict = first_stop(
            deadline_verdict(
                elapsed_seconds=elapsed,
                timeout_seconds=self.config.timeout_seconds,
            ),
            watchdog_verdict(
                host_available=sample.host_available,
                threshold_bytes=self.config.watchdog_threshold_bytes,
            ),
        )
        if recorded:
            self.diagnostics.emit(sample_record(run_id=self.run_id, sample=sample))
        if verdict.reason is None:
            return False
        self.stop_reason = verdict.reason
        self.stop_detail = verdict.detail
        running.stop(verdict.reason)
        return True


async def _join_cleanup(
    done: asyncio.Task[typ.Any],
    interrupt: asyncio.Task[typ.Any] | None,
    active: BaseException | None,
) -> None:
    """Join both cleanup tasks, retaining the first failure they raise.

    Both joins always run, so a failing child waiter cannot skip the interrupt
    task's own cleanup. A failure already active when cleanup starts stays the
    one that propagates; every cleanup failure is attached to it as a note.
    With no active failure the child waiter's failure is propagated, and the
    interrupt waiter's failure only when the child waiter succeeded.

    A cancelled monitor passes no active failure, so its cleanup failure is
    raised here as the monitor's own outcome. Raising it from the cancellation's
    `finally` replaces the cancellation, which is what stops an attempt from
    reporting a success whose cleanup failed.

    Parameters
    ----------
    done : asyncio.Task[typing.Any]
        Child waiter, cancelled here.
    interrupt : asyncio.Task[typing.Any] | None
        Interrupt waiter, cancelled here, when one was installed.
    active : BaseException | None
        The failure already propagating out of the monitor, if any.

    Raises
    ------
    BaseException
        The first cleanup failure, when no failure was already active.
    """
    waiter_error = await _cancelled_failure(done)
    interrupt_error = None if interrupt is None else await _cancelled_failure(interrupt)
    if active is not None:
        for error in (waiter_error, interrupt_error):
            if error is not None:
                active.add_note(f"joining the monitor's waiters also failed: {error}")
        return
    if waiter_error is not None:
        if interrupt_error is not None:
            waiter_error.add_note(
                f"joining the interrupt waiter also failed: {interrupt_error}"
            )
        raise waiter_error
    if interrupt_error is not None:
        raise interrupt_error


async def _cancelled_failure(task: asyncio.Task[typ.Any]) -> BaseException | None:
    """Cancel and join one task, returning a failure other than cancellation."""
    task.cancel()
    try:
        with contextlib.suppress(asyncio.CancelledError):
            await task
    except BaseException as error:  # ruff: ignore[catch-exception-or-base-exception] - retained
        return error
    return None
