"""Production time sources for supervised execution.

The clock is two sources, not one: wall-clock time for evidence a human reads,
and a monotonic count for durations and deadlines. Mixing them would make a
deadline jump when the host adjusts its wall clock, and a report's duration
could go backwards. Both are injectable so tests can advance virtual time
without sleeping.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import time

__all__ = ("AsyncSleeper", "SystemClock", "TaskCancellations")


class SystemClock:
    """Read the host's wall clock and monotonic clock."""

    @staticmethod
    def now() -> dt.datetime:
        """Return the current timezone-aware UTC time.

        Returns
        -------
        datetime.datetime
            Current UTC time.
        """
        return dt.datetime.now(tz=dt.UTC)

    @staticmethod
    def monotonic() -> float:
        """Return the host's monotonic second count.

        Returns
        -------
        float
            Monotonic seconds, comparable only within one host run.
        """
        return time.monotonic()


class AsyncSleeper:
    """Pause a monitor loop on the running event loop."""

    @staticmethod
    async def sleep(seconds: float) -> None:
        """Wait for `seconds` without blocking the loop.

        Parameters
        ----------
        seconds : float
            Non-negative delay.
        """
        await asyncio.sleep(max(0.0, seconds))


class TaskCancellations:
    """Read the running task's cancellation count.

    The supervisor needs the count to tell a cancellation that arrived during
    an attempt from one inherited from earlier work. Reading it through a
    small object keeps that question injectable, so a test can supply a count
    without driving real cancellation.
    """

    @staticmethod
    def cancelling() -> int:
        """Return how many cancellations the running task has absorbed.

        The count includes cancellations the task has already been asked to
        deliver but not yet observed, so an attempt's before-and-after samples
        show a request that arrived and was consumed during its own work.

        Returns
        -------
        int
            The running task's cancellation count, or zero when no task is
            running (for example, at module import).
        """
        task = asyncio.current_task()
        return 0 if task is None else task.cancelling()
