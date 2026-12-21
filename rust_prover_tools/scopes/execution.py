"""Shield one coordinator settlement while repeated caller cancellation arrives.

The lifecycle supplies the operation and owns the receipt after completion.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from .lifecycle import _Run
    from .models import ScopeAttempt, ScopeEvidence


async def shield(
    run: _Run, operation: cabc.Coroutine[object, object, ScopeEvidence]
) -> ScopeEvidence:
    """Let one bounded settlement finish despite repeated cancellations."""
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        run.cancelled = True
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(task)
        may_publish = run.capture is not None or run.record.cleaned
        if may_publish and not run.record.interrupted:
            run.record = dc.replace(run.record, interrupted=True)
            run.save()
        raise


async def drive(run: _Run, item: ScopeAttempt) -> ScopeEvidence:
    """Arm settlement before launch, including failure before first output."""
    try:
        await run.execute(item)
    except Exception as exc:  # ruff: ignore[blind-except] - transport or caller failure
        run.error("execution", exc)
    if not run.released:
        run.record = dc.replace(run.record, setup_failed=not run.record.interrupted)
    return await run.finish()
