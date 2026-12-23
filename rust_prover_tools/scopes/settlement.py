"""Stop and settle the coordinator's referenced scope without transferring ownership.

The coordinator calls settle once and closes its own connection on every exit.
"""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ

from . import manager
from .cancellation import _record_cancellation, _request_cleanup
from .decisions import Action, ManagerResult

if typ.TYPE_CHECKING:
    from .lifecycle import _Run
    from .storage import _Receipt


async def _stop_and_wait(run: _Run, held: manager.Held) -> manager.Snapshot:
    """Wait for descendants, stopping only on a failed or interrupted path."""
    requested = False
    while (
        manager.phase((facts := await held.read()).state) is not manager.Phase.TERMINAL
    ):
        stopping = not requested and _request_cleanup(run, recovering=run.recovering)
        if run.progress().active(stopping=stopping, requested=requested) is Action.STOP:
            requested = True
            run.save()  # A failed write cannot veto an owned safety stop.
            if run.ports.reserve(run.path, "stop.requested"):
                run.event("stop")
                await held.stop()
        await asyncio.sleep(0.05)
    return facts


async def _harvest(run: _Run, held: manager.Held) -> None:
    """Persist the terminal observation before a possible failed-state reset."""
    facts = await _stop_and_wait(run, held)
    run.record = dc.replace(
        run.record,
        invocation=facts.invocation,
        manager=facts.result or None,
        active_us=facts.active_us,
        inactive_us=facts.inactive_us,
        stops=run.record.stops.observe(oom=facts.result_kind is ManagerResult.OOM),
    )
    await _collect_journal(run)
    run.event(str(run.record.stops.cause or "harvest"))
    published = run.save()
    action = run.progress().terminal(failed=facts.failed, published=published)
    if action is Action.RESET:
        await _reset(run, held)


async def _collect_journal(run: _Receipt) -> None:
    """Merge observations into the live receipt after a concurrent drain."""
    result = await run.ports.collect(run.record)
    run.record = dc.replace(
        run.record,
        journal=result.journal,
        journal_state=result.journal_state,
        stops=result.stops,
        escalated=result.escalated,
    )


async def _reset(run: _Receipt, held: manager.Held) -> None:
    """Reserve the destructive dispatch before contacting the manager."""
    if run.ports.reserve(run.path, "reset.requested"):
        run.event("reset")
        await held.reset()


async def _reconcile(run: _Run) -> None:
    """Keep querying until a late submission arrives or uncertainty remains."""
    if run.progress().reconcile() is Action.CLEAN:
        run.record = dc.replace(run.record, cleaned=True)
        return
    while not (held := await run.acquire()):
        if run.progress().absent() is Action.CLEAN:
            run.record = dc.replace(run.record, cleaned=True)
            return
        await asyncio.sleep(0.05)
    await _harvest(run, held)


async def settle(run: _Run) -> None:
    """Reserve time for release, independent of the nominal runtime."""
    if run.running:
        run.running.close()
    if run.cancelled:
        _record_cancellation(run)
    deadline = run.ports.clock() / 1e9 + 10 + (run.record.policy.grace_us / 1e6)
    try:
        async with asyncio.timeout(run.remaining(deadline - 3)):
            await _reconcile(run)
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - boundary retains incomplete evidence
        run.error("settlement", exc)
    await _reap(run, deadline)
    if run.running and run.running.task.done():
        run.save()  # Release the reference even if status publication fails.
    await _unload(run, deadline)


async def _unload(run: _Run, deadline: float) -> None:
    """Require observed collection after dropping the hold."""
    if run.held and run.bus:
        async with asyncio.timeout(run.remaining(deadline)):
            await run.held.release()
            while not await run.bus.absent(run.record.unit):
                await asyncio.sleep(0.05)
            run.record = dc.replace(run.record, cleaned=True)


async def _reap(run: _Run, deadline: float) -> None:
    """Retain a completed status even after a manager failure."""
    if run.running:
        try:
            async with asyncio.timeout(run.remaining(deadline - 2)):
                status = await asyncio.shield(run.running.task)
            run.record = dc.replace(run.record, status=status)
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - preserve manager evidence
            run.error("launcher", exc)
            run.running.task.cancel()
            await asyncio.wait({run.running.task}, timeout=0.5)
            status = run.running.recorder.settled_exit_code
            run.record = dc.replace(run.record, status=status)
