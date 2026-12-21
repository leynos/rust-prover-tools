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

from . import launcher, manager
from .cancellation import _Cancellation
from .decisions import Action, ManagerResult, Progress, Request
from .execution import drive as _drive
from .execution import shield as _shield
from .manager import controls as _controls
from .models import Callbacks, ScopeEvidence
from .ports import _Ports

if typ.TYPE_CHECKING:
    from rust_prover_tools.supervision.models import OutputLine

    from .models import Classifier, Observer, ScopeAttempt
    from .policy import ScopePolicy


_LOG = logging.getLogger(__name__)


@dc.dataclass
class _Run(_Cancellation):
    """Mutable operation state never escapes to a caller or another attempt."""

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

    async def wait_for_peer(self, running: launcher.Running) -> bool:
        """Wait for an authenticated peer while checking cancellation."""
        peer = asyncio.create_task(running.peer())
        try:
            while not peer.done():
                if self.poll_cancellation():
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

    async def consent(self, running: launcher.Running) -> None:
        """Withhold execution until settings and membership agree with the receipt."""
        if not await self.wait_for_peer(running):
            return
        held = await self.acquire()
        if held is None:
            message = "helper has no loaded scope"
            raise RuntimeError(message)
        facts = await held.read()
        if manager.phase(facts.state) is not manager.Phase.LIVE:
            message = "scope is not active"
            raise RuntimeError(message)
        controllers, memory = _controls(facts)
        manager.Settings(self.record.policy).verify(facts.settings, controllers)
        self.record = dc.replace(
            self.record, invocation=facts.invocation, unit_memory_bytes=memory
        )
        if self.save() and not self.poll_cancellation():
            running.release(facts.group)
            self.released = True
            self.event("consent")

    def _launch(self, item: ScopeAttempt) -> launcher.Running:
        """Only a synchronous exception guarantees no task was scheduled."""
        r = self.record
        identity = (r.unit, r.token)
        try:
            return self.ports.launch(
                item, r.policy, identity=identity, output=launcher._Output(self.line)
            )
        except Exception:
            self.record = dc.replace(r, submitted=False)
            raise

    async def execute(self, item: ScopeAttempt) -> None:
        """Bound setup and monitoring independently of the final cleanup allowance."""
        if self.poll_cancellation():
            return
        async with asyncio.timeout(10):
            self.bus = await self.ports.connect()
            if self.poll_cancellation():
                return
            self.record = dc.replace(self.record, submitted=True)
            if self.progress().launch(published=self.save()) is Action.ABORT:
                self.record = dc.replace(self.record, submitted=False)
                return
            self.event("launch")
            self.running = self._launch(item)
            await self.consent(self.running)
        if self.released and self.held:
            await self.monitor(self.running, self.held)

    def _runtime(self) -> float:
        """Return the monitoring allowance in event-loop seconds."""
        p = self.record.policy
        return (p.runtime_us + p.grace_us) / 1e6 + 3

    async def monitor(self, running: launcher.Running, held: manager.Held) -> None:
        """Reserve settlement time for cleanup, including redirected descendants."""
        async with asyncio.timeout(self._runtime()):
            while not await self._poll_monitor(running, held):
                await asyncio.sleep(0.05)

    async def _poll_monitor(
        self, running: launcher.Running, held: manager.Held
    ) -> bool:
        """Observe one turn, giving earlier attributable events precedence."""
        before = self.record
        stopping = self.poll_cancellation()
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

    async def _settle_unit(self, held: manager.Held) -> manager.Snapshot:
        """Wait for descendants, stopping only on a failed or interrupted path."""
        requested = False
        while (
            manager.phase((facts := await held.read()).state)
            is not manager.Phase.TERMINAL
        ):
            stopping = not requested and self.request_cleanup()
            if (
                self.progress().active(stopping=stopping, requested=requested)
                is Action.STOP
            ):
                requested = True
                self.save()
                if self.ports.reserve(self.path, "stop.requested"):
                    self.event("stop")
                    await held.stop()
            await asyncio.sleep(0.05)
        return facts

    async def harvest(self, held: manager.Held) -> None:
        """Persist the terminal observation before a possible failed-state reset."""
        facts = await self._settle_unit(held)
        self.record = dc.replace(
            self.record,
            invocation=facts.invocation,
            manager=facts.result or None,
            active_us=facts.active_us,
            inactive_us=facts.inactive_us,
            stops=self.record.stops.observe(oom=facts.result_kind is ManagerResult.OOM),
        )
        self.record = await self.ports.collect(self.record)
        self.event(str(self.record.stops.cause or "harvest"))
        action = self.progress().terminal(failed=facts.failed, published=self.save())
        if action is Action.RESET and self.ports.reserve(self.path, "reset.requested"):
            self.event("reset")
            await held.reset()

    async def reconcile(self) -> None:
        """Keep querying until a late submission arrives or uncertainty remains."""
        if self.progress().reconcile() is Action.CLEAN:
            self.record = dc.replace(self.record, cleaned=True)
            return
        while not (held := await self.acquire()):
            if self.progress().absent() is Action.CLEAN:
                self.record = dc.replace(self.record, cleaned=True)
                return
            await asyncio.sleep(0.05)
        await self.harvest(held)

    async def settle(self) -> None:
        """Reserve time for release, independent of the nominal runtime."""
        if self.running:
            self.running.close()
        if self.cancelled:
            self.poll_cancellation()
        deadline = (
            asyncio.get_running_loop().time() + 10 + (self.record.policy.grace_us / 1e6)
        )
        try:
            async with asyncio.timeout_at(deadline - 3):
                await self.reconcile()
        except Exception as exc:  # ruff: ignore[blind-except] - boundary retains incomplete evidence
            self.error("settlement", exc)
        await self.reap(deadline)
        if self.running and self.running.task.done():
            self.save()
        await self.unload(deadline)

    async def unload(self, deadline: float) -> None:
        """Require observed collection after dropping the hold."""
        if self.held and self.bus:
            async with asyncio.timeout_at(deadline):
                await self.held.release()
                while not await self.bus.absent(self.record.unit):
                    await asyncio.sleep(0.05)
                self.record = dc.replace(self.record, cleaned=True)

    async def reap(self, deadline: float) -> None:
        """Retain a completed status even after a manager failure."""
        if self.running:
            try:
                async with asyncio.timeout_at(deadline - 2):
                    status = await asyncio.shield(self.running.task)
                self.record = dc.replace(self.record, status=status)
            except Exception as exc:  # ruff: ignore[blind-except] - preserve manager evidence
                self.error("launcher", exc)
                self.running.task.cancel()
                await asyncio.wait({self.running.task}, timeout=0.5)
                status = self.running.recorder.settled_exit_code
                self.record = dc.replace(self.record, status=status)

    async def finish(self) -> ScopeEvidence:
        """Revoke the hold, even when finalization fails."""
        try:
            await self.settle()
        except Exception as exc:  # ruff: ignore[blind-except] - record cleanup uncertainty
            self.error("release", exc)
        finally:
            if self.bus:
                self.bus.close()
        self.classify_result()
        if self.cancelled:
            self.poll_cancellation()
        # A stale recovery has no authority to replace the original generation.
        if any((self.capture is not None, self.record.cleaned, self.held)):
            self.save()
        return self.record

    def classify_result(self) -> None:
        """Give the adapter the finished observation and termination evidence."""
        if self.classify and self.released:
            try:
                observation = self.observer.finish() if self.observer else None
                verdict = self.classify(observation, self.record)
                self.record = dc.replace(self.record, verifier=verdict)
            except Exception as exc:  # ruff: ignore[blind-except] - external classifier
                self.error("classification", exc)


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
    run = _Run(receipt, record, ports=ports)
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
