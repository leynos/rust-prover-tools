"""Own a single submission, retaining authority until evidence is harvested."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses as dc
import secrets
import time
import typing as typ
from pathlib import Path

from . import journal, launcher, manager, storage
from .decisions import Request
from .manager import controls as _controls
from .models import ScopeEvidence

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from rust_prover_tools.supervision.models import OutputLine

    from .decisions import Verifier
    from .models import Observer, ScopeAttempt
    from .policy import ScopePolicy


type Classifier = cabc.Callable[[object, ScopeEvidence], Verifier | None]
type Cancellation = cabc.Callable[[], bool | Request]
_TERMINAL = {"inactive", "failed"}
_POLL = 0.05


def _boot() -> str:
    """Bind the time window to the local boot."""
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()


def _prepare(item: ScopeAttempt, policy: ScopePolicy) -> ScopeEvidence:
    """Reserve a private destination and durable identity before any submission."""
    item.directory.mkdir(mode=0o700)
    storage.sync_directory(item.directory.parent)
    capture = item.directory.absolute() / "output.log"
    capture.touch(mode=0o600, exist_ok=False)
    record = ScopeEvidence(
        run=item.run,
        ordinal=item.ordinal,
        unit=f"proof-{secrets.token_hex(16)}.scope",
        token=secrets.token_hex(24),
        policy=policy,
        diagnostic=item.diagnostic,
        capture=str(capture),
        started_us=time.monotonic_ns() // 1000,
        boot=_boot(),
    )
    storage.publish(item.directory / "scope.json", record)
    return record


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

    async def execute(self, item: ScopeAttempt) -> None:
        """Bound setup and monitoring independently of the final cleanup allowance."""
        if self.stopping():
            return
        async with asyncio.timeout(10):
            self.bus = await manager.connect()
            if self.stopping():
                return
            self.record = dc.replace(self.record, submitted=True)
            if not self.save():
                self.record = dc.replace(self.record, submitted=False)
                return
            r = self.record
            self.running = launcher.start(
                item, r.policy, identity=(r.unit, r.token), on_line=self.line
            )
            await self.consent(self.running)
        if self.released and self.held:
            await self.monitor(self.running, self.held)

    async def monitor(self, running: launcher.Running, held: manager.Held) -> None:
        """Reserve settlement time for cleanup, including redirected descendants."""
        policy = self.record.policy
        async with asyncio.timeout((policy.runtime_us + policy.grace_us) / 1e6 + 3):
            while not self.stopping():
                if running.task.done():
                    running.task.result()
                    if (await held.read()).state in _TERMINAL:
                        return
                await asyncio.sleep(_POLL)

    def should_stop(self) -> bool:
        """Stop an active workload after lost consent or cancellation."""
        return not self.released or self.stopping()

    async def harvest(self, held: manager.Held) -> None:
        """Wait for descendants, stopping only on a failed or interrupted path."""
        requested = False
        while (facts := await held.read()).state not in _TERMINAL:
            if not requested and self.should_stop():
                requested = True
                await held.stop()
            await asyncio.sleep(_POLL)
        self.record = dc.replace(
            self.record,
            invocation=facts.invocation,
            manager=facts.result or None,
            active_us=facts.active_us,
            inactive_us=facts.inactive_us,
            stops=self.record.stops.observe(oom=facts.result == "oom-kill"),
        )
        self.record = await journal.collect(self.record)
        diagnostic_failure = self.record.diagnostic and facts.state == "failed"
        if self.save() and diagnostic_failure:
            await held.reset()

    async def reconcile(self) -> None:
        """Keep querying until a late submission arrives or uncertainty remains."""
        if not self.record.submitted:
            self.record = dc.replace(self.record, cleaned=True)
            return
        while not (held := await self.acquire()):
            if self.record.invocation:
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
        deadline = (
            asyncio.get_running_loop().time() + 10 + self.record.policy.grace_us / 1e6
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


class Callbacks(typ.TypedDict, total=False):
    """Optional keyword-only ports for a single invocation."""

    observer: Observer | None
    classify: Classifier | None
    cancellation: Cancellation | None


async def run_scoped(
    attempt: ScopeAttempt, policy: ScopePolicy, **callbacks: typ.Unpack[Callbacks]
) -> ScopeEvidence:
    """Run exactly one proof, deferring task cancellation through settlement."""
    if callbacks.keys() - Callbacks.__annotations__.keys():
        message = "unknown scope callback"
        raise TypeError(message)
    record = _prepare(attempt, policy)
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
    if run.record.submitted:
        try:
            async with asyncio.timeout(5):
                run.bus = await manager.connect()
        except Exception as exc:  # ruff: ignore[blind-except] - preserve receipt on unknown connection
            run.error("reconnect", exc)
            return run.record
    return await run.finish()
