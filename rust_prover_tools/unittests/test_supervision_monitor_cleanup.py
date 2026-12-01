"""Hold the monitor's own failures apart from a caller's and a cancellation."""

from __future__ import annotations

import asyncio
import typing as typ

import pytest

from rust_prover_tools.supervision import (
    Diagnostics,
    LaunchResult,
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
    config as _config,
)
from rust_prover_tools.unittests.supervision_runner_support import (
    environment as _environment,
)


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


class _SettledWaiter:
    """A handle whose child finishes normally while its interrupt fails."""

    done = False
    group_id = 4323
    stop_reason: StopReason | None = None
    settled_status = LaunchResult(exit_code=0)

    async def wait(self) -> LaunchResult:
        """Settle at once, as a child that exits cleanly does."""
        await asyncio.sleep(0)
        return self.settled_status

    async def settle(self) -> LaunchResult:
        """Return the status the settled child reported."""
        return self.settled_status

    def stop(self, reason: StopReason) -> None:
        """Record the stop reason."""
        self.stop_reason = reason


def _monitor(clock: VirtualClock, interrupts: _FailingInterrupts) -> AttemptMonitor:
    """Return a monitor whose interrupt waiter fails during cleanup."""
    return AttemptMonitor(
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


@_async_test
async def test_a_cleanup_failure_after_a_normal_completion_is_raised() -> None:
    """A caller's handled exception must not absorb this monitor's cleanup.

    The monitor completes normally, so it has no failure of its own. Its
    cleanup is run from inside a caller that is handling a `ValueError`;
    `sys.exception()` would name that unrelated exception, attach the cleanup
    failure to it as a note, and return success.
    """
    clock = VirtualClock()
    monitor = _monitor(clock, _FailingInterrupts())

    with pytest.raises(OSError, match="interrupt waiter failed"):
        await _run_while_handling_a_value_error(monitor, clock)


async def _run_while_handling_a_value_error(
    monitor: AttemptMonitor,
    clock: VirtualClock,
) -> None:
    """Await the monitor from inside a caller's `except ValueError` block."""
    try:
        _raise_caller_failure()
    except ValueError:
        await monitor.run(_SettledWaiter(), clock.now(), clock.monotonic())


def _raise_caller_failure() -> typ.NoReturn:
    """Fail the way an embedding caller that caught an error already did."""
    msg = "the embedding caller handled this"
    raise ValueError(msg)


@_async_test
async def test_a_cleanup_failure_after_a_cancelled_monitor_is_raised() -> None:
    """A supervisor stop must not hide a waiter that failed during cleanup.

    The child finishes first, so the supervisor cancels the monitor. The
    interrupt waiter then fails while the monitor is joining it. The attempt
    must see that failure rather than a clean cancellation, because otherwise
    the run reports a success whose cleanup failed.
    """
    clock = VirtualClock()
    monitor = _monitor(clock, _FailingInterrupts())
    monitor_task = asyncio.get_running_loop().create_task(
        monitor.run(_SettledWaiter(), clock.now(), clock.monotonic())
    )
    await asyncio.sleep(0)
    monitor_task.cancel()

    with pytest.raises(OSError, match="interrupt waiter failed"):
        await monitor_task

    assert not monitor_task.cancelled(), "the cleanup failure became a cancellation"


@_async_test
async def test_an_attempt_never_reports_success_when_its_cleanup_failed() -> None:
    """A clean child cannot mask a failure raised while the monitor cleaned up.

    The child exits zero before the monitor is cancelled, so the attempt would
    otherwise report a success. The interrupt waiter fails during that
    cancellation, and the attempt must surface it as its own failure instead.
    """
    clock = VirtualClock()
    environment = _environment(
        ScriptedLauncher(script=Script(exit_code=0)),
        clock,
        interrupts=_FailingInterrupts(),
    )

    with pytest.raises(OSError, match="interrupt waiter failed"):
        await run_supervised((spec(),), _config(), environment)
