"""Own a single submission, retaining authority until evidence is harvested."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses as dc
import time
import typing as typ
from pathlib import Path

from . import journal, launcher, manager, storage
from .decisions import Progress, Request
from .manager import controls as _controls
from .models import Callbacks, ScopeEvidence

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from rust_prover_tools.supervision.models import OutputLine

    from .models import Cancellation, Classifier, Observer, ScopeAttempt
    from .policy import ScopePolicy


_TERMINAL = {"inactive", "failed"}
_POLL = 0.05


@dc.dataclass
class _Run:
    """Mutable operation state never escapes to a caller or another attempt."""

    path: Path
    record: ScopeEvidence
    observer: Observer | None = None
    classify: Classifier | None = None
    cancellation: Cancellation | None = None
    bus: manager.Manager | None = None
    held: manager.Held | None = None
    running: launcher.Running | None = None
    capture: typ.TextIO | None = None
    cancelled: bool = False
    released: bool = False
    sampled: bool = False

    def progress(self) -> Progress:
        """Project the latest durable identity and submission knowledge."""
        r = self.record
        return Progress(
            submitted=r.submitted, known=bool(r.invocation), diagnostic=r.diagnostic
        )

    def error(self, stage: str, exc: BaseException) -> None:
        """Do not serialize exceptions that could include payload or environment."""
        issue = f"{stage}: {type(exc).__name__}"
        if issue not in self.record.errors:
            self.record = dc.replace(self.record, errors=(*self.record.errors, issue))

    def save(self) -> bool:
        """Preserve the live observations on publication failure."""
        try:
            storage.publish(self.path, self.record)
        except OSError as exc:
            self.error("receipt", exc)
            return False
        return True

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

    def write_capture(self, line: OutputLine) -> None:
        """Flush the capture independently of caller observation."""
        if self.capture:
            try:
                self.capture.write(f"{line.stream} {line.text}\n")
                self.capture.flush()
            except OSError as exc:
                self.error("capture", exc)

    def stopping(self) -> bool:
        """Record the first local signal independently of manager attribution."""
        if self.record.stops.request:
            return True
        try:
            request = self.cancelled or (self.cancellation and self.cancellation())
        except Exception as exc:  # ruff: ignore[blind-except] - stop when the caller fails
            self.error("cancellation", exc)
            self.cancellation = None
            return True
        if request:
            reason = Request.WATCHDOG if request == Request.WATCHDOG else Request.CANCEL
            self.record = dc.replace(
                self.record,
                stops=self.record.stops.observe(reason),
                interrupted=reason == Request.CANCEL,
            )
        return bool(request or self.record.errors)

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
                if self.stopping():
                    return False
                if running.task.done():
                    raise ConnectionError
                await asyncio.wait({peer, running.task}, timeout=_POLL)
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
        if facts.state != "active":
            message = "scope is not active"
            raise RuntimeError(message)
        controllers, memory = _controls(facts)
        self.record.policy.verify(facts.settings, controllers)
        self.record = dc.replace(
            self.record, invocation=facts.invocation, unit_memory_bytes=memory
        )
        if self.save() and not self.stopping():
            running.release(facts.group)
            self.released = True

    def _launch(self, item: ScopeAttempt) -> launcher.Running:
        """Only a synchronous exception guarantees no task was scheduled."""
        r = self.record
        identity = (r.unit, r.token)
        try:
            return launcher.start(item, r.policy, identity=identity, on_line=self.line)
        except Exception:
            self.record = dc.replace(r, submitted=False)
            raise

    async def execute(self, item: ScopeAttempt) -> None:
        """Bound setup and monitoring independently of the final cleanup allowance."""
        if self.stopping():
            return
        async with asyncio.timeout(10):
            self.bus = await manager.connect()
            if self.stopping():
                return
            self.record = dc.replace(self.record, submitted=True)
            if self.progress().launch(published=self.save()) == "abort":
                self.record = dc.replace(self.record, submitted=False)
                return
            self.running = self._launch(item)
            await self.consent(self.running)
        if self.released and self.held:
            await self.monitor(self.running, self.held)

    def _runtime(self) -> float:
        """Return the monitoring allowance in event-loop seconds."""
        return self.record.policy.runtime_us / 1e6 + self._grace() + 3

    def _grace(self) -> float:
        """Use the same stop allowance for monitoring and settlement."""
        return self.record.policy.grace_us / 1e6

    async def monitor(self, running: launcher.Running, held: manager.Held) -> None:
        """Reserve settlement time for cleanup, including redirected descendants."""
        async with asyncio.timeout(self._runtime()):
            while not await self._finished(running, held):
                await asyncio.sleep(_POLL)

    async def _finished(self, running: launcher.Running, held: manager.Held) -> bool:
        """Observe one turn, giving earlier attributable events precedence."""
        before = self.record
        stopping = self.stopping()
        if self.record.stops.request == Request.WATCHDOG:
            await self._sample(before)
        if stopping:
            return True
        state = (await held.read()).state
        if state == "deactivating" and not self.sampled:
            self.sampled = True
            await self._sample(before)
        if not running.task.done():
            return False
        running.task.result()
        return state in _TERMINAL

    async def _sample(self, before: ScopeEvidence) -> None:
        """Bound live attribution to this turn without inventing terminal times."""
        cutoff = time.monotonic_ns() // 1000
        live = await journal.collect(dc.replace(before, inactive_us=cutoff))
        stops = live.stops.observe(self.record.stops.request)
        self.record = dc.replace(self.record, stops=stops)

    def should_stop(self) -> bool:
        """Stop an active workload after lost consent or cancellation."""
        return not self.released or self.stopping()

    async def _terminal(self, held: manager.Held) -> manager.Snapshot:
        """Wait for descendants, stopping only on a failed or interrupted path."""
        requested = False
        while (facts := await held.read()).state not in _TERMINAL:
            stopping = not requested and self.should_stop()
            if self.progress().active(stopping=stopping, requested=requested) == "stop":
                requested = True
                if storage.reserve(self.path, "stop.requested"):
                    await held.stop()
            await asyncio.sleep(_POLL)
        return facts

    async def harvest(self, held: manager.Held) -> None:
        """Persist the terminal observation before a possible failed-state reset."""
        facts = await self._terminal(held)
        self.record = dc.replace(
            self.record,
            invocation=facts.invocation,
            manager=facts.result or None,
            active_us=facts.active_us,
            inactive_us=facts.inactive_us,
            stops=self.record.stops.observe(oom=facts.result == "oom-kill"),
        )
        self.record = await journal.collect(self.record)
        action = self.progress().terminal(
            failed=facts.state == "failed", published=self.save()
        )
        if action == "reset" and storage.reserve(self.path, "reset.requested"):
            await held.reset()

    async def reconcile(self) -> None:
        """Keep querying until a late submission arrives or uncertainty remains."""
        if self.progress().reconcile() == "clean":
            self.record = dc.replace(self.record, cleaned=True)
            return
        while not (held := await self.acquire()):
            if self.progress().absent() == "clean":
                self.record = dc.replace(self.record, cleaned=True)
                return
            await asyncio.sleep(_POLL)
        await self.harvest(held)

    async def settle(self) -> None:
        """Reserve time for release, independent of the nominal runtime."""
        if self.running:
            self.running.close()
        if self.cancelled:
            self.stopping()
        deadline = asyncio.get_running_loop().time() + 10 + self._grace()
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
                    await asyncio.sleep(_POLL)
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
            self.stopping()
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


async def _drive(run: _Run, item: ScopeAttempt) -> ScopeEvidence:
    """Arm settlement before launch, including failure before first output."""
    try:
        await run.execute(item)
    except Exception as exc:  # ruff: ignore[blind-except] - transport or caller failure
        run.error("execution", exc)
    if not run.released:
        run.record = dc.replace(run.record, setup_failed=not run.record.interrupted)
    return await run.finish()


async def run_scoped(
    attempt: ScopeAttempt, policy: ScopePolicy, **callbacks: typ.Unpack[Callbacks]
) -> ScopeEvidence:
    """Run exactly one proof, deferring task cancellation through settlement."""
    if callbacks.keys() - Callbacks.__annotations__.keys():
        message = "unknown scope callback"
        raise TypeError(message)
    record = storage.prepare(attempt, policy)
    run = _Run(
        attempt.directory / "scope.json",
        record,
        callbacks.get("observer"),
        callbacks.get("classify"),
        callbacks.get("cancellation"),
    )
    with Path(record.capture).open("a", encoding="utf-8") as capture:
        run.capture = capture
        return await _shield(run, _drive(run, attempt))


async def _shield(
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


async def recover_scope(receipt: Path) -> ScopeEvidence:
    """Reacquire a matching identity without replaying the launch."""
    record = storage.load(receipt)
    if record.cleaned:
        return record
    run = _Run(receipt, record)
    return await _shield(run, _recover(run))


async def _recover(run: _Run) -> ScopeEvidence:
    """Acquire authority inside the shield so interruption cannot abandon it."""
    if run.progress().reconcile() == "acquire":
        try:
            async with asyncio.timeout(5):
                run.bus = await manager.connect()
        except Exception as exc:  # ruff: ignore[blind-except] - preserve receipt on unknown connection
            run.error("reconnect", exc)
            return run.record
    return await run.finish()
