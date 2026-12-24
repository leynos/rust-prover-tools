"""Drive the public library with real pipes and an isolated scripted manager."""

from __future__ import annotations

import asyncio
import dataclasses as dc
import json
import subprocess
import sys
import typing as typ
from pathlib import Path
from unittest import mock

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from rust_prover_tools.scopes import (
    Request,
    ScopeAttempt,
    ScopeEvidence,
    Verifier,
    journal,
    manager,
    recover_scope,
    run_scoped,
    storage,
)
from rust_prover_tools.supervision.launch_command import (
    LaunchCommand,
    LaunchEnvironment,
)

from .test_lifecycle import POLICY, Script

if typ.TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion

    from rust_prover_tools.supervision.models import OutputLine

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux helper")
scenarios("library.feature")
ARG = "$HOME proof with spaces.rs"


@dc.dataclass
class Wire(Script):
    """Use the persisted identity to bind a simulated unit to the real helper."""

    path: Path = Path()
    live: ScopeEvidence | None = None

    @typ.override
    async def lookup(self, unit: str) -> str | None:
        """Only an already submitted attempt can have a loaded scope."""
        record = storage.load(self.path)
        assert record.submitted, "persist intent before asking for a reference"
        self.identity = (record.unit, record.token)
        return await super().lookup(unit)

    @typ.override
    async def inspect(self, unit: str) -> manager.Snapshot:
        """Model a completed payload while retaining a real membership check."""
        facts = await super().inspect(unit)
        group = Path("/proc/self/cgroup").read_text(encoding="utf-8").strip()[3:]
        if self.event != "restart" and (self.path.parent.parent / "done").exists():
            self.state = "inactive"
        return dc.replace(
            facts,
            state=self.state,
            group=group,
            result="" if self.event == "missing" else "success",
            active_us=200,
            inactive_us=300,
        )

    @typ.override
    async def send(self, method: str, unit: str) -> None:
        """Let the failure case lose the acknowledgement after proof output."""
        await super().send(method, unit)
        if method == "UnrefUnit" and self.event == "failures":
            raise ConnectionError


@dc.dataclass
class Observation:
    """Collect just the verifier output, leaving caller status independent."""

    lines: list[str] = dc.field(default_factory=list)

    def line(self, line: OutputLine) -> None:
        """Keep stdout separate from diagnostics."""
        if line.stream == "stdout":
            self.lines.append(line.text)

    def finish(self) -> object:
        """Publish the complete observation."""
        return self.lines


def classify(observation: object, _record: ScopeEvidence) -> Verifier | None:
    """Require positive observations independently of the exit code.

    Parameters
    ----------
    observation
        Finished verifier output.
    _record
        Independent termination evidence.

    Returns
    -------
    Verifier or None
        Verdict when the output is unambiguous.
    """
    if observation == ["pass"]:
        return Verifier.PASS
    if observation == ["fail"]:
        return Verifier.FAIL
    return None


@given(parsers.parse("a {prover} invocation with {event}"), target_fixture="item")
def invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prover: str, event: str
) -> ScopeAttempt:
    """Use tiny executables with literal arguments and an explicit working directory.

    Parameters
    ----------
    tmp_path
        Private executable directory.
    monkeypatch
        Select the local launcher.
    prover
        Kani or Verus command shape.
    event
        Scripted outcome.

    Returns
    -------
    ScopeAttempt
        First invocation in the batch.
    """
    wrapper = tmp_path / "systemd-run"
    wrapper.write_text(
        f"#!{sys.executable}\nimport os,sys\n"
        "args=sys.argv[sys.argv.index('--')+1:]\nos.execv(args[0],args)\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    payload = tmp_path / prover
    payload.write_text(
        f"#!{sys.executable}\nimport os,pathlib,sys\n"
        f"assert sys.argv[-1] == {ARG!r}\n"
        "assert os.environ['VERUS_Z3_PATH'] == '$solver path'\n"
        f"print({'fail' if event == 'failures' else 'pass'!r})\n"
        "pathlib.Path('done').touch()\n"
        f"sys.exit({7 if event in {'failures', 'nonzero'} else 0})\n",
        encoding="utf-8",
    )
    payload.chmod(0o700)
    argv = (str(payload), "--harness", ARG) if prover == "kani" else (str(payload), ARG)
    command = LaunchCommand(
        argv, tmp_path, LaunchEnvironment({"VERUS_Z3_PATH": "$solver path"})
    )
    return ScopeAttempt(prover, 1, command, tmp_path / event)


def install_wire(item: ScopeAttempt, monkeypatch: pytest.MonkeyPatch) -> Wire:
    """Install only the manager, clock, journal and evidence fault boundaries.

    Parameters
    ----------
    item
        Attempt under test.
    monkeypatch
        Replace external ports.

    Returns
    -------
    Wire
        Scripted user manager.
    """
    bus = Wire(item.directory.name, path=item.directory / "scope.json")
    original = storage.publish

    def publish(path: Path, record: ScopeEvidence) -> None:
        """Save the pre-release generation for replay after reporter loss."""
        if record.invocation and not record.active_us:
            bus.live = record
        if all((bus.event == "failures", record.active_us, not record.errors)):
            raise OSError
        original(path, record)

    async def collect(record: ScopeEvidence) -> ScopeEvidence:
        """Produce a single bounded diagnostic for this invocation."""
        await asyncio.sleep(0)
        row = {
            "_BOOT_ID": record.boot.replace("-", ""),
            "USER_UNIT": record.unit,
            "USER_INVOCATION_ID": record.invocation,
            "__MONOTONIC_TIMESTAMP": "250",
            "_COMM": "systemd",
            "MESSAGE": "owned",
        }
        foreign = row | {"USER_UNIT": "another.scope", "MESSAGE": "foreign"}
        return journal.filter_lines(record, (json.dumps(foreign), json.dumps(row)))

    monkeypatch.setattr(
        manager, "connect", mock.AsyncMock(side_effect=lambda: manager.Session(bus))
    )
    monkeypatch.setattr(manager, "controls", lambda _: (set(), 4096))
    monkeypatch.setattr(storage, "time", mock.Mock(monotonic_ns=lambda: 100_000))
    monkeypatch.setattr(journal, "collect", collect)
    monkeypatch.setattr(storage, "publish", publish)
    return bus


wire = pytest.fixture(name="wire")(install_wire)


@when("I run the proof with explicit limits", target_fixture="result")
def execute(item: ScopeAttempt, wire: Wire) -> ScopeEvidence:
    """Dispatch a single real process through the selected public API.

    Parameters
    ----------
    item
        Attempt to run.
    wire
        Manager tracking its receipt.

    Returns
    -------
    ScopeEvidence
        Collected proof and cleanup evidence.
    """
    wire.path = item.directory / "scope.json"
    return asyncio.run(
        run_scoped(item, POLICY, observer=Observation(), classify=classify)
    )


@then(
    parsers.parse(
        "the caller status is {status:d} and the primary outcome is {primary}"
    )
)
def reconcile(result: ScopeEvidence, status: int, primary: str) -> None:
    """Check primary failure and secondary evidence separately.

    Parameters
    ----------
    result
        Collected attempt evidence.
    status
        Expected exit code.
    primary
        Expected primary outcome.
    """
    assert result.status == status, "caller status must survive settlement"
    assert (result.outcome.primary or "pass") == primary, "independent verdicts"
    assert result.outcome.passed == (primary == "pass"), "require positive evidence"
    assert result.journal == ("owned",), "attach the reporter's diagnostic"
    if primary == "verifier":
        assert "receipt: OSError" in result.errors, "preserve disk failure"
        assert "release: ConnectionError" in result.errors, "preserve cleanup failure"
        assert not result.cleaned, "lost acknowledgement cannot establish cleanup"


def normalized(record: ScopeEvidence) -> str:
    """Snapshot all fields after checking the volatile path and identity.

    Parameters
    ----------
    record
        Evidence from the public API.

    Returns
    -------
    str
        Stable JSON with volatile identifiers masked.
    """
    data = dc.asdict(record)
    assert record.active_us is not None, "record activation"
    assert record.inactive_us is not None, "record settlement"
    assert record.started_us < record.active_us < record.inactive_us, "time order"
    assert Path(record.capture).is_file(), "retain capture"
    assert record.token not in record.unit, "keep token private"
    assert record.boot, "record boot"
    for field in ("unit", "token", "capture", "boot"):
        data[field] = f"<{field}>"
    # Keep one field per line so changes to nested values remain local.
    fields = (json.dumps({k: data[k]}, sort_keys=True)[1:-1] for k in sorted(data))
    return "{\n" + ",\n".join(fields) + "\n}"


def reopen(path: Path, record: ScopeEvidence) -> None:
    """Load the typed receipt from disk in a fresh Python process.

    Parameters
    ----------
    path
        Published receipt.
    record
        Expected evidence before serialization.
    """
    code = (
        "import sys;"
        "from rust_prover_tools.scopes import Outcome,ScopeEvidence;"
        "assert not any('rust_prover_tools.scopes.'+m in sys.modules "
        "for m in ('launcher','storage','journal'));"
        "assert not {'pathlib','systemd','dbus_next','rust_prover_tools.supervision'}"
        ".intersection(sys.modules);"
        "import dataclasses,json,pathlib;"
        "from rust_prover_tools.scopes.storage import load;"
        "print(json.dumps(dataclasses.asdict(load(pathlib.Path(sys.argv[1])))))"
    )
    raw = subprocess.check_output([sys.executable, "-c", code, str(path)], timeout=10)
    expected = json.loads(json.dumps(dc.asdict(record)))
    assert json.loads(raw) == expected, "round-trip every field"


@then("another process reads the same record")
def readback(wire: Wire, result: ScopeEvidence, snapshot: SnapshotAssertion) -> None:
    """Pin one complete and one partial generation, preserving every field.

    Parameters
    ----------
    wire
        Manager tracking the receipt.
    result
        Returned evidence.
    snapshot
        Expected normalized receipt.
    """
    reopen(wire.path, result)
    if wire.event in {"success", "missing"}:
        assert normalized(result) == snapshot, "preserve receipt fields"


@then("a second attempt of the same file has a fresh identity")
def repeat(item: ScopeAttempt, wire: Wire, result: ScopeEvidence) -> None:
    """Prove duplicate paths have independent receipts and caller ordinals.

    Parameters
    ----------
    item
        Original proof invocation.
    wire
        Manager reused across attempts.
    result
        First receipt.
    """
    wire.calls.clear()
    wire.state = "active"
    (wire.path.parent.parent / "done").unlink()
    second = execute(
        dc.replace(item, ordinal=2, directory=item.directory.with_name("second")), wire
    )
    assert second.outcome.passed, "repeat must pass"
    assert result.run == second.run, "same run"
    assert (result.ordinal, second.ordinal) == (1, 2), "preserve order"
    assert result.unit != second.unit, "fresh unit"
    assert result.token != second.token, "fresh token"
    assert result.capture != second.capture, "fresh capture"


@then("I can recover the last live generation without relaunching")
def restart(wire: Wire, result: ScopeEvidence, snapshot: SnapshotAssertion) -> None:
    """Restart at the durable consent boundary with an active owned workload.

    Parameters
    ----------
    wire
        Manager retaining the consent generation.
    result
        Original attempt evidence.
    snapshot
        Expected recovered receipt.
    """
    assert wire.live is not None, "persist before release"
    assert wire.live.token == result.token, "same token"
    assert wire.live.unit == result.unit, "same unit"
    wire.event = "restart"
    wire.calls.clear()
    wire.state = "active"
    storage.publish(wire.path, wire.live)
    recovered = asyncio.run(recover_scope(wire.path))
    assert recovered.stops.request == Request.CANCEL, "recovery cancels live work"
    assert recovered.cleaned, "confirm cleanup"
    assert wire.calls.count("StopUnit") == 1, "stop once"
    assert normalized(recovered) == snapshot, "preserve recovery"
    reopen(wire.path, recovered)
    assert asyncio.run(recover_scope(wire.path)) == recovered, "repeat safely"
