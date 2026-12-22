"""Reduce one attempt's accumulated samples into its summary facts.

The supervisor accumulates; this module states what the accumulated values
mean. A summary is a function of the samples that were actually taken, so an
absence stays an absence: a run with no samples reports why, never zero.
"""

from __future__ import annotations

import asyncio
import typing as typ

from rust_prover_tools.supervision.models import (
    LaunchResult,
    Measurement,
    StopReason,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from rust_prover_tools.supervision.protocols import (
        LineObserver,
        RunningHarnessHandle,
    )


__all__ = (
    "cancellation_pending",
    "elapsed_since",
    "idle_seconds",
    "join_reporting_cancellation",
    "latest",
    "minimum",
    "peak",
    "raise_after_cleanup",
    "release_observer",
    "resolved_reason",
    "settle_retaining_error",
    "stopped_result",
    "waiter_failed",
)

#: Reason reported when a summary has no sample to summarise.
NO_SAMPLE = "no sample was taken"


def peak(values: cabc.Sequence[Measurement]) -> Measurement:
    """Return the largest available value, or an explained absence.

    Parameters
    ----------
    values : cabc.Sequence[Measurement]
        Measurements in sample order.

    Returns
    -------
    Measurement
        The maximum, or the first absence when nothing was available.
    """
    available = [value.value for value in values if value.value is not None]
    if available:
        return Measurement.available(max(typ.cast("list[int]", available)))
    if values:
        return values[0]
    return Measurement.unavailable(NO_SAMPLE)


def minimum(values: cabc.Sequence[Measurement]) -> Measurement:
    """Return the smallest available value, or an explained absence.

    Parameters
    ----------
    values : cabc.Sequence[Measurement]
        Measurements in sample order.

    Returns
    -------
    Measurement
        The minimum, or the first absence when nothing was available.
    """
    available = [value.value for value in values if value.value is not None]
    if available:
        return Measurement.available(min(typ.cast("list[int]", available)))
    if values:
        return values[0]
    return Measurement.unavailable(NO_SAMPLE)


def latest(values: cabc.Sequence[Measurement]) -> Measurement:
    """Return the newest available value, or an explained absence.

    Parameters
    ----------
    values : cabc.Sequence[Measurement]
        Measurements in sample order.

    Returns
    -------
    Measurement
        The last available value, or the first absence when none was.
    """
    for value in reversed(values):
        if value.value is not None:
            return value
    if values:
        return values[0]
    return Measurement.unavailable(NO_SAMPLE)


def resolved_reason(stop_reason: StopReason | None, result: LaunchResult) -> StopReason:
    """Name why the supervisor stopped waiting for the child.

    Parameters
    ----------
    stop_reason : StopReason | None
        Stop the supervisor decided, or `None` when it decided none.
    result : LaunchResult
        Result the child settled with.

    Returns
    -------
    StopReason
        The recorded stop, else `LAUNCH_FAILED` for a launch error, else
        `EXITED`.
    """
    if stop_reason is not None:
        return stop_reason
    if result.launch_error is not None:
        return StopReason.LAUNCH_FAILED
    return StopReason.EXITED


def waiter_failed[T](waiter: asyncio.Task[T]) -> bool:
    """Whether a finished task failed, without consuming a cancellation.

    Parameters
    ----------
    waiter : asyncio.Task[T]
        Task to inspect. It is not awaited or joined here.

    Returns
    -------
    bool
        `True` only when the task finished, was not cancelled, and raised.
        A task still running, or one that was cancelled, returns `False`.
    """
    if not waiter.done() or waiter.cancelled():
        return False
    return waiter.exception() is not None


def cancellation_pending(
    *,
    recorded: bool,
    baseline: int,
    current_count: int,
) -> bool:
    """Whether a caller cancellation arrived during this attempt.

    `RunningHarness.settle` deliberately keeps joining after a cancellation, so
    the request can be consumed without ever reaching the caller. The supplied
    count still reports it, but a count inherited from work before the attempt
    must not turn a completed run into a cancelled one, so only an increase
    over the attempt's baseline counts. This stays a pure decision: the count
    comes from the caller's `CancellationProbe`.

    Parameters
    ----------
    recorded : bool
        Whether the attempt itself observed a cancellation while settling.
    baseline : int
        Cancellation count sampled when the attempt started, before any of its
        own work could add to it.
    current_count : int
        Cancellation count sampled after settlement and cleanup.

    Returns
    -------
    bool
        `True` when `recorded` is set, or when `current_count` is greater than
        `baseline`. A count at or below the baseline was inherited from work
        before the attempt, so it does not cancel this attempt.
    """
    return recorded or current_count > baseline


async def join_reporting_cancellation(task: asyncio.Task[typ.Any]) -> bool:
    """Join a task, reporting whether the caller was cancelled while joining.

    Teardown must not abandon a child because a caller was cancelled, so the
    cancellation is recorded here and re-raised by the caller once settlement
    has finished. That keeps the attempt reportable as interrupted instead of
    silently turning a cancelled run into a completed one.

    Parameters
    ----------
    task : asyncio.Task[typing.Any]
        Task to join. Its own failure or cancellation is consumed as part of
        the join and is not raised.

    Returns
    -------
    bool
        `True` when the join itself was cancelled; `False` otherwise. The
        function raises nothing for the joined task's failure.
    """
    try:
        await asyncio.gather(task, return_exceptions=True)
    except asyncio.CancelledError:
        return True
    return False


def idle_seconds(last_output_elapsed: float | None, elapsed: float) -> float:
    """Seconds since the last observed output, or since the start.

    Parameters
    ----------
    last_output_elapsed : float | None
        Elapsed time at which output last arrived, or `None` before any did.
    elapsed : float
        Seconds since the attempt started.

    Returns
    -------
    float
        The idle interval, never negative.
    """
    if last_output_elapsed is None:
        return elapsed
    return max(0.0, elapsed - last_output_elapsed)


def elapsed_since(started_monotonic: float | None, monotonic: float) -> float | None:
    """Return elapsed attempt time, or `None` before the attempt started.

    Parameters
    ----------
    started_monotonic : float | None
        Monotonic start of the attempt, or `None` before it began.
    monotonic : float
        Current monotonic reading.

    Returns
    -------
    float | None
        Seconds since the start, never negative, or `None` when no start was
        recorded.
    """
    if started_monotonic is None:
        return None
    return max(0.0, monotonic - started_monotonic)


async def settle_retaining_error(
    running: RunningHarnessHandle,
) -> tuple[LaunchResult, BaseException | None]:
    """Settle a child, retaining a join failure as secondary evidence.

    A settlement error must not prevent the caller from joining the waiter or
    from raising a monitor failure already saved. The failure is returned
    rather than raised so cleanup can complete first. Cancellation is caught
    the same way, as evidence, and left for the caller to classify.

    Parameters
    ----------
    running : RunningHarnessHandle
        Handle whose settlement is joined.

    Returns
    -------
    tuple[LaunchResult, BaseException | None]
        The settled result, and the failure the settlement returned or raised.
        A failed settlement returns the result the child had already settled
        with; nothing is raised from this function.
    """
    try:
        return await running.settle(), None
    except BaseException as error:  # ruff: ignore[catch-exception-or-base-exception] - retained
        return running.settled_status, error


def stopped_result(settled: LaunchResult | None) -> LaunchResult:
    """Return the result the stopped child settled with.

    Parameters
    ----------
    settled : LaunchResult | None
        Result recorded before cleanup, or `None` when none was.

    Returns
    -------
    LaunchResult
        The recorded result, or an empty result when none was recorded.
    """
    return settled or LaunchResult()


def raise_after_cleanup(
    failure: BaseException | None,
    settlement_error: BaseException | None,
    waiter_error: BaseException | None = None,
) -> None:
    """Raise the saved monitor, waiter, or settlement failure.

    A monitor failure is the primary reason the attempt ended; a waiter
    failure is next, because it is why the child's wait ended. Every other
    failure is attached as a note so it stays visible without replacing the
    reason that is raised.

    Parameters
    ----------
    failure : BaseException | None
        Failure the monitor task raised, when it raised one.
    settlement_error : BaseException | None
        Failure returned by the settlement join, when it failed.
    waiter_error : BaseException | None
        Failure the child waiter raised, when it failed.

    Raises
    ------
    BaseException
        `failure` when set; otherwise the waiter failure, then the settlement
        failure. Secondary failures are attached as notes rather than raised.
    """
    if failure is not None:
        _add_secondary(failure, waiter_error, "waiting for the child also failed")
        _add_secondary(failure, settlement_error, "settling the child also failed")
        raise failure
    if waiter_error is not None:
        _add_secondary(waiter_error, settlement_error, "settling the child also failed")
        raise waiter_error
    if settlement_error is not None:
        raise settlement_error


def _add_secondary(
    primary: BaseException,
    secondary: BaseException | None,
    detail: str,
) -> None:
    """Attach `secondary` to `primary` as a note, when one exists."""
    if secondary is not None:
        primary.add_note(f"{detail}: {secondary}")


def release_observer(
    observer: LineObserver[typ.Any] | None,
    failure: BaseException | None,
) -> None:
    """Close the attempt's observer, preserving any failure already unwinding.

    Parameters
    ----------
    observer : LineObserver[typing.Any] | None
        Observer to close, or `None` when the attempt never opened one.
    failure : BaseException | None
        Failure already escaping the attempt, if any.

    Raises
    ------
    Exception
        The close failure, when `failure` is `None`. Losing the evidence file
        on an otherwise successful attempt is a real error, not a cleanup
        detail. While `failure` is set, the close failure is attached to it as
        a note instead, so the original cause stays the one the caller sees.
    """
    if observer is None:
        return
    try:
        observer.close()
    except Exception as error:
        if failure is None:
            raise
        failure.add_note(f"closing the verifier log spool also failed: {error}")
