"""Authenticate the helper and drain payload streams for the lifecycle coordinator.

Call start with an attempt, policy, reserved identity and output settings.
Check the returned helper against the manager before granting consent.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses as dc
import json
import os
import socket
import struct
import sys
import tempfile
import typing as typ
from pathlib import Path

import cuprum
from cuprum.sh.stdio import StdioTarget

from rust_prover_tools.supervision.clock import SystemClock
from rust_prover_tools.supervision.launch_command import LaunchCommand
from rust_prover_tools.supervision.launch_pid import PidRecorder
from rust_prover_tools.supervision.pipe_drain import DrainConfig, PipeDrain, command_for

from .manager import Settings

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from rust_prover_tools.supervision.models import OutputLine
    from rust_prover_tools.supervision.protocols import Clock

    from .models import ScopeAttempt
    from .policy import ScopePolicy


def _environment(command: LaunchCommand, source: cabc.Mapping[str, str]) -> bytes:
    """Keep payload-only overrides away from the systemd-run bus connection."""
    env = command.env
    values = {} if env and env.replace else dict(source)
    if env:
        for name, value in env.values.items():
            if value is None:
                values.pop(name, None)
            else:
                values[name] = value
    return json.dumps(values).encode() + b"\n"


def _identity(channel: socket.socket) -> int:
    """Return the kernel-identified PID of a same-user peer."""
    layout = struct.Struct("iII")
    data = channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, layout.size)
    pid, uid, _ = layout.unpack(data)
    if pid <= 0 or uid != os.getuid():
        raise PermissionError
    return pid


class Running:
    """Own a private, single-use channel independently of launcher completion."""

    def __init__(self, command: LaunchCommand, source: cabc.Mapping[str, str]) -> None:
        """Bind before submission so a fast helper cannot miss the listener."""
        self.task: asyncio.Task[int]
        self.recorder = PidRecorder()
        self._env = _environment(command, source)
        self._peer: socket.socket | None = None
        self._ready = False
        with contextlib.ExitStack() as stack:
            directory = stack.enter_context(tempfile.TemporaryDirectory())
            self.address = str(Path(directory) / "consent")
            self._listener = stack.enter_context(socket.socket(socket.AF_UNIX))
            self._listener.bind(self.address)
            self._listener.listen(1)
            self._listener.settimeout(0.0)
            self._resources = stack.pop_all()

    async def _accept(self) -> socket.socket:
        """Transfer ownership of an accepted channel before closing the listener."""
        loop = asyncio.get_running_loop()
        channel, _ = await loop.sock_accept(self._listener)
        if self._listener.fileno() < 0:
            channel.close()
            raise ConnectionError
        self._peer = self._resources.enter_context(channel)
        self._listener.close()
        return channel

    async def peer(self) -> int:
        """Authenticate the launcher before transferring private settings."""
        loop = asyncio.get_running_loop()
        channel = await self._accept()
        pid = _identity(channel)
        if pid != self.recorder.pid:
            raise PermissionError
        await loop.sock_sendall(channel, self._env)
        reply = await loop.sock_recv(channel, 1)
        if reply == b"N":
            raise PriorityDeniedError
        if reply != b"?" or channel.fileno() < 0:
            raise ConnectionError
        self._ready = True
        return pid

    def release(self, group: str) -> None:
        """Immediately before consent, recheck actual unified scope membership."""
        if self._peer is None or not self._ready:
            raise RuntimeError
        self._ready = False
        pid = _identity(self._peer)
        actual = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").rstrip()
        if not group or actual != f"0::{group}":
            raise PermissionError
        self._peer.sendall(b"!")

    def close(self) -> None:
        """Drop all channel resources, withholding any outstanding consent."""
        self._ready = False
        self._resources.close()


def _pipe(
    stream: str, config: DrainConfig, recorder: PidRecorder
) -> tuple[PipeDrain, StdioTarget]:
    """Assign the writer to the spawn observer and the read end to a drain."""
    reader, writer = os.pipe()
    recorder.own(writer)
    try:
        drain = PipeDrain(reader, stream, config)
    except BaseException:
        os.close(reader)
        raise
    return drain, StdioTarget.fd(writer)


async def _run(
    command: LaunchCommand, recorder: PidRecorder, config: DrainConfig
) -> int:
    """Keep draining until EOF even if the scope leader exits first."""
    cmd, context = command_for(command)
    context = dc.replace(context, process_group=cuprum.ProcessGroupPolicy.INHERIT)
    with contextlib.ExitStack() as stack:
        stack.callback(recorder.close_parent_ends)
        out, stdout = _pipe("stdout", config, recorder)
        stack.callback(out.close)
        err, stderr = _pipe("stderr", config, recorder)
        stack.callback(err.close)
        out.start()
        err.start()
        options = cuprum.RunOutputOptions(
            capture=False, echo=False, stdout=stdout, stderr=stderr
        )
        with cuprum.observe(recorder):
            result = await cmd.run(output=options, context=context)
        recorder.close_parent_ends()
        await asyncio.gather(out.finished.wait(), err.finished.wait())
        for drain in (out, err):
            if drain.failure:
                raise drain.failure
        return result.exit_code


@dc.dataclass(frozen=True)
class _LaunchInputs:
    """Bind the receiver to the launch environment and clock."""

    on_line: cabc.Callable[[OutputLine], None]
    clock: Clock = dc.field(default_factory=SystemClock)
    priority: _PriorityInputs | None = None
    environment: cabc.Mapping[str, str] = dc.field(
        default_factory=lambda: os.environ, repr=False
    )


def start(
    attempt: ScopeAttempt,
    policy: ScopePolicy,
    *,
    identity: tuple[str, str],
    inputs: _LaunchInputs,
) -> Running:
    """Start one systemd-run process with the attempt's literal arguments.

    Parameters
    ----------
    attempt : ScopeAttempt
        Command, working directory and attempt metadata.
    policy : ScopePolicy
        Runtime controls and payload priority.
    identity : tuple[str, str]
        Unique unit name and private description token.
    inputs : _LaunchInputs
        Line receiver, clock, environment and private priority observations.

    Returns
    -------
    Running
        Process task, consent channel and output recorder.

    Raises
    ------
    PermissionError
        The requested process priority cannot be applied.
    OSError
        The launcher pipes or consent channel cannot be created.
    """
    _priority(policy, _inputs=inputs.priority)
    running = Running(attempt.command, inputs.environment)
    unit, token = identity
    argv = (
        "systemd-run",
        "--user",
        "--scope",
        "--expand-environment=no",
        *(("--collect",) if not attempt.diagnostic else ()),
        f"--unit={unit}",
        f"--description={token}",
        *(f"--property={k}={v}" for k, v in Settings(policy).properties().items()),
        "--",
        sys.executable,
        "-I",
        "-S",
        str(Path(__file__).with_name("helper.py")),
        running.address,
        str(policy.nice),
        *attempt.command.argv,
    )
    clock = inputs.clock
    config = DrainConfig(
        clock=clock.now,
        monotonic=clock.monotonic,
        max_line_bytes=8192,
        on_line=lambda line: inputs.on_line(typ.cast("OutputLine", line)),
        started=clock.monotonic(),
    )
    command = LaunchCommand(argv, attempt.command.cwd)
    running.task = asyncio.create_task(_run(command, running.recorder, config))
    return running


class PriorityDeniedError(PermissionError):
    """Report a refused nice setting without serializing exception text."""


def _can_raise_priority() -> bool:
    """Allow a capable launcher to proceed to the helper's kernel check."""
    status = Path("/proc/thread-self/status")
    return _capable(status.read_text(encoding="ascii", errors="replace"))


def _capable(status: str) -> bool:
    """Accept effective or ambient priority authority."""
    # CAP_SYS_NICE is bit 23 in the Linux capability ABI.
    return any(
        int(row.split()[1], 16) & (1 << 23)
        for row in status.splitlines()
        if row.startswith(("CapEff:", "CapAmb:"))
    )


def _nice_limit() -> int:
    """Read the kernel soft priority limit through one private boundary."""
    import resource

    return resource.getrlimit(resource.RLIMIT_NICE)[0]


@dc.dataclass
class _PriorityInputs:
    """Supply private priority observations."""

    current: cabc.Callable[[], int] = lambda: os.getpriority(os.PRIO_PROCESS, 0)
    capable: cabc.Callable[[], bool] = _can_raise_priority
    limit: cabc.Callable[[], int] = _nice_limit


def _priority(policy: ScopePolicy, *, _inputs: _PriorityInputs | None = None) -> None:
    """Reject an unappliable priority before submitting any scope."""
    import resource

    if policy.nice is not None:
        inputs = _inputs or _PriorityInputs()
        limit = inputs.limit()
        if limit == resource.RLIM_INFINITY:
            return
        minimum = min(inputs.current(), 20 - limit)
        if policy.nice < minimum and not inputs.capable():
            message = "requested nice exceeds the process priority limit"
            raise PriorityDeniedError(message)
