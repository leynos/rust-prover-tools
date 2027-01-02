"""Exercise the real helper and pipes without starting systemd."""

from __future__ import annotations

import asyncio
import datetime as dt
import itertools
import json
import sys
import typing as typ
from pathlib import Path
from unittest import mock

import pytest

from rust_prover_tools.scopes import ScopePolicy, launcher
from rust_prover_tools.scopes.models import ScopeAttempt
from rust_prover_tools.supervision.launch_command import (
    LaunchCommand,
    LaunchEnvironment,
)

if typ.TYPE_CHECKING:
    from rust_prover_tools.supervision.models import OutputLine

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="Linux peer credentials"
)


@pytest.mark.parametrize("event", ["allow", "wrong", "close"])
def test_handshake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str) -> None:
    """Only consent allows payload side effects and literal arguments."""
    wrapper = tmp_path / "systemd-run"
    wrapper.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "assert '--user' in sys.argv and '--scope' in sys.argv\n"
        "assert '--expand-environment=no' in sys.argv\n"
        "assert ('--collect' in sys.argv) == ('allow' in sys.argv)\n"
        "assert os.environ.get('DBUS_SESSION_BUS_ADDRESS') != 'payload'\n"
        "args=sys.argv[sys.argv.index('--')+1:]\n"
        "os.execv(args[0],args)\n"
    )
    wrapper.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    command = LaunchCommand(
        (
            sys.executable,
            "-c",
            (
                "import os,sys,pathlib; pathlib.Path('ran').touch(); "
                "print(sys.argv[1], os.environ['VERUS_Z3_PATH']); "
                "print('x'*20000, file=sys.stderr); sys.exit(7)"
            ),
            "$HOME a",
            event,
        ),
        tmp_path,
        LaunchEnvironment(
            {"DBUS_SESSION_BUS_ADDRESS": "payload", "VERUS_Z3_PATH": "literal $"},
            replace=True,
        ),
    )
    asyncio.run(_drive(command, event))
    assert (tmp_path / "ran").exists() == (event == "allow")


async def _drive(command: LaunchCommand, event: str) -> None:
    """Observe the two pipes and ensure the consent channel is single-use."""
    attempt = ScopeAttempt("test", 0, command, Path.cwd(), diagnostic=event != "allow")
    lines: list[OutputLine] = []
    timestamp = dt.datetime(2025, 1, 1, tzinfo=dt.UTC)
    clock = mock.Mock()
    clock.now.return_value = timestamp
    clock.monotonic.side_effect = itertools.chain([12.0], itertools.repeat(15.0))
    running = launcher.start(
        attempt,
        ScopePolicy(5_000_000, 1_000_000),
        identity=("test.scope", "owned"),
        inputs=launcher._LaunchInputs(lines.append, clock),
    )
    try:
        async with asyncio.timeout(5):
            pid = await running.peer()
            group = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").strip()[3:]
            if event == "allow":
                running.release(group)
                with pytest.raises(RuntimeError):
                    running.release(group)
            if event == "wrong":
                with pytest.raises(PermissionError):
                    running.release("/foreign")
            running.close()
            status = await running.task
    finally:
        running.close()
    if event == "allow":
        _check_times(lines, timestamp)
        assert status == 7, "propagate the payload exit code"
        assert any(line.text == "$HOME a literal $" for line in lines)
        assert any(line.stream == "stderr" for line in lines), "drain both streams"
        assert all(len(line.text.encode()) <= 8192 for line in lines), "bound each line"
    else:
        assert status != 0, "never report success after withholding consent"


def _check_times(lines: list[OutputLine], timestamp: dt.datetime) -> None:
    """Check that the launcher used both injected clocks for each line."""
    assert lines, "no output to timestamp"
    for line in lines:
        assert line.timestamp_utc == timestamp, "wrong clock"
        assert line.elapsed_seconds == 3, "wrong elapsed time"


def test_selected_environment() -> None:
    """The launcher and bus must use their selected environment only."""
    from rust_prover_tools.scopes import bus

    source = {"XDG_RUNTIME_DIR": "/private"}
    assert bus._address(source) == "unix:path=/private/bus", "unexpected bus"
    encoded = launcher._environment(LaunchCommand(("true",)), source)
    assert json.loads(encoded) == source, "host environment leaked"
