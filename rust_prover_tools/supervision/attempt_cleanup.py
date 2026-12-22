"""Join a supervised child and decide why its attempt ended.

An attempt records each failure as it happens and raises only after teardown,
so cleanup can never lose the child's evidence. This module holds that
record, `DriveOutcome`, and the decisions taken over it: awaiting the child's
waiter, joining the monitor and the child, and turning a pending cancellation
into the attempt's own interruption.

The supervisor supplies the two things these functions cannot decide: how to
request a stop of the child it owns, and the caller's cancellation count.
"""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ

from rust_prover_tools.supervision.attempt_state import (
    cancellation_pending,
    join_reporting_cancellation,
    settle_retaining_error,
    waiter_failed,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from rust_prover_tools.supervision.models import LaunchResult
    from rust_prover_tools.supervision.protocols import RunningHarnessHandle

__all__ = (
    "DriveOutcome",
    "DriveTasks",
    "await_waiter",
    "join_after_wait",
    "settled_after_cancellation",
)


@dc.dataclass(frozen=True, slots=True)
class DriveTasks:
    """The two tasks one attempt creates and cleanup must join.

    Attributes
    ----------
    waiter : asyncio.Task[LaunchResult]
        Task waiting for the child to finish.
    monitor : asyncio.Task[None]
        Task running the attempt monitor.
    """

    waiter: asyncio.Task[LaunchResult]
    monitor: asyncio.Task[None]


@dc.dataclass(slots=True)
class DriveOutcome:
    """What one attempt's wait, joins, and settlement produced.

    Each field is recorded rather than raised as it happens, so teardown always
    runs to completion before the caller's precedence decides which failure is
    the one the attempt reports.

    Attributes
    ----------
    baseline : int
        Cancellation count sampled before the attempt did any work.
    failure : BaseException | None
        Primary failure saved from the monitor, when it failed.
    waiter_error : BaseException | None
        Failure the child waiter raised, when it did.
    settlement_error : BaseException | None
        Failure the settlement join raised, when it did.
    result : LaunchResult | None
        Result the waiter reported, when it completed normally.
    cancelled : bool
        Whether the caller's cancellation was observed during the attempt.
    """

    baseline: int
    failure: BaseException | None = None
    waiter_error: BaseException | None = None
    settlement_error: BaseException | None = None
    result: LaunchResult | None = None
    cancelled: bool = False


async def await_waiter(
    waiter: asyncio.Task[LaunchResult],
    outcome: DriveOutcome,
) -> LaunchResult | None:
    """Await the child waiter, recording rather than raising its ending.

    Parameters
    ----------
    waiter : asyncio.Task[LaunchResult]
        Task waiting for the child to finish.
    outcome : DriveOutcome
        Record updated in place: a cancelled waiter marks the attempt
        cancelled, and any other failure is retained as ``waiter_error``.

    Returns
    -------
    LaunchResult | None
        The waiter's result, or `None` when it was cancelled or failed.
    """
    try:
        return await waiter
    except asyncio.CancelledError:
        outcome.cancelled = True
    except BaseException as error:  # ruff: ignore[catch-exception-or-base-exception] - retained
        outcome.waiter_error = error
    return None


async def join_after_wait(
    running: RunningHarnessHandle,
    tasks: DriveTasks,
    outcome: DriveOutcome,
    *,
    request_stop: cabc.Callable[[str], None],
) -> LaunchResult:
    """Join the monitor and the child, whatever ended the initial wait.

    Failures are re-raised by the caller after this returns, never from the
    joins themselves, so cleanup cannot lose the child's evidence.
    Cancellations are recorded rather than raised for the same reason.

    Parameters
    ----------
    running : RunningHarnessHandle
        Handle whose settlement is joined.
    tasks : DriveTasks
        The waiter and monitor tasks this attempt created, cancelled and
        joined here.
    outcome : DriveOutcome
        Record updated in place with any fault found during cleanup.
    request_stop : cabc.Callable[[str], None]
        Requests a supervisor stop of the child, recording the first reason.

    Returns
    -------
    LaunchResult
        The status the group settled with.
    """
    waiter, monitor = tasks.waiter, tasks.monitor
    monitor.cancel()
    outcome.cancelled = (await join_reporting_cancellation(monitor)) or (
        outcome.cancelled
    )
    # A fault landing during cleanup is still reported as primary.
    if outcome.failure is None and waiter_failed(monitor):
        outcome.failure = monitor.exception()
        request_stop("the supervisor monitor failed")
    # A launcher that raised stopped the child from inside because its
    # callback failed; record that as the supervisor's own stop.
    if waiter_failed(waiter):
        request_stop("the supervisor stopped the run")
    if not running.done and running.stop_reason is None:
        request_stop("the supervisor stopped the run")
    joined, outcome.settlement_error = await settle_retaining_error(running)
    waiter.cancel()
    outcome.cancelled = (await join_reporting_cancellation(waiter)) or (
        outcome.cancelled
    )
    if outcome.waiter_error is None and waiter_failed(waiter):
        # The join consumes the waiter's own failure, so capture it here even
        # when the settlement already supplied this attempt's evidence.
        outcome.waiter_error = waiter.exception()
    return joined


def settled_after_cancellation(
    outcome: DriveOutcome,
    joined: LaunchResult | None,
    *,
    request_stop: cabc.Callable[[str], None],
    cancelling: cabc.Callable[[], int],
) -> LaunchResult:
    """Return the settled result, or raise when the caller cancelled.

    A pending cancellation interrupts the attempt even when the child happened
    to settle first, so it is decided only after the joins. The waiter's result
    outranks the joined evidence when it reported one.

    Parameters
    ----------
    outcome : DriveOutcome
        The attempt's recorded results and failures.
    joined : LaunchResult | None
        Result settlement recorded, or `None` when it was not reached.
    request_stop : cabc.Callable[[str], None]
        Requests a supervisor stop of the child, recording the first reason.
    cancelling : cabc.Callable[[], int]
        Reads the caller's current cancellation count.

    Returns
    -------
    LaunchResult
        The status the attempt settled with.

    Raises
    ------
    asyncio.CancelledError
        Raised when a cancellation arrived during this attempt.
    """
    pending = cancellation_pending(
        recorded=outcome.cancelled,
        baseline=outcome.baseline,
        current_count=cancelling(),
    )
    if pending:
        # The caller stopped the attempt, so it is interrupted even when the
        # child happened to settle first.
        request_stop("the supervisor stopped the run")
        raise asyncio.CancelledError
    if outcome.result is not None:
        return outcome.result
    # Settlement always reports a result, even for a stopped child.
    return typ.cast("LaunchResult", joined)
