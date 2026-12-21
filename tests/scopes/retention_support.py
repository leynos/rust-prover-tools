"""Measure reference lifetime on the disposable manager, without loading units."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import json
import os
import secrets
import socket
import sys
import typing as typ
from pathlib import Path
from time import monotonic

from cuprum import Program, ProgramCatalogue, ProjectSettings, sh

from .barrier import release

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from cuprum import CommandResult
    from dbus_next.aio import MessageBus

SYSTEMD = "org.freedesktop.systemd1"
ROOT = "/org/freedesktop/systemd1"
BUS = "org.freedesktop.DBus"


@dc.dataclass
class Session:
    """Address all unit requests to a single incarnation of the manager."""

    bus: MessageBus
    owner: str = ""

    async def call(self, method: str, arg: str, path: str = ROOT) -> typ.Any:  # ruff: ignore[any-type] - wire variant
        """Distinguish documented absence from an indeterminate lookup."""
        from dbus_next import Message, MessageType

        interface = SYSTEMD + ".Manager"
        dest = self.owner
        if method == "GetNameOwner":
            interface, dest, path = BUS, BUS, "/org/freedesktop/DBus"
        elif method == "GetAll":
            interface = BUS + ".Properties"
        request = Message(
            destination=dest,
            path=path,
            interface=interface,
            member=method,
            signature="s",
            body=[arg],
        )
        async with asyncio.timeout(3):
            reply = await self.bus.call(request)
        assert reply is not None
        if reply.message_type == MessageType.ERROR:
            if method == "GetUnit" and reply.error_name == SYSTEMD + ".NoSuchUnit":
                return None
            raise RuntimeError(reply.error_name, reply.body)
        assert reply.sender == dest
        return reply.body[0] if reply.body else None

    async def check(self) -> None:
        """Reject a changed well-known name even if the old peer is alive."""
        assert await self.call("GetNameOwner", SYSTEMD) == self.owner

    async def read(self, unit: str) -> dict[str, typ.Any]:
        """GetUnit never loads an absent name."""
        await self.check()
        path = await self.call("GetUnit", unit)
        assert path, unit
        props = await self.call("GetAll", SYSTEMD + ".Unit", path)
        scope = await self.call("GetAll", SYSTEMD + ".Scope", path)
        keys = (
            "Id",
            "Description",
            "ActiveState",
            "SubState",
            "ActiveEnterTimestampMonotonic",
            "InactiveEnterTimestampMonotonic",
        )
        facts = {k: props[k].value for k in keys}
        facts["InvocationID"] = bytes(props["InvocationID"].value).hex()
        facts["ControlGroup"] = scope["ControlGroup"].value
        facts["Result"] = scope["Result"].value
        print(monotonic(), facts, flush=True)
        return facts

    async def unloaded(self, unit: str) -> None:
        """Wait for actual collection on the original manager."""
        async with asyncio.timeout(5):
            while await self.call("GetUnit", unit):
                await asyncio.sleep(0.1)
        await self.check()
        print(monotonic(), unit, "NoSuchUnit")


async def command(executable: str, *args: str) -> CommandResult:
    """Launch a bounded fixture command without an intervening shell."""
    program = Program(executable)
    project = ProjectSettings(
        name="scope-probe",
        programs=(program,),
        documentation_locations=("docs/developers-guide.md",),
        noise_rules=(),
    )
    catalogue = ProgramCatalogue(projects=(project,))
    result = await sh.make(program, catalogue=catalogue)(*args).run(timeout=16)
    print(
        monotonic(),
        executable,
        result.exit_code,
        (result.stdout or "")[-4096:],
        (result.stderr or "")[-4096:],
        flush=True,
    )
    return result


@dc.dataclass
class Trial:
    """A fresh description identifies each intentional use of the name."""

    unit: str
    folder: Path
    outcome: str
    description: str = dc.field(default_factory=lambda: secrets.token_hex(16))

    def persist(self) -> Path:
        """Publish the intended identity before calling systemd-run."""
        receipt = self.folder / self.description
        with receipt.open("x") as stream:
            json.dump([self.unit, self.description, monotonic()], stream)
            stream.flush()
            os.fsync(stream.fileno())
        print(receipt.read_text(), flush=True)
        return self.folder / "gate"

    def launch(self, *payload: str) -> cabc.Coroutine[typ.Any, typ.Any, CommandResult]:
        """Run as a sibling of the reporter, with a manager safety deadline."""
        runtime = 3 if self.outcome == "timeout" else 10
        return command(
            "systemd-run",
            "--user",
            "--scope",
            "--collect",
            "--expand-environment=no",
            "--unit=" + self.unit,
            "--description=" + self.description,
            f"--property=RuntimeMaxSec={runtime}s",
            "--property=TimeoutStopSec=1s",
            "--",
            *payload,
        )

    async def authorize(
        self, session: Session, listener: socket.socket, *, hold: bool
    ) -> str:
        """Check the socket peer against the exact live cgroup before release."""
        async with asyncio.timeout(8):
            peer, _ = await asyncio.get_running_loop().sock_accept(listener)
        with peer:
            if hold:
                await session.call("RefUnit", self.unit)
            facts = await session.read(self.unit)
            assert facts["Id"] == self.unit
            assert facts["Description"] == self.description
            assert facts["ActiveState"] == "active"
            group = Path(facts["ControlGroup"])
            reporter = membership("self")
            assert group.name == self.unit
            assert reporter.parent == group.parent
            assert reporter.suffix == ".service"
            assert int(facts["InvocationID"], 16)
            await session.check()
            release(
                peer,
                lambda pid: membership(str(pid)) == group,
                lambda: False,
                monotonic() + 1,
            )
            return facts["InvocationID"]

    async def run(self, session: Session, *, hold: bool) -> str:
        """Reap the launcher before querying terminal properties."""
        address = self.persist()
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(address))
            listener.listen(1)
            listener.setblocking(False)  # ruff: ignore[boolean-positional-value-in-call]
            async with asyncio.TaskGroup() as tasks:
                task = tasks.create_task(
                    self.launch(
                        sys.executable,
                        "-m",
                        "tests.scopes.waiting",
                        str(address),
                        self.outcome,
                    )
                )
                identity = await self.authorize(session, listener, hold=hold)
            address.unlink()
        status = task.result().exit_code
        print("launcher", status, "held", hold, flush=True)
        assert "released" in (task.result().stdout or "")
        assert (status == 0) == (self.outcome == "success")
        if hold:
            await self.terminal(session, identity)
            await session.check()
            await session.call("UnrefUnit", self.unit)
        await session.unloaded(self.unit)
        return identity

    async def terminal(self, session: Session, identity: str) -> None:
        """Challenge the hold after exit, including accidental name reuse."""
        async with asyncio.timeout(5):
            while (facts := await session.read(self.unit))["ActiveState"] not in {
                "inactive",
                "failed",
            }:
                await asyncio.sleep(0.1)
        assert facts["InvocationID"] == identity
        assert facts["Description"] == self.description
        assert facts["Result"] == self.outcome
        assert (
            0
            < facts["ActiveEnterTimestampMonotonic"]
            <= facts["InactiveEnterTimestampMonotonic"]
        )
        other = Trial(self.unit, self.folder, "success")
        other.persist()
        collision = await other.launch("/usr/bin/true")
        assert collision.exit_code != 0
        assert f"Unit {self.unit} was already loaded" in (collision.stderr or "")
        assert await session.read(self.unit) == facts


def membership(pid: str) -> Path:
    """Read the unified hierarchy from the private cgroup namespace."""
    record = (Path("/proc") / pid / "cgroup").read_text().strip()
    assert record.startswith("0::/")
    return Path(record[3:])


async def exercise(folder: Path, outcome: str) -> None:
    """Use one connection throughout, closing it even after a failed premise."""
    from dbus_next.aio import MessageBus

    unit = f"probe-{secrets.token_hex(10)}.scope"
    async with asyncio.timeout(55):
        bus = await MessageBus().connect()
        try:
            session = Session(bus)
            session.owner = await session.call("GetNameOwner", SYSTEMD)
            print("manager", session.owner, "reporter", membership("self"))
            assert session.owner.startswith(":")
            first = await Trial(unit, folder, outcome).run(session, hold=True)
            control = await Trial(unit, folder, "success").run(session, hold=False)
            assert first != control
        finally:
            bus.disconnect()
            await command(
                "journalctl",
                "--user",
                "-b",
                "--user-unit=" + unit,
                "--no-pager",
                "-n",
                "25",
            )
