"""Stop and settle the coordinator's referenced scope without transferring ownership.

The coordinator calls settle once and closes its own connection on every exit.
"""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ

from . import manager
from .cancellation import _record_cancellation, _request_cleanup
from .decisions import Action, ManagerResult, Progress

if typ.TYPE_CHECKING:
    from . import launcher
    from .lifecycle import _Run
    from .storage import _Receipt


async def _stop_and_wait(run: _Run, held: manager.Held) -> manager.Snapshot:
    """Wait for descendants, stopping only on a failed or interrupted path."""
    receipt = run.receipt
    requested = False
    while (
        manager.phase((facts := await held.read()).state) is not manager.Phase.TERMINAL
    ):
        stopping = not requested and _request_cleanup(run, recovering=run.recovering)
        if Progress.active(stopping=stopping, requested=requested) is Action.STOP:
            requested = True
            receipt.save()  # A failed write cannot veto an owned safety stop.
            if receipt.ports.reserve(receipt.path, "stop.requested"):
                receipt.event("stop")
                await held.stop()
        await asyncio.sleep(0.05)
    return facts


async def _harvest(
    receipt: _Receipt, held: manager.Held, facts: manager.Snapshot
) -> None:
    """Persist the terminal observation before a possible failed-state reset."""
    receipt.record = dc.replace(
        receipt.record,
        invocation=facts.invocation,
        manager=facts.result or None,
        active_us=facts.active_us,
        inactive_us=facts.inactive_us,
        stops=receipt.record.stops.observe(oom=facts.result_kind is ManagerResult.OOM),
    )
    await _collect_journal(receipt)
    receipt.event(str(receipt.record.stops.cause or "harvest"))
    published = receipt.save()
    action = receipt.progress().terminal(failed=facts.failed, published=published)
    if action is Action.RESET:
        await _reset(receipt, held)


async def _collect_journal(receipt: _Receipt) -> None:
    """Merge observations into the live receipt after a concurrent drain."""
    result = await receipt.ports.collect(receipt.record)
    receipt.record = dc.replace(
        receipt.record,
        journal=result.journal,
        journal_state=result.journal_state,
        stops=result.stops,
        escalated=result.escalated,
    )


async def _reset(receipt: _Receipt, held: manager.Held) -> None:
    """Reserve the destructive dispatch before contacting the manager."""
    if receipt.ports.reserve(receipt.path, "reset.requested"):
        receipt.event("reset")
        await held.reset()


async def _reconcile(run: _Run) -> None:
    """Keep querying until a late submission arrives or uncertainty remains."""
    receipt = run.receipt
    while receipt.progress().reconcile() is not Action.CLEAN:
        if held := await run.acquire():
            facts = await _stop_and_wait(run, held)
            await _harvest(receipt, held, facts)
            return
        if receipt.progress().absent() is Action.CLEAN:
            break
        await asyncio.sleep(0.05)
    receipt.record = dc.replace(receipt.record, cleaned=True)


async def settle(run: _Run) -> None:
    """Reserve time for release, independent of the nominal runtime."""
    if run.running:
        run.running.close()
    if run.cancelled:
        _record_cancellation(run)
    receipt = run.receipt
    deadline = receipt.ports.clock() / 1e9 + 10 + receipt.record.policy.grace_us / 1e6
    try:
        async with asyncio.timeout(receipt.remaining(deadline - 3)):
            await _reconcile(run)
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - boundary retains incomplete evidence
        receipt.error("settlement", exc)
    if run.running:
        await _reap(receipt, run.running, deadline)
    await _unload(run, deadline)


async def _unload(run: _Run, deadline: float) -> None:
    """Require observed collection after dropping the hold."""
    if run.held and run.bus:
        async with asyncio.timeout(run.receipt.remaining(deadline)):
            await run.held.release()
            while not await run.bus.absent(run.receipt.record.unit):
                await asyncio.sleep(0.05)
            run.receipt.record = dc.replace(run.receipt.record, cleaned=True)


async def _reap(receipt: _Receipt, running: launcher.Running, deadline: float) -> None:
    """Retain a completed status even after a manager failure."""
    try:
        async with asyncio.timeout(receipt.remaining(deadline - 2)):
            status = await asyncio.shield(running.task)
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - preserve manager evidence
        receipt.error("launcher", exc)
        running.task.cancel()
        await asyncio.wait({running.task}, timeout=0.5)
        status = running.recorder.settled_exit_code
    receipt.record = dc.replace(receipt.record, status=status)
    if running.task.done():
        receipt.save()  # Release the reference even if status publication fails.
