"""Coordinate launch, consent, stop and bounded settlement for a single attempt.

Await run_scoped for a fresh attempt or recover_scope for an existing receipt.
Storage owns receipt and capture failures, while manager owns unit authority.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses as dc
import logging
import typing as typ
from pathlib import Path

from rust_prover_tools.observability import operation_span

from . import launcher, manager, settlement
from .cancellation import _record_cancellation
from .decisions import Action, Request
from .execution import _classify_result
from .execution import drive as _drive
from .execution import shield as _shield
from .models import Callbacks, ScopeEvidence
from .ports import _Ports, _Runtime
from .storage import _Receipt, _recovery_lock

if typ.TYPE_CHECKING:
    from rust_prover_tools.supervision.models import OutputLine

    from .models import Cancellation, Classifier, Observer, ScopeAttempt
    from .policy import ScopePolicy


_LOG = logging.getLogger(__name__)


@dc.dataclass
class _Run:
    """Mutable operation state never escapes to a caller or another attempt."""

    receipt: _Receipt
    runtime: _Runtime
    released: bool = False
    cancelled: bool = False
    recovering: bool = False
    cancellation: Cancellation | None = None
    observer: Observer | None = None
    classify: Classifier | None = None
    bus: manager.Manager | None = None
    held: manager.Held | None = None
    running: launcher.Running | None = None
    sampled: bool = False

    def line(self, line: OutputLine) -> None:
        """Keep draining both pipes even when one evidence sink breaks."""
        self.receipt.capture.write(line, self.receipt)
        if self.observer is None:
            return
        try:
            self.observer.line(line)
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - isolate caller callbacks
            self.receipt.error("observer", exc)
            self.observer = None

    async def acquire(self) -> manager.Held | None:
        """Allow a late unit after an unacknowledged submission."""
        if self.bus and not self.held:
            r = self.receipt.record
            self.held = await self.bus.acquire(r.unit, r.token, r.invocation)
        return self.held

    def _runtime(self) -> float:
        """Return the monitoring allowance in event-loop seconds."""
        p = self.receipt.record.policy
        return (p.runtime_us + p.grace_us) / 1e6 + 3

    async def monitor(self, running: launcher.Running, held: manager.Held) -> None:
        """Reserve settlement time for cleanup, including redirected descendants."""
        async with asyncio.timeout(self._runtime()):
            while not await self._observe_and_record(running, held):
                await asyncio.sleep(0.05)

    async def _observe_and_record(
        self, running: launcher.Running, held: manager.Held
    ) -> bool:
        """Observe one turn, giving earlier attributable events precedence."""
        before = self.receipt.record
        stopping = _record_cancellation(self)
        if self.receipt.record.stops.request == Request.WATCHDOG:
            await self._collect_live(before)
        if stopping:
            return True
        state = (await held.read()).state
        if manager.phase(state) is manager.Phase.STOPPING and not self.sampled:
            self.sampled = True
            await self._collect_live(before)
        if not running.task.done():
            return False
        running.task.result()
        return manager.phase(state) is manager.Phase.TERMINAL

    async def _collect_live(self, before: ScopeEvidence) -> None:
        """Bound live attribution to this turn without inventing terminal times."""
        cutoff = self.receipt.files.clock() // 1000
        live = await self.runtime.collect(dc.replace(before, inactive_us=cutoff))
        stops = live.stops.observe(self.receipt.record.stops.request)
        self.receipt.merge_journal(dc.replace(live, stops=stops))

    async def finish(self) -> ScopeEvidence:
        """Revoke the hold, even when finalization fails."""
        try:
            await settlement.settle(self)
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - record cleanup uncertainty
            self.receipt.error("release", exc)
        finally:
            if self.bus:
                self.bus.close()
        _classify_result(self)
        if self.cancelled:
            _record_cancellation(self)
        # A stale recovery has no authority to replace the original generation.
        receipt = self.receipt
        if any((receipt.capture.stream is not None, receipt.record.cleaned, self.held)):
            receipt.save()  # The caller still receives the in-memory error.
        return receipt.record


async def run_scoped(
    attempt: ScopeAttempt, policy: ScopePolicy, **callbacks: typ.Unpack[Callbacks]
) -> ScopeEvidence:
    """Run exactly one proof, deferring task cancellation through settlement.

    Parameters
    ----------
    attempt : ScopeAttempt
        Literal command and fresh private evidence directory.
    policy : ScopePolicy
        Finite runtime, grace and optional resource limits.
    **callbacks : Callbacks
        Optional observer, classifier and cancellation predicate.

    Returns
    -------
    ScopeEvidence
        Independent launcher, verifier, manager and cleanup observations.

    Raises
    ------
    TypeError
        A callback name is not supported by this library.
    OSError
        Initial evidence destination cannot be created or opened.
    asyncio.CancelledError
        Caller cancellation, propagated after bounded settlement and attempted
        receipt publication. Storage failure can prevent publication.
    """
    return await _run_scoped(_Ports(), attempt, policy, **callbacks)


async def _run_scoped(
    ports: _Ports,
    attempt: ScopeAttempt,
    policy: ScopePolicy,
    **callbacks: typ.Unpack[Callbacks],
) -> ScopeEvidence:
    """Bind the execution environment once for a fresh attempt."""
    if callbacks.keys() - Callbacks.__annotations__.keys():
        message = "unknown scope callback"
        raise TypeError(message)
    record = ports.files.prepare(attempt, policy)
    receipt = _Receipt(attempt.directory / "scope.json", record, ports.files)
    run = _Run(receipt, ports.runtime, **callbacks)
    with operation_span(_LOG, "scope.run"), contextlib.ExitStack() as stack:
        receipt.capture.stream = stack.enter_context(
            ports.runtime.open_capture(Path(record.capture), "a", encoding="utf-8")
        )
        try:
            await _shield(run, _drive(run, attempt))
        finally:
            receipt.capture.close(stack, receipt)
    return run.receipt.record


async def recover_scope(receipt: Path) -> ScopeEvidence:
    """Reacquire a matching identity without replaying the launch.

    Parameters
    ----------
    receipt : Path
        Original private scope.json with its dispatch markers alongside it.

    Returns
    -------
    ScopeEvidence
        The loaded record unchanged if cleanup is already confirmed. Otherwise,
        reconciled observations or an explicitly unresolved attempt.

    Raises
    ------
    OSError, ValueError
        The receipt is unreadable or has an invalid schema.
    TimeoutError
        Another recovery holds the attempt directory lock for 30 seconds.
    KeyError, TypeError
        A required field is missing or the receipt shape is incompatible.
    asyncio.CancelledError
        Caller cancellation after the recovery settlement.
    """
    return await _recover_scope(_Ports(), receipt)


async def _recover_scope(ports: _Ports, receipt: Path) -> ScopeEvidence:
    """Use one environment throughout reconciliation."""
    async with _recovery_lock(receipt):
        record = ports.files.load(receipt)
        if record.cleaned:
            return record
        run = _Run(
            _Receipt(receipt, record, ports.files), ports.runtime, recovering=True
        )
        with operation_span(_LOG, "scope.recover"):
            return await _shield(run, _recover(run))


async def _recover(run: _Run) -> ScopeEvidence:
    """Acquire authority inside the shield so interruption cannot abandon it."""
    if run.receipt.progress().reconcile() is Action.ACQUIRE:
        try:
            async with asyncio.timeout(5):
                run.bus = await run.runtime.connect()
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - preserve receipt on unknown connection
            run.receipt.event("recovery-refused")
            run.receipt.error("reconnect", exc)
            return run.receipt.record
    return await run.finish()
