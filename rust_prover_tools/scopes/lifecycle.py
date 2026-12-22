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

from rust_prover_tools.observability import log_event, operation_span

from . import launcher, manager, settlement
from .cancellation import _record_cancellation
from .decisions import Action, Progress, Request
from .execution import _classify_result
from .execution import drive as _drive
from .execution import shield as _shield
from .manager import controls as _controls
from .models import Callbacks, ScopeEvidence
from .ports import _Ports
from .storage import _Receipt

if typ.TYPE_CHECKING:
    from rust_prover_tools.supervision.models import OutputLine

    from .models import Cancellation, Classifier, Observer, ScopeAttempt
    from .policy import ScopePolicy


_LOG = logging.getLogger(__name__)


@dc.dataclass
class _Run(_Receipt):
    """Mutable operation state never escapes to a caller or another attempt."""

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
    ports: _Ports = dc.field(default_factory=_Ports)

    def _publish(self) -> None:
        """Keep publication effects behind the private coordinator ports."""
        self.ports.publish(self.path, self.record)

    def event(self, state: str) -> None:
        """Publish a bounded category without unit identifiers or payloads."""
        log_event(_LOG, "scope.state", state=state, ordinal=self.record.ordinal)

    def progress(self) -> Progress:
        """Project the latest durable identity and submission knowledge."""
        r = self.record
        return Progress(
            submitted=r.submitted, known=bool(r.invocation), diagnostic=r.diagnostic
        )

    def line(self, line: OutputLine) -> None:
        """Keep draining both pipes even when one evidence sink breaks."""
        self.write_capture(line)
        if self.observer is None:
            return
        try:
            self.observer.line(line)
        except Exception as exc:  # ruff: ignore[blind-except] - isolate caller callbacks
            self.error("observer", exc)
            self.observer = None

    async def acquire(self) -> manager.Held | None:
        """Allow a late unit after an unacknowledged submission."""
        if self.bus and not self.held:
            r = self.record
            self.held = await self.bus.acquire(r.unit, r.token, r.invocation)
        return self.held

    @staticmethod
    def controls(facts: manager.Snapshot) -> tuple[set[str], int | None]:
        """Read controllers at the coordinator's selected boundary."""
        return _controls(facts)

    def remaining(self, deadline: float) -> float:
        """Convert an injected monotonic deadline to an event-loop duration."""
        return deadline - self.ports.clock() / 1e9

    def _runtime(self) -> float:
        """Return the monitoring allowance in event-loop seconds."""
        p = self.record.policy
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
        before = self.record
        stopping = _record_cancellation(self)
        if self.record.stops.request == Request.WATCHDOG:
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
        cutoff = self.ports.clock() // 1000
        live = await self.ports.collect(dc.replace(before, inactive_us=cutoff))
        stops = live.stops.observe(self.record.stops.request)
        self.record = dc.replace(self.record, stops=stops)

    async def finish(self) -> ScopeEvidence:
        """Revoke the hold, even when finalization fails."""
        try:
            await settlement.settle(self)
        except Exception as exc:  # ruff: ignore[blind-except] - record cleanup uncertainty
            self.error("release", exc)
        finally:
            if self.bus:
                self.bus.close()
        _classify_result(self)
        if self.cancelled:
            _record_cancellation(self)
        # A stale recovery has no authority to replace the original generation.
        if any((self.capture is not None, self.record.cleaned, self.held)):
            self.save()  # The caller still receives the in-memory error.
        return self.record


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
    if callbacks.keys() - Callbacks.__annotations__.keys():
        message = "unknown scope callback"
        raise TypeError(message)
    ports = _Ports()
    record = ports.prepare(attempt, policy)
    run = _Run(attempt.directory / "scope.json", record, ports=ports, **callbacks)
    with operation_span(_LOG, "scope.run"), contextlib.ExitStack() as stack:
        run.capture = stack.enter_context(
            Path(record.capture).open("a", encoding="utf-8")
        )
        try:
            await _shield(run, _drive(run, attempt))
        finally:
            run.close_capture(stack)
    return run.record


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
    KeyError, TypeError
        A required field is missing or the receipt shape is incompatible.
    asyncio.CancelledError
        Caller cancellation after the recovery settlement.
    """
    ports = _Ports()
    record = ports.load(receipt)
    if record.cleaned:
        return record
    run = _Run(receipt, record, ports=ports, recovering=True)
    with operation_span(_LOG, "scope.recover"):
        return await _shield(run, _recover(run))


async def _recover(run: _Run) -> ScopeEvidence:
    """Acquire authority inside the shield so interruption cannot abandon it."""
    if run.progress().reconcile() is Action.ACQUIRE:
        try:
            async with asyncio.timeout(5):
                run.bus = await run.ports.connect()
        except Exception as exc:  # ruff: ignore[blind-except] - preserve receipt on unknown connection
            run.event("recovery-refused")
            run.error("reconnect", exc)
            return run.record
    return await run.finish()
