"""Supply private environment effects to the connection-bound coordinator.

Tests replace these operations without changing the public library API.
"""

from __future__ import annotations

import dataclasses as dc
import time
import typing as typ

from . import journal, launcher, manager, storage

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from .models import ScopeAttempt, ScopeEvidence
    from .policy import ScopePolicy


@dc.dataclass
class _Ports:
    """Supply environment effects privately at the coordinator boundary."""

    connect: cabc.Callable[[], cabc.Awaitable[manager.Manager]] = dc.field(
        default_factory=lambda: manager.connect
    )
    collect: cabc.Callable[[ScopeEvidence], cabc.Awaitable[ScopeEvidence]] = dc.field(
        default_factory=lambda: journal.collect
    )
    clock: cabc.Callable[[], int] = dc.field(default_factory=lambda: time.monotonic_ns)

    launch: cabc.Callable[..., launcher.Running] = dc.field(
        default_factory=lambda: launcher.start
    )
    prepare: cabc.Callable[[ScopeAttempt, ScopePolicy], ScopeEvidence] = dc.field(
        default_factory=lambda: storage.prepare
    )
    load: cabc.Callable[[Path], ScopeEvidence] = dc.field(
        default_factory=lambda: storage.load
    )
    publish: cabc.Callable[[Path, ScopeEvidence], None] = dc.field(
        default_factory=lambda: storage.publish
    )
    reserve: cabc.Callable[[Path, str], bool] = dc.field(
        default_factory=lambda: storage.reserve
    )
