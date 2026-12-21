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

from rust_prover_tools.scopes import (
    ScopeEvidence,
    ScopePolicy,
    manager,
    recover_scope,
    storage,
)
from rust_prover_tools.scopes.bus import open_wire

from .barrier import release

if typ.TYPE_CHECKING:
    from cuprum import CommandResult


async def command(executable: str, *args: str) -> CommandResult:
    """Run one bounded fixture command without an intervening shell.

    Parameters
    ----------
    executable : str
        Program to run.
    *args : str
        Literal argument vector.

    Returns
    -------
    CommandResult
        Completed command with captured output and exit status.
    """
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
    """Describe one isolated unit and its observed manager reference.

    Attributes
    ----------
    unit : str
        Fresh systemd unit name.
    folder : Path
        Private directory for handshake and receipt files.
    outcome : str
        Expected manager result for this probe.
    description : str
        Persisted ownership token for this unit generation.
    held : manager.Held or None
        Reference kept through terminal readback when requested.
    """

    unit: str
    folder: Path
    outcome: str
    description: str = dc.field(default_factory=lambda: secrets.token_hex(16))

    held: manager.Held | None = None

    def persist(self) -> Path:
        """Persist this generation before the launcher can submit it.

        Returns
        -------
        Path
            Private handshake path passed to the waiting helper.
        """
        receipt = self.folder / self.description
        with receipt.open("x") as stream:
            json.dump([self.unit, self.description, monotonic()], stream)
            stream.flush()
            os.fsync(stream.fileno())
        print(receipt.read_text(), flush=True)
        return self.folder / "gate"

    async def launch(self, *payload: str) -> CommandResult:
        """Run a sibling scope with a bounded manager deadline.

        Parameters
        ----------
        *payload : str
            Literal command and arguments to run inside the scope.

        Returns
        -------
        CommandResult
            Launcher result with exit status and captured output.
        """
        runtime = 3 if self.outcome == "timeout" else 10
        return await command(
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
        self, session: manager.Session, listener: socket.socket, *, hold: bool
    ) -> str:
        """Validate the waiting peer and release it after identity checks.

        Parameters
        ----------
        session : manager.Session
            Persistent bus session for this case.
        listener : socket.socket
            Private handshake listener.
        hold : bool
            Keep a reference for terminal readback when true.

        Returns
        -------
        str
            Invocation identity verified before release.
        """
        async with asyncio.timeout(8):
            peer, _ = await asyncio.get_running_loop().sock_accept(listener)
        with peer:
            if hold:
                self.held = await session.acquire(self.unit, self.description, None)
                assert self.held is not None, "reference must precede consent"
                facts = await self.held.read()
            else:
                receipt = self.folder / "stale.json"
                before = receipt.read_bytes()
                stale = await recover_scope(receipt)
                assert receipt.read_bytes() == before, "stale receipt was overwritten"
                assert not stale.cleaned, "recovery must refuse a replacement"
                facts = await session.wire.inspect(self.unit)
            print("active", facts.invocation, facts.group)
            assert facts.token == self.description, "token must identify this launch"
            assert facts.state == "active", "helper must still be waiting"
            group = Path(facts.group)
            reporter = membership("self")
            assert group.name == self.unit, "scope membership name"
            assert reporter.parent == group.parent, (
                "reporter must share delegated parent"
            )
            assert reporter.suffix == ".service", "reporter must be a sibling service"
            assert int(facts.invocation, 16), (
                "manager must assign a nonzero invocation identity"
            )
            release(
                peer,
                lambda pid: membership(str(pid)) == group,
                lambda: False,
                monotonic() + 1,
            )
            return facts.invocation

    async def run(self, session: manager.Session, *, hold: bool) -> str:
        """Run the case and reap its launcher before terminal readback.

        Parameters
        ----------
        session : manager.Session
            Connection used for scoped manager queries.
        hold : bool
            Retain the unit through readback when true.

        Returns
        -------
        str
            Verified invocation identity.
        """
        address = self.persist()
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(address))
            listener.listen(1)
            # sock_accept needs a non-blocking listener. The flag is positional.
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
        assert "released" in (task.result().stdout or ""), "helper release failed"
        assert (status == 0) == (self.outcome == "success"), "launcher result differs"
        if hold:
            await self.terminal(identity)
            assert self.held, "hold must survive harvest"
            await self.held.release()
        async with asyncio.timeout(5):
            while not await session.absent(self.unit):
                await asyncio.sleep(0.1)
        print(monotonic(), self.unit, "NoSuchUnit")
        return identity

    async def terminal(self, identity: str) -> None:
        """Check the retained generation and reject conflicting reuse.

        Parameters
        ----------
        identity : str
            Invocation identity saved before helper release.
        """
        assert self.held, "reference must survive launcher exit"
        async with asyncio.timeout(5):
            while (facts := await self.held.read()).state not in {"inactive", "failed"}:
                await asyncio.sleep(0.1)
        print(
            monotonic(),
            facts.invocation,
            facts.token,
            facts.state,
            facts.result,
            facts.active_us,
            facts.inactive_us,
        )
        assert facts.invocation == identity, "retain the same invocation"
        assert facts.result == self.outcome, "retain the manager result"
        assert 0 < facts.active_us <= facts.inactive_us, "require ordered timestamps"
        storage.publish(
            self.folder / "stale.json",
            ScopeEvidence(
                run="stale",
                ordinal=1,
                unit=self.unit,
                token=self.description,
                policy=ScopePolicy(10_000_000, 1_000_000),
                diagnostic=False,
                capture="",
                started_us=facts.active_us,
                boot="",
                invocation=identity,
                submitted=True,
            ),
        )
        other = Trial(self.unit, self.folder, "success")
        other.persist()
        collision = await other.launch("/usr/bin/true")
        assert collision.exit_code != 0, "loaded name collision unexpectedly succeeded"
        assert f"Unit {self.unit} was already loaded" in (collision.stderr or ""), (
            "manager did not report collision"
        )
        after = await self.held.read()
        changed = [
            key
            for key, value in facts.settings.items()
            if after.settings.get(key) != value
        ]
        print("changed scope properties", changed, flush=True)
        assert dc.replace(after, settings={}) == dc.replace(facts, settings={}), (
            "collision must leave identity and terminal evidence intact"
        )


def membership(pid: str) -> Path:
    """Read one process path from the private unified hierarchy.

    Parameters
    ----------
    pid : str
        Process ID, or ``self`` for the current reporter.

    Returns
    -------
    Path
        Cgroup path relative to the private cgroup namespace.
    """
    record = (Path("/proc") / pid / "cgroup").read_text().strip()
    assert record.startswith("0::/"), "expected private cgroup v2 path"
    return Path(record[3:])


async def exercise(folder: Path, outcome: str) -> None:
    """Run a held case and an unreferenced control on one connection.

    Parameters
    ----------
    folder : Path
        Disposable location for each case's unique handshake files.
    outcome : str
        Expected manager result for the held case.
    """
    unit = f"probe-{secrets.token_hex(10)}.scope"
    async with asyncio.timeout(55):
        wire = await open_wire()
        session = manager.Session(wire)
        try:
            print("manager", wire.owner, "reporter", membership("self"))
            first = await Trial(unit, folder, outcome).run(session, hold=True)
            control = await Trial(unit, folder, "success").run(session, hold=False)
            assert first != control, "held and no-reference cases reused identity"
        finally:
            session.close()
            await command(
                "journalctl",
                "--user",
                "-b",
                "--user-unit=" + unit,
                "--no-pager",
                "-n",
                "25",
            )
