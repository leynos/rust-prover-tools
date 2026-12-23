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
        _publish_interruption(run)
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
        run.error("execution", exc)
    if not run.released:
        run.record = dc.replace(run.record, setup_failed=not run.record.interrupted)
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
    if run.save() and not _record_cancellation(run):
        running.release(group)
        run.released = True
        run.event("consent")


def _launch(run: _Run, item: ScopeAttempt) -> launcher.Running:
    """Only a synchronous exception guarantees no task was scheduled."""
    r = run.record
    identity = (r.unit, r.token)
    try:
        inputs = launcher._LaunchInputs(run.line, priority=run.ports.priority)
        return run.ports.launch(item, r.policy, identity=identity, inputs=inputs)
    except Exception:
        run.record = dc.replace(r, submitted=False)
        raise


async def _execute(run: _Run, item: ScopeAttempt) -> None:
    """Bound setup and monitoring independently of the final cleanup allowance."""
    if _record_cancellation(run):
        return
    async with asyncio.timeout(10):
        run.bus = await run.ports.connect()
        if _record_cancellation(run):
            return
        if not _publish_intent(run):
            return
        run.event("launch")
        run.running = _launch(run, item)
        await _consent(run, run.running)
    if run.released and run.held:
        await run.monitor(run.running, run.held)


def _classify_result(run: _Run) -> None:
    """Give the adapter the finished observation and termination evidence."""
    if run.classify and run.released:
        try:
            observation = run.observer.finish() if run.observer else None
            verdict = run.classify(observation, run.record)
            run.record = dc.replace(run.record, verifier=verdict)
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - external classifier
            run.error("classification", exc)


def _publish_interruption(run: _Run) -> None:
    """Never overwrite the original receipt on an unverified recovery."""
    may_publish = run.capture is not None or run.record.cleaned
    if may_publish and not run.record.interrupted:
        run.record = dc.replace(run.record, interrupted=True)
        run.save()  # Preserve cancellation even on a failed final write.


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
    controllers, memory = run.ports.controls(facts)
    manager.Settings(run.record.policy).verify(facts.settings, controllers)
    run.record = dc.replace(
        run.record, invocation=facts.invocation, unit_memory_bytes=memory
    )
    return facts.group


def _publish_intent(run: _Run) -> bool:
    """Rollback local submission intent when the receipt cannot authorize launch."""
    run.record = dc.replace(run.record, submitted=True)
    published = run.save()
    if run.progress().launch(published=published) is Action.ABORT:
        run.record = dc.replace(run.record, submitted=False)
        return False
    return True


async def _await_settlement(task: asyncio.Task[ScopeEvidence]) -> None:
    """Repeated caller cancellations must not cancel the original operation."""
    while not task.done():
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.shield(task)
