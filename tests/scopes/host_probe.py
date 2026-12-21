"""Explicit disposable container tests. Never discover in the ordinary suite."""

from __future__ import annotations

import asyncio
import os
import sys
import typing as typ
from pathlib import Path

import pytest

from rust_prover_tools.scopes import (
    Cause,
    ScopeAttempt,
    ScopePolicy,
    Verifier,
    manager,
    run_scoped,
)
from rust_prover_tools.supervision.launch_command import LaunchCommand

from .retention_support import command, exercise, membership

if typ.TYPE_CHECKING:
    from rust_prover_tools.scopes import ScopeEvidence

FIXTURE_UID = 1000


@pytest.fixture(autouse=True)
def require_fixture() -> None:
    """Fail closed before contacting a manager or launching a workload."""
    if any((
        os.getenv("SCOPE_FIXTURE") != "1",
        not Path("/run/.containerenv").exists(),
        os.getuid() != FIXTURE_UID,
        sys.version_info[:2] != (3, 14),
        membership("self").name != "scope-reporter.service",
    )):
        pytest.fail("requires the isolated Rocky scope fixture")


@pytest.mark.parametrize("outcome", ["success", "timeout"])
def test_retention(tmp_path: Path, outcome: str) -> None:
    """Observe terminal evidence, collision, collection and deliberate reuse.

    Parameters
    ----------
    tmp_path : Path
        Isolated receipt directory.
    outcome : str
        Expected manager result.
    """
    asyncio.run(exercise(tmp_path, outcome))


@pytest.mark.parametrize("case", ["success", "seven", "cancel", "deadline"])
def test_library(tmp_path: Path, case: str) -> None:
    """Run the installed interpreter and read back durable outcomes.

    Parameters
    ----------
    tmp_path : Path
        Isolated receipt directory.
    case : str
        Payload and stop scenario.
    """
    asyncio.run(_smoke(tmp_path, case))


async def _smoke(root: Path, case: str) -> None:
    """Require actual exit evidence, unload, journal access and child absence."""
    action = {
        "success": "sys.exit(0)",
        "seven": "sys.exit(7)",
        "cancel": "time.sleep(30)",
        "deadline": "time.sleep(30)",
    }[case]
    code = "import os,sys,time; print(os.getpid(), flush=True); " + action
    item = ScopeAttempt(
        "fixture", 0, LaunchCommand((sys.executable, "-c", code)), root / "proof"
    )
    policy = ScopePolicy(
        2_000_000, 500_000, cpu_percent=50, tasks=24, memory_bytes=134217728
    )
    capture = item.directory / "output.log"

    def cancel() -> bool:
        """Wait for proof output before requesting cancellation."""
        return case == "cancel" and "stdout " in capture.read_text(encoding="utf-8")

    def classify(_: object, evidence: ScopeEvidence) -> Verifier:
        """Use an explicit fixture verdict only after observing the payload."""
        if "stdout " in capture.read_text(encoding="utf-8") and evidence.status == 0:
            return Verifier.PASS
        return Verifier.FAIL

    record = await run_scoped(item, policy, cancellation=cancel, classify=classify)
    print(record, flush=True)
    if not record.cleaned or record.outcome.passed != (case == "success"):
        pytest.fail("unexpected settlement or verdict")
    expected = {"success": 0, "seven": 7, "cancel": -15, "deadline": -15}
    if record.status != expected[case] or record.errors:
        pytest.fail("lost caller status or mandatory evidence")
    if case == "deadline" and record.stops.cause != Cause.RUNTIME:
        pytest.fail("missing positive runtime attribution")
    if case == "cancel" and not record.interrupted:
        pytest.fail("lost cancellation")
    await _readback(record, capture)


async def _readback(record: ScopeEvidence, capture: Path) -> None:
    """Verify absence and reopen the sidecar from a separate interpreter."""
    bus = await manager.connect()
    try:
        if not await bus.absent(record.unit):
            pytest.fail("unit remained loaded")
    finally:
        bus.close()
    pid = next(
        line.split()[1]
        for line in capture.read_text(encoding="utf-8").splitlines()
        if line.startswith("stdout ")
    )
    if (Path("/proc") / pid).exists():
        pytest.fail("payload survived settlement")
    check = await command(
        sys.executable,
        "-c",
        "from rust_prover_tools.scopes.storage import load; "
        "from pathlib import Path; import sys; "
        "print(load(Path(sys.argv[1])).invocation)",
        str(capture.parent / "scope.json"),
    )
    if check.exit_code:
        pytest.fail("fresh interpreter could not decode the receipt")
    if (check.stdout or "").strip() != record.invocation:
        pytest.fail("fresh interpreter could not recover the invocation")
