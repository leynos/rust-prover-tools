"""Hold the cleanup join to retaining a waiter failure it consumes."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ

from rust_prover_tools.supervision import LaunchResult, StopReason
from rust_prover_tools.supervision.attempt_cleanup import (
    DriveOutcome,
    DriveTasks,
    join_after_wait,
)


@dc.dataclass(slots=True)
class _SettledChild:
    """A child that has already settled with a clean status."""

    done: bool = True
    stop_reason: StopReason | None = StopReason.EXITED
    group_id: int | None = None

    async def settle(self) -> LaunchResult:
        """Return the settled evidence."""
        return LaunchResult(exit_code=0, signal_number=None)

    def stop(self, reason: StopReason) -> None:
        """Accept a stop request."""
        del reason


async def _scenario() -> DriveOutcome:
    """Join a failed waiter whose evidence the settlement already supplied."""
    loop = asyncio.get_running_loop()

    async def fail() -> LaunchResult:
        """Fail as a lost child status would."""
        await asyncio.sleep(0)
        msg = "the child wait failed during cleanup"
        raise OSError(msg)

    waiter = loop.create_task(fail())
    monitor = loop.create_task(asyncio.sleep(0))
    await asyncio.wait({waiter})
    outcome = DriveOutcome(baseline=0)
    requests: list[str] = []
    await join_after_wait(
        typ.cast("typ.Any", _SettledChild()),
        DriveTasks(waiter=waiter, monitor=monitor),
        outcome,
        request_stop=requests.append,
    )
    return outcome


def test_a_waiter_failure_survives_the_cleanup_join() -> None:
    """The join consumes the failure, so cleanup must retain it itself."""
    outcome = asyncio.run(_scenario())

    assert isinstance(outcome.waiter_error, OSError)
    assert "during cleanup" in str(outcome.waiter_error)
