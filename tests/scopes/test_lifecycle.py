"""Drive the real coordinator with scripted manager and launcher ports."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ
from pathlib import Path
from unittest import mock

import pytest

from rust_prover_tools.scopes import (
    Request,
    ScopeAttempt,
    ScopeEvidence,
    ScopePolicy,
    launcher,
    lifecycle,
    manager,
    recover_scope,
    run_scoped,
    storage,
)
from rust_prover_tools.scopes.ports import _Ports
from rust_prover_tools.supervision.launch_command import LaunchCommand

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from rust_prover_tools.supervision.models import OutputLine


class OpenOptions(typ.TypedDict, total=False):
    """Forward optional Path.open arguments without widening the stream type."""

    encoding: str | None
    errors: str | None
    newline: str | None
    buffering: int


POLICY = ScopePolicy(1000000, 100000)


def attempt(path: Path) -> ScopeAttempt:
    """Use a private per-attempt directory.

    Parameters
    ----------
    path : Path
        Parent directory for this invocation.

    Returns
    -------
    ScopeAttempt
        Fresh attempt with a literal no-op command.
    """
    return ScopeAttempt("batch", 1, LaunchCommand(("true",)), path / "attempt")


@dc.dataclass
class Script:
    """Drive the production reference checks against a controllable wire."""

    event: str
    task: asyncio.Task[int] = dc.field(init=False)
    calls: list[str] = dc.field(default_factory=list)
    gate: asyncio.Event = dc.field(default_factory=asyncio.Event)
    proceed: asyncio.Event = dc.field(default_factory=asyncio.Event)
    done: asyncio.Event = dc.field(default_factory=asyncio.Event)
    identity: tuple[str, str] = ("", "")
    state: str = "active"
    result: str = "success"
    callback: cabc.Callable[[OutputLine], None] | None = None

    async def lookup(self, unit: str) -> str | None:
        """Make the first query after a lost reply inconclusive."""
        self.calls.append("lookup")
        if self.event == "recover":
            self.gate.set()
            await self.proceed.wait()
        if self.event == "late" and self.calls.count("lookup") == 1:
            return None
        return None if "UnrefUnit" in self.calls else unit

    async def inspect(self, unit: str) -> manager.Snapshot:
        """Read the identity that was persisted before submission."""
        assert unit == self.identity[0], "wrong inspected unit"
        settings = {
            "RuntimeMaxUSec": POLICY.runtime_us,
            "TimeoutStopUSec": POLICY.grace_us,
            "OOMPolicy": "kill",
        }
        return manager.Snapshot(
            "inv", self.state, self.result, 1, 2, "/owned", settings, self.identity[1]
        )

    async def send(self, method: str, unit: str) -> None:
        """Stop the launch only when explicitly requested."""
        assert unit == self.identity[0], "wrong target unit"
        self.calls.append(method)
        if method == "StopUnit":
            self.state = "inactive"
            self.done.set()
        if method == "ResetFailedUnit":
            raise OSError

    def close(self) -> None:
        """Record both port closures."""
        self.calls.append("close")

    async def peer(self) -> int:
        """Pause inside the handshake or lose the launch acknowledgement."""
        if self.event == "late":
            raise ConnectionError
        if self.event == "during":
            self.gate.set()
            await self.proceed.wait()
        return 42

    def release(self, group: str) -> None:
        """Model a released helper without opening a socket."""
        assert group == "/owned", "foreign cgroup"
        self.calls.append("release")
        self.gate.set()
        if self.event == "reset":
            self.state = "failed"
            self.done.set()
        if self.event == "oom":
            self.state = "inactive"
            self.done.set()
        if self.event in {"capture", "observer"}:
            assert self.callback is not None, "launcher must install its output hook"
            self.callback(mock.Mock(stream="stdout", text="observed"))

    async def wait(self) -> int:
        """Keep the caller alive until the exact stop arrives."""
        await self.done.wait()
        return 7


def install(monkeypatch: pytest.MonkeyPatch, event: str) -> Script:
    """Replace the environment-facing ports before any manager connection.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Restore scripted ports after the test.
    event : str
        Fault or release boundary selected by the test.

    Returns
    -------
    Script
        Independently observable manager and launcher transcript.
    """
    script = Script(event)

    def launch(
        item: ScopeAttempt,
        _policy: ScopePolicy,
        *,
        identity: tuple[str, str],
        output: launcher._Output,
    ) -> Script:
        """Assert the identity is already recoverable before starting."""
        evidence = storage.load(item.directory / "scope.json")
        script.identity = identity
        assert script.identity == (evidence.unit, evidence.token), "wrong token"
        script.callback = output.on_line
        script.task = asyncio.create_task(script.wait())
        return script

    connect = mock.AsyncMock(side_effect=lambda: manager.Session(script))
    ports = _Ports(connect=connect, launch=mock.Mock(side_effect=launch))
    monkeypatch.setattr(lifecycle, "_Ports", lambda: ports)
    ports.collect = mock.AsyncMock(side_effect=lambda row: row)
    monkeypatch.setattr(lifecycle, "_controls", lambda _: (set(), 1))
    return script


class TestLifecycle:
    """Exercise consent, interruption and recovery through internal ports."""

    def test_cancel_before_submission(self, tmp_path: Path) -> None:
        """A pre-existing cancellation must prevent submission."""
        item = attempt(tmp_path)
        result = asyncio.run(run_scoped(item, POLICY, cancellation=lambda: True))
        assert result.cleaned, "pending early cleanup"
        assert result.interrupted, "missing interruption"
        assert result.stops.request is Request.CANCEL, "incorrect cancellation reason"
        assert not result.submitted, "unexpected launch"
        assert asyncio.run(recover_scope(item.directory / "scope.json")) == result, (
            "recovery changed receipt"
        )

    def test_no_overwrite(self, tmp_path: Path) -> None:
        """Never reuse an evidence destination."""
        item = attempt(tmp_path)
        item.directory.mkdir()
        with pytest.raises(FileExistsError):
            asyncio.run(run_scoped(item, POLICY))

    @pytest.mark.parametrize("event", ["during", "after"])
    def test_repeat_cancel(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str
    ) -> None:
        """Caller cancellation is propagated only after owned settlement."""
        script = install(monkeypatch, event)
        item = attempt(tmp_path)

        async def interrupt() -> None:
            """Synchronize cancellation to a precise release boundary."""
            async with asyncio.timeout(3):
                task = asyncio.create_task(run_scoped(item, POLICY))
                await script.gate.wait()
                for _ in range(2):
                    task.cancel()
                    await asyncio.sleep(0)
                script.proceed.set()
                with pytest.raises(asyncio.CancelledError):
                    await task

        asyncio.run(interrupt())
        record = storage.load(item.directory / "scope.json")
        assert record.cleaned, "incomplete cleanup"
        assert record.interrupted, "lost cancellation"
        assert script.calls.count("StopUnit") == 1, "wrong stop count"
        assert ("release" in script.calls) == (event == "after"), (
            "wrong consent boundary"
        )

    @pytest.mark.parametrize("event", ["late", "observer", "capture"])
    def test_fault(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str
    ) -> None:
        """Lost submission and live output failures must still stop and reap."""
        script = install(monkeypatch, event)
        observer = mock.Mock()
        if event == "observer":
            observer.line.side_effect = ValueError
        if event == "capture":
            original = Path.open

            def opening(
                path: Path, mode: str = "r", **kwargs: typ.Unpack[OpenOptions]
            ) -> typ.IO[str] | typ.IO[bytes]:
                """Break only the live capture write."""
                if mode != "a":
                    return original(path, mode, **kwargs)
                stream = mock.MagicMock()
                stream.__enter__.return_value.write.side_effect = OSError
                stream.__exit__.side_effect = OSError
                return stream

            monkeypatch.setattr(Path, "open", opening)
        record = asyncio.run(run_scoped(attempt(tmp_path), POLICY, observer=observer))
        assert record.errors, "the failed operation must be recorded"
        assert record.status == 7, "preserve caller status across cleanup failures"
        assert record.cleaned, "fault left unit loaded"
        assert record.stops.request == Request.EVIDENCE, "missing evidence stop"
        assert not record.interrupted, "evidence failure became cancellation"
        assert script.calls.count("StopUnit") == 1, "wrong stop count"
        if event == "capture":
            assert "capture close: OSError" in record.errors, "lost close error"
            assert storage.load(tmp_path / "attempt/scope.json") == record, (
                "stale receipt"
            )
        if event == "late":
            assert "release" not in script.calls, "late consent"
            assert script.calls.index("RefUnit") >= 2, "early absence trusted"

    def test_reset_and_stale_recovery(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Harvest before failed reset and avoid stopping a replacement."""
        script = install(monkeypatch, "reset")
        item = dc.replace(attempt(tmp_path), diagnostic=True)
        record = asyncio.run(run_scoped(item, POLICY))
        assert record.errors, "the failed operation must be recorded"
        assert record.status == 7, "preserve caller status across cleanup failures"
        assert script.calls.index("ResetFailedUnit") < script.calls.index(
            "UnrefUnit"
        ), "reset after release"
        path = item.directory / "scope.json"
        storage.publish(path, dc.replace(record, cleaned=False))
        script.identity = (record.unit, "replacement")
        script.calls.clear()
        original = path.read_bytes()
        recovered = asyncio.run(recover_scope(path))
        assert not recovered.cleaned, "stale receipt accepted"
        assert path.read_bytes() == original, "preserve an ambiguous recovery receipt"
        assert "StopUnit" not in script.calls, "foreign stop"
        assert "ResetFailedUnit" not in script.calls, "foreign reset"

    def test_cancel_recovery(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Finish the matching active scope before propagating caller cancellation."""
        script = install(monkeypatch, "recover")
        item = attempt(tmp_path)
        record = asyncio.run(run_scoped(item, POLICY, cancellation=lambda: True))
        path = item.directory / "scope.json"
        storage.publish(
            path, dc.replace(record, cleaned=False, submitted=True, interrupted=False)
        )
        script.identity = (record.unit, record.token)

        async def interrupt() -> None:
            """Cancel while the manager is still resolving the original unit."""
            async with asyncio.timeout(3):
                task = asyncio.create_task(recover_scope(path))
                await script.gate.wait()
                task.cancel()
                await asyncio.sleep(0)
                script.proceed.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert storage.load(path).cleaned, "cleanup must precede propagation"

        asyncio.run(interrupt())
        assert script.calls.count("StopUnit") == 1, "stop the matched active unit once"
        assert script.calls.count("UnrefUnit") == 1, (
            "drop the reference on cancellation"
        )

    def test_failed_start_receipt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed new launch must persist its own uncertainty and setup errors.

        Parameters
        ----------
        tmp_path : Path
            Parent of the fresh attempt and its durable receipt.
        monkeypatch : pytest.MonkeyPatch
            Inject a launcher failure followed by an unavailable manager.
        """
        install(monkeypatch, "late")
        lifecycle._Ports().launch = mock.Mock(side_effect=OSError)
        monkeypatch.setattr(
            manager.Session, "acquire", mock.AsyncMock(side_effect=ConnectionError)
        )
        item = attempt(tmp_path)
        result = asyncio.run(run_scoped(item, POLICY))
        assert result.setup_failed, "a launcher exception is a setup failure"
        assert result.cleaned, "confirmed non-submission requires no manager settlement"
        assert not result.submitted, "no task was scheduled"
        assert result.errors, "preserve failure details"
        assert storage.load(item.directory / "scope.json") == result, (
            "lost setup evidence"
        )

    def test_descendant_outlives_launcher(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Keep the live monitor until the scope empties even after launcher exit.

        Parameters
        ----------
        tmp_path : Path
            Evidence parent for the scripted attempt.
        monkeypatch : pytest.MonkeyPatch
            Install a live scope whose launcher has already closed both pipes.
        """
        script = install(monkeypatch, "descendant")

        async def drive() -> ScopeEvidence:
            """Hold the child beyond launcher completion, then let it leave."""
            task = asyncio.create_task(run_scoped(attempt(tmp_path), POLICY))
            await script.gate.wait()
            script.done.set()
            await script.task
            await asyncio.sleep(0.15)
            closed_early = "close" in script.calls
            script.state = "inactive"
            result = await task
            assert not closed_early, (
                "settlement consumed its reserve while scope was live"
            )
            return result

        assert asyncio.run(drive()).cleaned, "the terminal scope must unload"
