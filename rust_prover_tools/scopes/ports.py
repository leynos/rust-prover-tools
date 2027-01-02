"""Supply private environment effects to the connection-bound coordinator.

Tests replace these operations without changing the public library API.
"""

from __future__ import annotations

import dataclasses as dc
import time
import typing as typ
from pathlib import Path

from . import journal, launcher, manager, storage

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from .models import ScopeAttempt, ScopeEvidence
    from .policy import ScopePolicy


@dc.dataclass
class _Files:
    """Supply persistence and the monotonic deadline clock."""

    clock: cabc.Callable[[], int] = time.monotonic_ns

    prepare: cabc.Callable[[ScopeAttempt, ScopePolicy], ScopeEvidence] = storage.prepare
    load: cabc.Callable[[Path], ScopeEvidence] = storage.load
    publish: cabc.Callable[[Path, ScopeEvidence], None] = dc.field(
        default_factory=lambda: storage.publish
    )
    reserve: cabc.Callable[[Path, str], bool] = storage.reserve

    def remaining(self, deadline: float) -> float:
        """Convert an absolute deadline to an event-loop duration."""
        return deadline - self.clock() / 1e9


@dc.dataclass
class _Runtime:
    """Supply manager, process and observation operations."""

    connect: cabc.Callable[[], cabc.Awaitable[manager.Manager]] = dc.field(
        default_factory=lambda: manager.connect
    )
    collect: cabc.Callable[[ScopeEvidence], cabc.Awaitable[ScopeEvidence]] = dc.field(
        default_factory=lambda: journal.collect
    )
    priority: launcher._PriorityInputs | None = None
    launch: cabc.Callable[..., launcher.Running] = launcher.start
    controls: cabc.Callable[[manager.Snapshot], tuple[set[str], int | None]] = dc.field(
        default_factory=lambda: manager.controls
    )
    open_capture: cabc.Callable[..., typ.TextIO] = Path.open


@dc.dataclass
class _Ports:
    """Assemble dependencies once at the private entry point."""

    files: _Files = dc.field(default_factory=_Files)
    runtime: _Runtime = dc.field(default_factory=_Runtime)
