"""Hold the attempt's initial wait and cleanup to cancellation precedence."""

from __future__ import annotations

import asyncio
import typing as typ
from unittest import mock

import pytest

from rust_prover_tools.supervision import (
    Diagnostics,
    LaunchResult,
    MemorySink,
    RunningHarness,
    run_supervised,
)
from rust_prover_tools.supervision import attempt as attempt_module
from rust_prover_tools.unittests.supervision_doubles import (
    Script,
    ScriptedLauncher,
    VirtualClock,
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
from rust_prover_tools.unittests.supervision_runner_teardown_support import (
    _ExplodingProbe,
    _ProbeFailedError,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc


@_async_test
async def test_a_cancellation_during_the_initial_wait_keeps_a_monitor_failure() -> None:
    """A monitor fault recorded before the cancellation is still raised."""
    real_wait = asyncio.wait
    first = True

    async def fail_monitor(  # ruff: ignore[unused-async] - fails inside the task
        *args: object,
    ) -> None:
        """Fail before the attempt inspects its first wait."""
        del args
        msg = "the monitor failed"
        raise RuntimeError(msg)

    async def cancel_first_wait(
        waiters: cabc.Iterable[asyncio.Future[object]],
        *,
        timeout: float | None = None,
        return_when: str = "ALL_COMPLETED",
    ) -> tuple[set[asyncio.Future[object]], set[asyncio.Future[object]]]:
        """Cancel the attempt's first wait after letting the monitor fail."""
        nonlocal first
        if first:
            first = False
            await asyncio.sleep(0)
            raise asyncio.CancelledError
        return await real_wait(waiters, timeout=timeout, return_when=return_when)

    environment = _environment(
        ScriptedLauncher(script=Script(block=True)), VirtualClock()
    )

    with (
        mock.patch.object(attempt_module.AttemptSupervisor, "_monitor", fail_monitor),
        mock.patch.object(attempt_module.asyncio, "wait", cancel_first_wait),
        pytest.raises(RuntimeError, match="the monitor failed"),
    ):
        await run_supervised((spec(),), _config(timeout_seconds=60.0), environment)


@_async_test
async def test_a_finish_record_failure_does_not_replace_a_cancellation() -> None:
    """Recording the interrupted attempt must not mask the cancellation."""
    ready = asyncio.Event()

    class _FailsOnHarnessFinish:
        """A JSONL sink that fails while closing an interrupted harness."""

        @property
        def offset(self) -> int:
            """Report no bytes, because this sink stores nothing."""
            return 0

        def write(self, record: dict[str, object]) -> None:
            """Fail the finish record, as a broken sink would."""
            if record.get("record") == "harness-finish":
                msg = "the sink broke"
                raise RuntimeError(msg)

        def flush(self) -> None:
            """Do nothing; writes fail synchronously."""

    environment = _environment(
        ScriptedLauncher(script=Script(block=True), ready=ready),
        VirtualClock(),
        sinks=Diagnostics(jsonl=_FailsOnHarnessFinish()),
    )
    task = asyncio.create_task(
        run_supervised((spec(),), _config(timeout_seconds=600.0), environment)
    )
    await asyncio.wait_for(ready.wait(), timeout=1)
    task.cancel()

    with pytest.raises(asyncio.CancelledError) as raised:
        await task

    assert any(
        "recording the interrupted harness" in note
        for note in getattr(raised.value, "__notes__", ())
    )


@_async_test
async def test_a_settlement_failure_does_not_replace_a_monitor_failure() -> None:
    """A failing join is secondary to the fault that stopped the attempt."""
    real_settle = RunningHarness.settle
    calls = 0

    async def settle_then_fail(running: RunningHarness) -> LaunchResult:
        """Let the waiter join once, then fail the cleanup join."""
        nonlocal calls
        calls += 1
        if calls == 1:
            return await real_settle(running)
        msg = "the group did not settle"
        raise OSError(msg)

    environment = _environment(
        ScriptedLauncher(script=Script(block=True)),
        VirtualClock(),
        probe=_ExplodingProbe(),
    )

    with (
        mock.patch.object(RunningHarness, "settle", settle_then_fail),
        pytest.raises(_ProbeFailedError, match="probe failed") as raised,
    ):
        await run_supervised(
            (spec(),),
            _config(timeout_seconds=60.0, sample_interval_seconds=1.0),
            environment,
        )

    assert any(
        "did not settle" in note for note in getattr(raised.value, "__notes__", ())
    )


@_async_test
async def test_a_waiter_failure_is_propagated_after_cleanup() -> None:
    """A failing wait still stops and settles the child before it is raised."""
    jsonl = MemorySink()
    launcher = ScriptedLauncher(script=Script(block=True))

    async def fail_wait(running: RunningHarness) -> LaunchResult:
        """Fail as a lost child status would."""
        del running
        await asyncio.sleep(0)
        msg = "the child wait failed"
        raise OSError(msg)

    environment = _environment(launcher, VirtualClock(), sinks=Diagnostics(jsonl=jsonl))

    with (
        mock.patch.object(RunningHarness, "wait", fail_wait),
        pytest.raises(OSError, match="the child wait failed"),
    ):
        await run_supervised((spec(),), _config(timeout_seconds=60.0), environment)

    assert launcher.stops, "the child was not stopped during cleanup"
    assert any(record["record"] == "run-finish" for record in jsonl.records)


@_async_test
async def test_a_monitor_failure_stays_primary_over_a_waiter_failure() -> None:
    """The fault that ended the attempt outranks a later waiter failure."""

    async def fail_monitor(  # ruff: ignore[unused-async] - fails inside the task
        *args: object,
    ) -> None:
        """Fail before the attempt inspects its first wait."""
        del args
        msg = "the monitor failed"
        raise RuntimeError(msg)

    async def fail_wait(running: RunningHarness) -> LaunchResult:
        """Fail as a lost child status would."""
        del running
        await asyncio.sleep(0)
        msg = "the child wait failed"
        raise OSError(msg)

    environment = _environment(
        ScriptedLauncher(script=Script(block=True)), VirtualClock()
    )

    with (
        mock.patch.object(attempt_module.AttemptSupervisor, "_monitor", fail_monitor),
        mock.patch.object(RunningHarness, "wait", fail_wait),
        pytest.raises(RuntimeError, match="the monitor failed") as raised,
    ):
        await run_supervised((spec(),), _config(timeout_seconds=60.0), environment)

    assert any(
        "waiting for the child also failed" in note
        for note in getattr(raised.value, "__notes__", ())
    )


@_async_test
async def test_a_waiter_failure_keeps_the_settlement_failure_as_a_note() -> None:
    """A failing wait is raised, with the failed join kept as evidence."""

    async def fail_wait(running: RunningHarness) -> LaunchResult:
        """Fail as a lost child status would."""
        del running
        await asyncio.sleep(0)
        msg = "the child wait failed"
        raise OSError(msg)

    async def fail_settle(running: RunningHarness) -> LaunchResult:
        """Fail the cleanup join."""
        del running
        await asyncio.sleep(0)
        msg = "the group did not settle"
        raise OSError(msg)

    environment = _environment(
        ScriptedLauncher(script=Script(block=True)), VirtualClock()
    )

    with (
        mock.patch.object(RunningHarness, "wait", fail_wait),
        mock.patch.object(RunningHarness, "settle", fail_settle),
        pytest.raises(OSError, match="the child wait failed") as raised,
    ):
        await run_supervised((spec(),), _config(timeout_seconds=60.0), environment)

    assert any(
        "did not settle" in note for note in getattr(raised.value, "__notes__", ())
    )


@_async_test
async def test_a_settlement_failure_is_propagated_after_a_clean_wait() -> None:
    """With no monitor fault saved, the settlement error is the failure."""
    jsonl = MemorySink()

    async def fail_settle(running: RunningHarness) -> LaunchResult:
        """Fail every cleanup join."""
        del running
        await asyncio.sleep(0)
        msg = "the group did not settle"
        raise OSError(msg)

    environment = _environment(
        ScriptedLauncher(), VirtualClock(), sinks=Diagnostics(jsonl=jsonl)
    )

    with (
        mock.patch.object(RunningHarness, "settle", fail_settle),
        pytest.raises(OSError, match="did not settle"),
    ):
        await run_supervised((spec(),), _config(), environment)

    assert any(record["record"] == "run-finish" for record in jsonl.records)


@_async_test
async def test_a_monitor_fault_during_cleanup_is_reported() -> None:
    """A monitor that fails while cleanup runs is still the primary failure.

    The child settles first, so the monitor is still pending when the join
    begins; its cancellation path then raises. Without the cleanup-time
    capture, that exception would be discarded and the run would look clean.
    """
    jsonl = MemorySink()
    launcher = ScriptedLauncher(script=Script(exit_code=0))

    async def failing_monitor(
        self: object,
        running: object,
        started_at: object,
        started_monotonic: object,
    ) -> None:
        """Raise as a monitor fault completing during cleanup would."""
        del self, running, started_at, started_monotonic
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            msg = "the monitor failed during cleanup"
            raise RuntimeError(msg) from None

    environment = _environment(launcher, VirtualClock(), sinks=Diagnostics(jsonl=jsonl))

    with (
        mock.patch.object(
            attempt_module.AttemptSupervisor, "_monitor", failing_monitor
        ),
        pytest.raises(RuntimeError, match="the monitor failed during cleanup"),
    ):
        await run_supervised((spec(),), _config(timeout_seconds=60.0), environment)

    assert launcher.stops, "the monitor fault did not stop the child"
    assert any(record["record"] == "run-finish" for record in jsonl.records)
