"""Release every descriptor the launcher allocates before a spawn.

A pipe allocation or a loop registration can fail between the first descriptor
and the child. Each descriptor must then be closed exactly once, and the
original failure must reach the caller as the launch failure rather than being
swallowed or duplicated.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import types
import typing as typ

import pytest

from rust_prover_tools.supervision.clock import SystemClock
from rust_prover_tools.supervision.launch_command import LaunchCommand
from rust_prover_tools.supervision.launcher import (
    CuprumHarnessLauncher,
    _settle_group,
)
from rust_prover_tools.supervision.models import StopReason
from rust_prover_tools.supervision.pipe_drain import PipeDrain
from rust_prover_tools.unittests.supervision_doubles import spec

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def _launcher() -> CuprumHarnessLauncher:
    """Return a launcher using the system clock."""
    clock = SystemClock()
    return CuprumHarnessLauncher(clock=clock.now, monotonic=clock.monotonic)


def _build(identity: object) -> LaunchCommand:
    """Compose a command that never needs to run."""
    del identity
    return LaunchCommand(("driver", "kani"))


def _assert_closed_once(
    descriptors: cabc.Sequence[int],
    closes: cabc.Sequence[int],
) -> None:
    """Each allocated descriptor is closed exactly once and is now invalid."""
    for descriptor in descriptors:
        count = closes.count(descriptor)
        assert count == 1, f"descriptor {descriptor} was closed {count} times"
        with pytest.raises(OSError, match="Bad file descriptor"):
            os.fstat(descriptor)


def test_a_failing_second_pipe_closes_the_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A partial allocation closes what it owns and reports the failure."""
    real_pipe = os.pipe
    real_close = os.close
    allocated: list[int] = []
    closes: list[int] = []

    def failing_pipe() -> tuple[int, int]:
        """Allocate the first pipe, then fail as a descriptor limit would."""
        if allocated:
            msg = "no more pipes"
            raise OSError(msg)
        read, write = real_pipe()
        allocated.extend((read, write))
        return read, write

    def counting_close(descriptor: int) -> None:
        """Record each close of an allocated end before delegating."""
        if descriptor in allocated:
            closes.append(descriptor)
        real_close(descriptor)

    monkeypatch.setattr(os, "pipe", failing_pipe)
    monkeypatch.setattr(os, "close", counting_close)

    async def scenario() -> None:
        """Start the launcher and observe its launch failure."""
        running = _launcher().start(spec(), _build, lambda line: None)
        result = await running.wait()
        assert result.launch_error == "OSError: no more pipes"

    asyncio.run(scenario())

    _assert_closed_once(allocated, closes)


def test_a_failing_drain_start_closes_every_descriptor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A loop registration failure closes both pipes exactly once."""
    real_pipe = os.pipe
    real_close = os.close
    allocated: list[int] = []
    closes: list[int] = []

    def tracking_pipe() -> tuple[int, int]:
        """Allocate a real pipe and remember both ends."""
        read, write = real_pipe()
        allocated.extend((read, write))
        return read, write

    def counting_close(descriptor: int) -> None:
        """Record each close of an allocated end before delegating."""
        if descriptor in allocated:
            closes.append(descriptor)
        real_close(descriptor)

    def refuse_start(self: PipeDrain) -> None:
        """Fail as a closed event loop would."""
        del self
        msg = "the loop is closed"
        raise RuntimeError(msg)

    monkeypatch.setattr(os, "pipe", tracking_pipe)
    monkeypatch.setattr(os, "close", counting_close)
    monkeypatch.setattr(PipeDrain, "start", refuse_start)

    async def scenario() -> None:
        """Start the launcher and observe the setup failure."""
        running = _launcher().start(spec(), _build, lambda line: None)
        with pytest.raises(RuntimeError, match="the loop is closed"):
            await running.wait()

    asyncio.run(scenario())

    _assert_closed_once(allocated, closes)


def test_settling_a_group_without_a_pid_is_a_no_op() -> None:
    """A launch failure reaches settlement before a pid is recorded."""
    asyncio.run(_settle_group(None))


class _BlockingCommand:
    """A command whose child waits until the launcher is cancelled."""

    def __init__(self, started: asyncio.Event) -> None:
        """Remember the event that reports the child."""
        self._started = started

    async def run(self, *, output: object, context: object) -> object:
        """Report that the leader started, then block until cancelled."""
        del output, context
        self._started.set()
        await asyncio.Event().wait()
        msg = "the blocked child resumed"
        raise AssertionError(msg)


def _install_fake_run(
    monkeypatch: pytest.MonkeyPatch,
    command: object,
    calls: list[str],
) -> None:
    """Install the launch seams around `command` and record settlement order."""

    def streams(
        self: CuprumHarnessLauncher,
        recorder: object,
        on_line: object,
        started: float,
        on_failure: object,
    ) -> tuple[object, list[object]]:
        """Return a placeholder output and no drains."""
        del self, recorder, on_line, started, on_failure
        return object(), []

    async def settle(group_id: int | None) -> None:
        """Record the group the launcher settles."""
        del group_id
        await asyncio.sleep(0)
        calls.append("group")

    async def settle_drains(drains: object) -> None:
        """Record the normal drain settlement."""
        del drains
        await asyncio.sleep(0)
        calls.append("drains")

    monkeypatch.setattr(
        "rust_prover_tools.supervision.launcher.command_for",
        lambda build: (command, None),
    )
    monkeypatch.setattr(
        "rust_prover_tools.supervision.launcher.cuprum.observe",
        lambda recorder: contextlib.nullcontext(),
    )
    monkeypatch.setattr(CuprumHarnessLauncher, "_streams", streams)
    monkeypatch.setattr(
        "rust_prover_tools.supervision.launcher._settle_group_shielded",
        settle,
    )
    monkeypatch.setattr(
        "rust_prover_tools.supervision.launcher.settle_drains",
        settle_drains,
    )


def test_cancelling_the_leader_wait_still_settles_the_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancellation must not skip the owned-group sweep."""
    started = asyncio.Event()
    calls: list[str] = []
    _install_fake_run(monkeypatch, _BlockingCommand(started), calls)

    async def scenario() -> None:
        """Cancel the launch once its leader has been reported started."""
        running = _launcher().start(spec(), _build, lambda line: None)
        await asyncio.wait_for(started.wait(), timeout=1)
        running.stop(StopReason.TIMEOUT)
        await running.wait()

    asyncio.run(scenario())

    assert calls == ["group"], "the owned group was not settled"


def test_the_group_settles_between_the_leader_and_the_drains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The normal path records the leader status, group, then drain."""
    calls: list[str] = []

    class _CompletingCommand:
        """A command whose child exits with a recorded status."""

        async def run(self, *, output: object, context: object) -> object:
            """Record the leader status and return it."""
            del output, context
            calls.append("leader")
            return types.SimpleNamespace(exit_code=0)

    _install_fake_run(monkeypatch, _CompletingCommand(), calls)

    async def scenario() -> object:
        """Run one command to completion."""
        running = _launcher().start(spec(), _build, lambda line: None)
        return await running.wait()

    result = asyncio.run(scenario())

    assert calls == ["leader", "group", "drains"]
    assert typ.cast("typ.Any", result).exit_code == 0
