"""Hold spool write failures to recorded evidence instead of an escape."""

from __future__ import annotations

import typing as typ

from rust_prover_tools.supervision import (
    ExecutionStatus,
    OutputLine,
)
from rust_prover_tools.supervision.kani import KaniAdapter, KaniObserver
from rust_prover_tools.unittests.kani_harness_classifier_support import (
    _evidence,
    _finish,
)
from rust_prover_tools.unittests.supervision_doubles import VirtualClock

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class _FailingWriteSpool:
    """A spool whose writes fail as a full filesystem would."""

    def __init__(self) -> None:
        """Start with no writes attempted."""
        self.writes = 0

    def write(self, text: str) -> None:
        """Refuse one write and count the attempt."""
        del text
        self.writes += 1
        msg = "the spool could not be written"
        raise OSError(msg)

    @staticmethod
    def lines() -> cabc.Iterator[str]:
        """Yield nothing: no line was retained."""
        return iter(())

    @staticmethod
    def close() -> None:
        """Release nothing, as the attempt boundary would."""


def test_a_spool_write_failure_is_recorded_and_stops_writes() -> None:
    """A failed write names the error and does not abort the run.

    The write failure is evidence about this harness, not a run failure. It
    must stop further writes, leave the retained-byte count unchanged, and
    classify the harness as an error through the immutable observation.
    """
    spool = _FailingWriteSpool()
    observer = KaniObserver(spool_factory=lambda: spool)
    clock = VirtualClock()
    for text in (
        "Kani Rust Verifier 0.67.0 (cargo plugin)",
        "Checking harness harnesses::verified...",
    ):
        observer.observe(
            OutputLine(
                stream="stdout",
                text=text,
                timestamp_utc=clock.now(),
                elapsed_seconds=0.0,
            )
        )

    observation = _finish(observer)

    assert spool.writes == 1, "a failed spool received a later write"
    assert observer._written == 0, "a failed write was charged to the budget"
    assert observation.spool_error == "OSError: the spool could not be written"

    classification = KaniAdapter().classify(
        _evidence("harnesses::verified"), observation
    )

    assert classification.status is ExecutionStatus.ERROR
    assert "cannot retain the verifier log" in classification.detail
    assert "could not be written" in classification.detail
