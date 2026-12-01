"""Hold the supervised run to continuation, accounting, and classification."""

from __future__ import annotations

import asyncio
import typing as typ

import pytest

from rust_prover_tools.supervision import (
    Diagnostics,
    ExecutionStatus,
    HarnessSpec,
    LaunchResult,
    Measurement,
    MemorySink,
    ResourceSample,
    RunOutcome,
    StopReason,
    run_supervised,
)
from rust_prover_tools.supervision.run_finalize import ReportInput, assemble_report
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
    config as _config,
)
from rust_prover_tools.unittests.supervision_runner_support import (
    environment as _environment,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt


@_async_test
async def test_a_silent_passing_child_still_produces_a_heartbeat() -> None:
    """A harness that prints nothing must still report that it is alive."""
    clock = VirtualClock()
    jsonl = MemorySink()
    launcher = ScriptedLauncher(script=Script(exit_code=0, block=True))
    environment = _environment(launcher, clock, sinks=Diagnostics(jsonl=jsonl))

    report = await run_supervised(
        (spec(),),
        _config(
            timeout_seconds=1.0,
            sample_interval_seconds=0.5,
            heartbeat_interval_seconds=0.5,
        ),
        environment,
    )

    kinds = [record["record"] for record in jsonl.records]
    assert "run-start" in kinds
    assert "harness-start" in kinds
    assert "heartbeat" in kinds
    assert "harness-finish" in kinds
    assert "run-finish" in kinds
    heartbeats = [record for record in jsonl.records if record["record"] == "heartbeat"]
    idle = typ.cast("float", heartbeats[0]["idle_seconds"])
    assert idle > 0
    assert report.results[0].stop_reason is StopReason.TIMEOUT


class _DelayedLauncher(ScriptedLauncher):
    """A scripted launcher whose child captures its clock later.

    The real launcher takes its monotonic origin inside the task that starts
    the child, after the attempt began waiting; this reproduces that delay.
    """

    async def _run(
        self,
        script: Script,
        on_line: cabc.Callable[[object], None],
        recorder: object,
    ) -> LaunchResult:
        """Advance the clock before the child records its own origin."""
        if self.clock is not None:
            self.clock.advance(0.3)
        return await super()._run(script, on_line, typ.cast("typ.Any", recorder))


@_async_test
async def test_heartbeat_idle_time_uses_the_attempt_clock() -> None:
    """A launch delay is not reported as idle time after the first output."""
    clock = VirtualClock()
    launcher = _DelayedLauncher(
        script=Script(lines=(("stdout", "proof is running"),), block=True),
        clock=clock,
    )
    jsonl = MemorySink()
    environment = _environment(launcher, clock, sinks=Diagnostics(jsonl=jsonl))

    await run_supervised(
        (spec(),),
        _config(
            timeout_seconds=1.0,
            sample_interval_seconds=0.5,
            heartbeat_interval_seconds=0.5,
        ),
        environment,
    )

    heartbeats = [record for record in jsonl.records if record["record"] == "heartbeat"]
    assert heartbeats
    # The line arrived at attempt time 0.3 and the heartbeat fired at 0.5, so
    # idle is 0.2. Mixing the launcher's clock would report the 0.3 delay too.
    assert typ.cast("float", heartbeats[0]["idle_seconds"]) == pytest.approx(0.2)


@_async_test
async def test_a_timeout_stops_the_owned_process_group() -> None:
    """A harness that outlives its budget is stopped, not merely observed."""
    clock = VirtualClock()
    launcher = ScriptedLauncher(script=Script(block=True))
    environment = _environment(
        launcher,
        clock,
        statuses={spec().qualified: ExecutionStatus.TIMED_OUT},
    )

    report = await run_supervised(
        (spec(),),
        _config(timeout_seconds=1.0, sample_interval_seconds=0.5),
        environment,
    )

    assert launcher.stops == [StopReason.TIMEOUT]
    assert report.results[0].status is ExecutionStatus.TIMED_OUT


@_async_test
async def test_the_watchdog_stop_is_attributable() -> None:
    """Falling below the host floor stops the harness for that reason."""
    clock = VirtualClock()
    launcher = ScriptedLauncher(script=Script(block=True))
    probe = ScriptedProbe(available_values=(Measurement.available(64 * 1024 * 1024),))
    environment = _environment(
        launcher,
        clock,
        probe=probe,
        statuses={spec().qualified: ExecutionStatus.MEMORY_EXHAUSTED},
    )

    report = await run_supervised(
        (spec(),),
        _config(timeout_seconds=60.0, sample_interval_seconds=1.0),
        environment,
    )

    assert launcher.stops == [StopReason.MEMORY_WATCHDOG]
    assert report.results[0].status is ExecutionStatus.MEMORY_EXHAUSTED
    assert report.results[0].min_host_available.value == 64 * 1024 * 1024


@_async_test
async def test_the_first_stop_reason_wins() -> None:
    """A timeout that fires first is not replaced by a later watchdog stop."""
    clock = VirtualClock()
    launcher = ScriptedLauncher(script=Script(block=True))
    probe = ScriptedProbe(available_values=(Measurement.available(1),))
    environment = _environment(launcher, clock, probe=probe)

    report = await run_supervised(
        (spec(),),
        _config(timeout_seconds=1.0, sample_interval_seconds=1.0),
        environment,
    )

    assert launcher.stops == [StopReason.TIMEOUT]
    assert report.results[0].stop_reason is StopReason.TIMEOUT


@_async_test
async def test_a_failure_does_not_stop_later_harnesses() -> None:
    """One failing proof must not hide the evidence about the others."""
    clock = VirtualClock()
    launcher = ScriptedLauncher()
    first, second = spec("harnesses::a"), spec("harnesses::b")
    environment = _environment(
        launcher,
        clock,
        statuses={
            first.qualified: ExecutionStatus.FAILED,
            second.qualified: ExecutionStatus.PASSED,
        },
    )

    report = await run_supervised((first, second), _config(), environment)

    assert [result.status for result in report.results] == [
        ExecutionStatus.FAILED,
        ExecutionStatus.PASSED,
    ]
    assert report.outcome is RunOutcome.FAILED
    assert report.is_complete


def test_a_missing_execution_makes_the_run_incomplete() -> None:
    """An expected identity that never ran is a multiset difference."""
    expected = (spec("harnesses::a"), spec("harnesses::b"))
    report = assemble_report(
        ReportInput(
            expected=expected,
            results=(),
            executed=("example::harnesses::a",),
            interrupted=False,
            interrupt_signal=None,
            run_id="f" * 16,
            started_at=VirtualClock().now(),
            finished_at=VirtualClock().now(),
        )
    )

    assert "example::harnesses::b" in report.accounting.missing
    assert report.outcome is RunOutcome.INCOMPLETE
    assert not report.passed


@_async_test
async def test_a_repeated_expectation_matched_exactly_is_complete() -> None:
    """An exactly matched repeated expectation is not drift."""
    clock = VirtualClock()
    launcher = ScriptedLauncher()
    environment = _environment(launcher, clock)
    duplicate = spec()

    report = await run_supervised(
        (duplicate, duplicate),
        _config(),
        environment,
    )

    assert report.accounting.duplicate == ()
    assert report.is_complete
    assert report.outcome is RunOutcome.PASSED


@_async_test
async def test_an_interrupted_run_reports_the_rest_as_not_run() -> None:
    """An interruption finalizes the report and accounts for unexecuted work."""
    clock = VirtualClock()
    interrupts = StepInterrupts()
    ready = asyncio.Event()
    launcher = ScriptedLauncher(script=Script(block=True), ready=ready)
    first, second = spec("harnesses::a"), spec("harnesses::b")
    environment = _environment(
        launcher,
        clock,
        interrupts=interrupts,
        statuses={first.qualified: ExecutionStatus.INTERRUPTED},
    )
    task = asyncio.create_task(
        run_supervised(
            (first, second),
            _config(timeout_seconds=600.0),
            environment,
        )
    )
    await asyncio.wait_for(ready.wait(), timeout=1)
    interrupts.fire(15)
    report = await task

    assert report.interrupted
    assert report.interrupt_signal == 15
    assert report.outcome is RunOutcome.INTERRUPTED
    assert report.results[0].status is ExecutionStatus.INTERRUPTED
    assert report.results[1].status is ExecutionStatus.NOT_RUN
    assert not report.results[1].executed


@_async_test
async def test_a_launch_failure_is_an_error_not_a_proof_failure() -> None:
    """A child that never started cannot have produced a counterexample."""
    clock = VirtualClock()
    launcher = ScriptedLauncher(script=Script(launch_error="driver missing"))
    environment = _environment(
        launcher,
        clock,
        statuses={spec().qualified: ExecutionStatus.ERROR},
    )

    report = await run_supervised((spec(),), _config(), environment)

    assert report.results[0].stop_reason is StopReason.LAUNCH_FAILED
    assert report.results[0].status is ExecutionStatus.ERROR


@_async_test
async def test_the_monitor_samples_at_the_configured_interval() -> None:
    """Sample and heartbeat thresholds are elapsed times, not sleep durations."""
    clock = VirtualClock()
    sleeper = VirtualSleeper(clock)

    class _TimedProbe:
        """A probe that records the virtual clock at each sample call."""

        def __init__(self) -> None:
            """Start with no samples recorded."""
            self.times: list[float] = []
            self._inner = ScriptedProbe()

        @property
        def samples(self) -> list[ResourceSample]:
            """The samples the inner probe produced."""
            return self._inner.samples

        def sample(
            self,
            spec: HarnessSpec,
            *,
            group_id: int | None,
            started_at: dt.datetime,
            started_monotonic: float,
        ) -> ResourceSample:
            """Record when the monitor sampled, then measure."""
            self.times.append(clock.monotonic())
            return self._inner.sample(
                spec,
                group_id=group_id,
                started_at=started_at,
                started_monotonic=started_monotonic,
            )

    probe = _TimedProbe()
    jsonl = MemorySink()
    environment = _environment(
        ScriptedLauncher(script=Script(block=True), clock=clock),
        clock,
        probe=probe,
        sleeper=sleeper,
        sinks=Diagnostics(jsonl=jsonl),
    )

    await run_supervised(
        (spec(),),
        _config(
            timeout_seconds=6.0,
            sample_interval_seconds=2.0,
            heartbeat_interval_seconds=2.0,
        ),
        environment,
    )

    assert sleeper.calls[:3] == [2.0, 2.0, 2.0]
    # The timeout tick samples too, so the third call is at the deadline.
    assert probe.times == [2.0, 4.0, 6.0]
    assert len(probe.samples) == 3
    # A heartbeat due on the same tick as a sample reports that sample's own
    # timestamp and elapsed time, not values re-derived from the tick.
    heartbeats = [record for record in jsonl.records if record["record"] == "heartbeat"]
    assert [record["elapsed_seconds"] for record in heartbeats] == [1.0, 2.0, 3.0]


@_async_test
async def test_sampling_follows_its_own_interval_not_the_heartbeat() -> None:
    """A fast heartbeat reuses the latest sample instead of rescanning."""
    clock = VirtualClock()
    probe = ScriptedProbe()
    environment = _environment(
        ScriptedLauncher(script=Script(block=True)),
        clock,
        probe=probe,
        statuses={spec().qualified: ExecutionStatus.TIMED_OUT},
    )

    await run_supervised(
        (spec(),),
        _config(
            timeout_seconds=61.0,
            sample_interval_seconds=60.0,
            heartbeat_interval_seconds=1.0,
        ),
        environment,
    )
    assert len(probe.samples) == 2


@_async_test
async def test_a_heartbeat_reports_its_own_elapsed_time() -> None:
    """A reused sample keeps its measurements but not its frozen clock.

    The 60-second sampling interval means every heartbeat after the first
    reuses one measurement. The heartbeat must still say when it fired, or
    its elapsed time and idle duration disagree and later heartbeats appear
    to stand still.
    """
    clock = VirtualClock()
    jsonl = MemorySink()
    environment = _environment(
        ScriptedLauncher(script=Script(block=True)),
        clock,
        sinks=Diagnostics(jsonl=jsonl),
        statuses={spec().qualified: ExecutionStatus.TIMED_OUT},
    )

    await run_supervised(
        (spec(),),
        _config(
            timeout_seconds=3.0,
            sample_interval_seconds=60.0,
            heartbeat_interval_seconds=1.0,
        ),
        environment,
    )

    heartbeats = [record for record in jsonl.records if record["record"] == "heartbeat"]
    assert [record["elapsed_seconds"] for record in heartbeats] == [1.0, 2.0, 3.0]
    # The cached measurement is retained: every heartbeat carries the one
    # baseline sample's resource values while its clock keeps advancing.
    assert all(
        record["group_rss"] == heartbeats[0]["group_rss"] for record in heartbeats
    )
    timestamps = [typ.cast("str", record["timestamp"]) for record in heartbeats]
    assert timestamps == sorted(set(timestamps))


@_async_test
async def test_a_launch_failure_is_not_counted_as_executed() -> None:
    """A child that never started is missing work, not a completed harness."""
    environment = _environment(
        ScriptedLauncher(script=Script(launch_error="missing")),
        VirtualClock(),
        statuses={spec().qualified: ExecutionStatus.ERROR},
    )

    report = await run_supervised((spec(),), _config(), environment)

    assert not report.results[0].executed
    assert not report.is_complete
    assert spec().qualified in report.accounting.missing
