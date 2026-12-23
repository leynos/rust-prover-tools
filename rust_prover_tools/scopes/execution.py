"""Shield one coordinator settlement while repeated caller cancellation arrives.

The lifecycle supplies the operation and owns the receipt after completion.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses as dc
import typing as typ

from . import launcher, manager
from .cancellation import _record_cancellation
from .decisions import Action

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from .lifecycle import _Run
    from .models import ScopeAttempt, ScopeEvidence
    from .storage import _Receipt


async def shield(
    run: _Run, operation: cabc.Coroutine[object, object, ScopeEvidence]
) -> ScopeEvidence:
    """Finish one bounded settlement despite repeated caller cancellation.

    Parameters
    ----------
    run : _Run
        Coordinator state whose cancellation and receipt are updated.
    operation : Coroutine[object, object, ScopeEvidence]
        Settlement coroutine to shield until it completes.

    Returns
    -------
    ScopeEvidence
        Final settlement evidence after the operation completes.

    Raises
    ------
    asyncio.CancelledError
        Sets run.cancelled and re-raises after settlement. The interrupted flag
        is published only while capture remains open or after cleanup succeeds.
    """
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        run.cancelled = True
        await _await_settlement(task)
        _publish_interruption(run.receipt)
        raise


async def drive(run: _Run, item: ScopeAttempt) -> ScopeEvidence:
    """Run an attempt and settle it even when execution fails before output.

    Parameters
    ----------
    run : _Run
        Coordinator responsible for launch and settlement state.
    item : ScopeAttempt
        Command and private destination for this attempt.

    Returns
    -------
    ScopeEvidence
        Execution exceptions are recorded under ``execution``. An unreleased
        attempt has setup_failed set unless it was interrupted.

    Raises
    ------
    asyncio.CancelledError
        Direct cancellation of the operation propagates. The caller normally
        shields this operation so it can settle first.
    """
    try:
        await _execute(run, item)
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - transport or caller failure
        run.receipt.error("execution", exc)
    if not run.released:
        r = run.receipt.record
        run.receipt.record = dc.replace(r, setup_failed=not r.interrupted)
    return await run.finish()


async def _wait_for_peer(run: _Run, running: launcher.Running) -> bool:
    """Wait for an authenticated peer while checking cancellation."""
    peer = asyncio.create_task(running.peer())
    try:
        while not peer.done():
            if _record_cancellation(run):
                return False
            if running.task.done():
                raise ConnectionError
            await asyncio.wait({peer, running.task}, timeout=0.05)
        await peer
        return True
    finally:
        if not peer.done():
            peer.cancel()
            await asyncio.gather(peer, return_exceptions=True)


async def _consent(run: _Run, running: launcher.Running) -> None:
    """Withhold execution until settings and membership agree with the receipt."""
    if not await _wait_for_peer(run, running):
        return
    group = await _acquire_and_verify_member(run)
    if run.receipt.save() and not _record_cancellation(run):
        running.release(group)
        run.released = True
        run.receipt.event("consent")


def _launch(run: _Run, item: ScopeAttempt) -> launcher.Running:
    """Only a synchronous exception guarantees no task was scheduled."""
    r = run.receipt.record
    ports = run.receipt.ports
    try:
        inputs = launcher._LaunchInputs(run.line, priority=ports.priority)
        return ports.launch(item, r.policy, identity=(r.unit, r.token), inputs=inputs)
    except Exception:
        run.receipt.record = dc.replace(r, submitted=False)
        raise


async def _execute(run: _Run, item: ScopeAttempt) -> None:
    """Bound setup and monitoring independently of the final cleanup allowance."""
    if _record_cancellation(run):
        return
    async with asyncio.timeout(10):
        run.bus = await run.receipt.ports.connect()
        if _record_cancellation(run) or not _publish_intent(run.receipt):
            return
        run.receipt.event("launch")
        run.running = _launch(run, item)
        await _consent(run, run.running)
    if run.released and run.held:
        await run.monitor(run.running, run.held)


def _classify_result(run: _Run) -> None:
    """Give the adapter the finished observation and termination evidence."""
    if run.classify and run.released:
        try:
            observation = run.observer.finish() if run.observer else None
            verdict = run.classify(observation, run.receipt.record)
            run.receipt.record = dc.replace(run.receipt.record, verifier=verdict)
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - external classifier
            run.receipt.error("classification", exc)


def _publish_interruption(receipt: _Receipt) -> None:
    """Never overwrite the original receipt on an unverified recovery."""
    may_publish = receipt.capture is not None or receipt.record.cleaned
    if may_publish and not receipt.record.interrupted:
        receipt.record = dc.replace(receipt.record, interrupted=True)
        receipt.save()  # Preserve cancellation even on a failed final write.


async def _acquire_and_verify_member(run: _Run) -> str:
    """Capture the verified incarnation and return its expected cgroup."""
    held = await run.acquire()
    if held is None:
        message = "helper has no loaded scope"
        raise RuntimeError(message)
    facts = await held.read()
    if manager.phase(facts.state) is not manager.Phase.LIVE:
        message = "scope is not active"
        raise RuntimeError(message)
    receipt = run.receipt
    controllers, memory = receipt.ports.controls(facts)
    manager.Settings(receipt.record.policy).verify(facts.settings, controllers)
    receipt.record = dc.replace(
        receipt.record, invocation=facts.invocation, unit_memory_bytes=memory
    )
    return facts.group


def _publish_intent(receipt: _Receipt) -> bool:
    """Rollback local submission intent when the receipt cannot authorize launch."""
    receipt.record = dc.replace(receipt.record, submitted=True)
    published = receipt.save()
    if receipt.progress().launch(published=published) is Action.ABORT:
        receipt.record = dc.replace(receipt.record, submitted=False)
        return False
    return True


async def _await_settlement(task: asyncio.Task[ScopeEvidence]) -> None:
    """Repeated caller cancellations must not cancel the original operation."""
    while not task.done():
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.shield(task)
