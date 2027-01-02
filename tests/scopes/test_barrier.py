"""Check consent without starting any manager units."""

from __future__ import annotations

import dataclasses
import os
import socket
import sys
import typing as typ
from time import monotonic

import pytest

from .barrier import await_consent, release

if typ.TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux credentials")


@dataclasses.dataclass
class ScriptedManager:
    """Supply independent identity and containment observations."""

    owner: str = ":1.7"
    description: str = "attempt"
    member: int = 0

    def owns(self, pid: int) -> bool:
        """Check the referenced incarnation and waiting peer."""
        return (self.owner, self.description, self.member) == (":1.7", "attempt", pid)


@pytest.mark.parametrize(
    "event",
    ["allow", "eof", "cancel", "expired", "owner", "description", "member", "uid"],
)
def test_release(tmp_path: Path, event: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a live, owned and authorized peer may run the marker payload."""
    marker = tmp_path / "ran"
    manager = ScriptedManager(member=os.getpid())
    if event in {"owner", "description", "member"}:
        setattr(manager, event, "replacement")
    reporter, helper = socket.socketpair()
    if event == "uid":
        monkeypatch.setattr(os, "getuid", lambda: -1)
    with reporter, helper:
        if event != "eof":
            release(
                reporter,
                manager.owns,
                lambda: event == "cancel",
                monotonic() + (-1 if event == "expired" else 5),
            )
        else:
            reporter.close()
        if await_consent(helper, monotonic() + 5):
            marker.touch()
        assert marker.exists() == (event == "allow")
        helper.settimeout(1)
        assert helper.recv(1) == b"", "release channel must close after consent"
