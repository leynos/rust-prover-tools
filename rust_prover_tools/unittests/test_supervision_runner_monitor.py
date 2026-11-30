"""Hold the runner's sampling, heartbeat, and progress reporting."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ

import pytest

from rust_prover_tools.supervision import (
    Diagnostics,
    ExecutionStatus,
    HarnessClassification,
    HarnessSpec,
    LaunchResult,
    Measurement,
    MemorySink,
    OutputLine,
    RunOutcome,
    StopReason,
    run_supervised,
)
from rust_prover_tools.supervision.attempt_monitor import AttemptMonitor
from rust_prover_tools.unittests.supervision_doubles import (
    Script,
    ScriptedLauncher,
    ScriptedProbe,
    StepInterrupts,
    VirtualClock,
    VirtualSleeper,
    spec,
)
from rust_prover_tools.unittests.supervision_runner_support import (
    async_test as _async_test,
)
from rust_prover_tools.unittests.supervision_runner_support import (
    classify as _classify,
)
from rust_prover_tools.unittests.supervision_runner_support import (
    config as _config,
)
from rust_prover_tools.unittests.supervision_runner_support import (
    environment as _environment,
)

if typ.TYPE_CHECKING:
    from rust_prover_tools.supervision import AttemptEvidence


class _InterruptingSink:
    """A sink that fires an interrupt while a chosen record is written."""

    def __init__(
        self,
        interrupts: StepInterrupts,
        trigger: str = "harness-finish",
    ) -> None:
        """Wrap an interrupt source and the record kind that fires it."""
        self._interrupts = interrupts
        self._trigger = trigger
        self._records: list[dict[str, object]] = []

    def write(self, record: dict[str, object]) -> None:
        """Record the payload and fire once the trigger record is written."""
        self._records.append(record)
        if record.get("record") == self._trigger:
            self._interrupts.fire(15)

    def flush(self) -> None:
        """Do nothing: the sink is in memory."""

    @property
    def offset(self) -> int:
        """A monotonic record count as a stand-in offset."""
        return len(self._records)


@_async_test
async def test_a_late_interrupt_is_refreshed_before_finalization() -> None:
    """A signal that arrives during the final finish record is not lost."""
    clock = VirtualClock()
    interrupts = StepInterrupts()
    environment = _environment(
        ScriptedLauncher(clock=clock),
        clock,
        interrupts=interrupts,
        sinks=Diagnostics(jsonl=_InterruptingSink(interrupts)),
    )

    report = await run_supervised((spec(),), _config(), environment)

    assert report.interrupted
    assert report.interrupt_signal == 15
    assert report.outcome is RunOutcome.INTERRUPTED


@_async_test
async def test_a_signal_during_the_run_finish_record_is_refreshed() -> None:
    """A signal that lands in the closing evidence still interrupts the report.

    The signal is first read before the final report is assembled. Because it
    arrives while the `run-finish` record is written, the journal must recheck
    it afterwards rather than return the assembled uninterrupted result.
    """
    clock = VirtualClock()
    interrupts = StepInterrupts()
    environment = _environment(
        ScriptedLauncher(clock=clock),
        clock,
        interrupts=interrupts,
        sinks=Diagnostics(
            jsonl=_InterruptingSink(interrupts, trigger="run-finish"),
        ),
    )

    report = await run_supervised((spec(),), _config(), environment)

    assert report.interrupted
    assert report.interrupt_signal == 15
    assert report.outcome is RunOutcome.INTERRUPTED


@_async_test
async def test_a_watchdog_stop_retains_its_triggering_sample() -> None:
    """The observation that caused a stop is part of the final evidence."""
    clock = VirtualClock()
    probe = ScriptedProbe(available_values=(Measurement.available(512 * 1024 * 1024),))
    environment = _environment(
        ScriptedLauncher(script=Script(block=True)),
        clock,
        probe=probe,
        statuses={spec().qualified: ExecutionStatus.MEMORY_EXHAUSTED},
    )

    report = await run_supervised(
        (spec(),),
        _config(
            timeout_seconds=100.0,
            sample_interval_seconds=60.0,
            heartbeat_interval_seconds=15.0,
        ),
        environment,
    )

    assert len(probe.samples) == 1
    assert report.results[0].min_host_available.value == 512 * 1024 * 1024


class _ProgressObserver:
    """Keep the last recognised report line, ignoring later noise."""

    def __init__(self) -> None:
        """Start before any recognised line."""
        self.last_progress: str | None = None

    def observe(self, line: OutputLine) -> None:
        """Record a verdict line and ignore incidental chatter."""
        if line.text.startswith("VERIFICATION:"):
            self.last_progress = line.text

    def finish(self) -> None:
        """Return a trivial observation; the classifier reads the evidence."""
        return

    def close(self) -> None:
        """Release nothing; the observer owns no resource."""
        return


@dc.dataclass(frozen=True, slots=True)
class _ProgressAdapter:
    """An adapter backed by one explicit observer."""

    observer_value: _ProgressObserver

    def observer(self, spec: HarnessSpec) -> _ProgressObserver:
        """Return the test's observer for every attempt."""
        del spec
        return self.observer_value

    def classify(
        self,
        evidence: AttemptEvidence,
        observation: object,
    ) -> HarnessClassification:
        """Classify the stopped attempt as a timeout."""
        del evidence, observation
        return _classify(ExecutionStatus.TIMED_OUT)


@_async_test
async def test_a_heartbeat_prefers_recognised_progress_over_later_noise() -> None:
    """A warning after recognised progress does not become the heartbeat's."""
    clock = VirtualClock()
    jsonl = MemorySink()
    observer = _ProgressObserver()
    launcher = ScriptedLauncher(
        script=Script(
            lines=(
                ("stdout", "Checking harness harnesses::a"),
                ("stdout", "VERIFICATION: SUCCESSFUL"),
                ("stdout", "warning: incidental build chatter"),
            ),
            block=True,
        ),
        clock=clock,
        seconds_per_line=2.0,
    )
    environment = _environment(
        launcher,
        clock,
        sinks=Diagnostics(jsonl=jsonl),
        adapter=_ProgressAdapter(observer),
        statuses={spec().qualified: ExecutionStatus.TIMED_OUT},
    )

    await run_supervised(
        (spec(),),
        _config(
            timeout_seconds=10.0,
            sample_interval_seconds=2.0,
            heartbeat_interval_seconds=1.0,
        ),
        environment,
    )

    heartbeats = [record for record in jsonl.records if record["record"] == "heartbeat"]
    assert heartbeats[-1]["last_progress"] == "VERIFICATION: SUCCESSFUL"


class _FailedWaiter:
    """A running handle whose waiter reports a relayed output failure."""

    done = False
    group_id = 4321
    stop_reason: StopReason | None = None
    settled_status = LaunchResult(exit_code=1)

    async def wait(self) -> LaunchResult:
        """Fail the waiter as a lost output callback would."""
        await asyncio.sleep(0)
        msg = "the output callback failed"
        raise OSError(msg)

    async def settle(self) -> LaunchResult:
        """Return the status the stopped child settled with."""
        return self.settled_status

    def stop(self, reason: StopReason) -> None:
        """Record the stop reason."""
        self.stop_reason = reason


class _RecordingInterrupts(StepInterrupts):
    """An interrupt source that records whether its waiter was cancelled."""

    def __init__(self) -> None:
        """Start uncancelled, with no signal."""
        super().__init__()
        self.cancelled = False

    async def wait(self) -> None:
        """Wait until fired, recording the monitor's cleanup."""
        try:
            await super().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


@_async_test
async def test_a_failed_waiter_still_cancels_the_interrupt_task() -> None:
    """A waiter failure must not skip the interrupt task's cleanup.

    The monitor joins both tasks in its `finally`; an exception from `done`
    re-raised by the join must still allow the interrupt task to be cancelled
    and awaited before the original failure propagates.
    """
    clock = VirtualClock()
    interrupts = _RecordingInterrupts()
    monitor = AttemptMonitor(
        spec=spec(),
        config=_config(),
        clock=clock,
        probe=ScriptedProbe(),
        sleeper=VirtualSleeper(clock),
        diagnostics=Diagnostics(),
        run_id="run-1",
        interrupts=interrupts,
        observer=lambda: None,
        last_output_elapsed=lambda: None,
    )

    with pytest.raises(OSError, match="output callback"):
        await monitor.run(_FailedWaiter(), clock.now(), clock.monotonic())

    assert interrupts.cancelled, "the interrupt task was left unjoined"


class _BothWaitersFail:
    """A handle whose child wait and whose interrupt wait both fail."""

    done = False
    group_id = 4322
    stop_reason: StopReason | None = None
    settled_status = LaunchResult(exit_code=1)

    async def wait(self) -> LaunchResult:
        """Fail as the monitor's own child waiter would."""
        await asyncio.sleep(0)
        msg = "the child waiter failed"
        raise OSError(msg)

    async def settle(self) -> LaunchResult:
        """Return the status the stopped child settled with."""
        return self.settled_status

    def stop(self, reason: StopReason) -> None:
        """Record the stop reason."""
        self.stop_reason = reason


class _FailingInterrupts(StepInterrupts):
    """An interrupt source whose waiter fails once cancelled."""

    def __init__(self) -> None:
        """Start uncancelled, with no signal."""
        super().__init__()
        self.cancelled = False

    async def wait(self) -> None:
        """Fail when the monitor's cleanup cancels this waiter."""
        try:
            await super().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            msg = "the interrupt waiter failed"
            raise OSError(msg) from None


@_async_test
async def test_the_child_waiter_failure_stays_primary_over_an_interrupt_failure() -> (
    None
):
    """Both cleanup joins run, and the first failure is the one raised.

    The child waiter's failure is why the monitor ended; the interrupt waiter's
    failure during cleanup is attached as a note rather than replacing it.
    """
    clock = VirtualClock()
    interrupts = _FailingInterrupts()
    monitor = AttemptMonitor(
        spec=spec(),
        config=_config(),
        clock=clock,
        probe=ScriptedProbe(),
        sleeper=VirtualSleeper(clock),
        diagnostics=Diagnostics(),
        run_id="run-1",
        interrupts=interrupts,
        observer=lambda: None,
        last_output_elapsed=lambda: None,
    )

    with pytest.raises(OSError, match="the child waiter failed") as raised:
        await monitor.run(_BothWaitersFail(), clock.now(), clock.monotonic())

    assert interrupts.cancelled, "the interrupt task was left unjoined"
    assert any(
        "interrupt waiter failed" in note
        for note in getattr(raised.value, "__notes__", ())
    )


class _FailingSleeper:
    """A sleeper that fails on its first wait, as a cancelled timer might."""

    async def sleep(self, seconds: float) -> None:
        """Fail after yielding once, with the waiter also failing."""
        del seconds
        await asyncio.sleep(0)
        msg = "the sleeper failed"
        raise RuntimeError(msg)


@_async_test
async def test_the_sleeper_failure_stays_primary_over_a_waiter_failure() -> None:
    """An active monitor failure is retained across both cleanup joins.

    The sleeper fails while the child waiter also fails; joining the waiter
    must attach its failure as a note rather than replacing the reason the
    monitor ended.
    """
    clock = VirtualClock()
    monitor = AttemptMonitor(
        spec=spec(),
        config=_config(),
        clock=clock,
        probe=ScriptedProbe(),
        sleeper=_FailingSleeper(),
        diagnostics=Diagnostics(),
        run_id="run-1",
        interrupts=None,
        observer=lambda: None,
        last_output_elapsed=lambda: None,
    )

    with pytest.raises(RuntimeError, match="the sleeper failed") as raised:
        await monitor.run(_BothWaitersFail(), clock.now(), clock.monotonic())

    assert any(
        "child waiter failed" in note for note in getattr(raised.value, "__notes__", ())
    )
