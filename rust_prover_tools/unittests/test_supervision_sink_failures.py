"""Hold each diagnostic sink's failures apart from the other sink's evidence."""

from __future__ import annotations

import dataclasses as dc

import pytest

from rust_prover_tools.supervision import Diagnostics, MemorySink


class _FailsOnKind:
    """A sink that raises a chosen failure on one record kind."""

    def __init__(self, error: BaseException, kind: str = "run-finish") -> None:
        """Remember the failure and the record kind that triggers it."""
        self._error = error
        self._kind = kind

    def write(self, record: dict[str, object]) -> None:
        """Raise on the trigger record and accept everything else."""
        if record.get("record") == self._kind:
            raise self._error

    def flush(self) -> None:
        """Do nothing; writes fail synchronously."""

    @property
    def offset(self) -> int:
        """Report no bytes, because this sink stores nothing."""
        return 0


class _FlushFails:
    """A sink that accepts writes but refuses to flush."""

    def __init__(self, error: BaseException) -> None:
        """Remember the failure the flush must replay."""
        self._error = error

    def write(self, record: dict[str, object]) -> None:
        """Accept one record; the failure is on flush."""

    def flush(self) -> None:
        """Refuse the flush."""
        raise self._error

    @property
    def offset(self) -> int:
        """Report no bytes, because this sink stores nothing."""
        return 0


def test_a_failing_jsonl_sink_does_not_stop_the_human_record() -> None:
    """One destination's failure must not starve the other of evidence.

    The human job log is what survives a runner loss, so a JSONL sink that
    raises a runtime failure while closing the run cannot be allowed to skip
    the `run-finish` record the human log would otherwise receive.
    """
    human = MemorySink()
    failure = RuntimeError("the jsonl sink broke")
    diagnostics = Diagnostics(human=human, jsonl=_FailsOnKind(failure))

    with pytest.raises(RuntimeError, match="jsonl sink broke"):
        diagnostics.emit({"record": "run-finish"})

    assert human.records, "the human sink never received the closing record"
    assert human.records[0]["record"] == "run-finish"
    assert diagnostics.error is failure


def test_a_failing_human_sink_does_not_stop_the_jsonl_record() -> None:
    """The durable copy is written even when the human log is the one failing."""
    jsonl = MemorySink()
    failure = RuntimeError("the human sink broke")
    diagnostics = Diagnostics(jsonl=jsonl, human=_FailsOnKind(failure))

    with pytest.raises(RuntimeError, match="human sink broke"):
        diagnostics.emit({"record": "run-finish"})

    assert jsonl.records, "the JSONL sink never received the closing record"
    assert diagnostics.error is failure


def test_both_sink_failures_retain_only_the_first() -> None:
    """The first failure is the one reported when both sinks fail."""
    first = RuntimeError("the jsonl sink broke")
    second = RuntimeError("the human sink broke")
    diagnostics = Diagnostics(
        jsonl=_FailsOnKind(first),
        human=_FailsOnKind(second),
    )

    with pytest.raises(RuntimeError, match="jsonl sink broke"):
        diagnostics.emit({"record": "run-finish"})

    assert diagnostics.error is first


@dc.dataclass(slots=True)
class _CountsFlushes(MemorySink):
    """A memory sink that records how often it was flushed."""

    flushes: int = 0

    def flush(self) -> None:
        """Count the flush and defer to the base implementation."""
        self.flushes += 1
        super().flush()


def test_a_flush_failure_does_not_stop_the_other_sink() -> None:
    """Flushing one destination still flushes the other."""
    failure = RuntimeError("the flush failed")
    other = _CountsFlushes()
    diagnostics = Diagnostics(jsonl=_FlushFails(failure), human=other)

    with pytest.raises(RuntimeError, match="flush failed"):
        diagnostics.flush()

    assert other.flushes == 1, "the other sink was skipped"
    assert diagnostics.error is failure


def test_an_oserror_is_retained_rather_than_raised() -> None:
    """A storage failure is evidence the journal reports, not a raised fault."""
    human = MemorySink()
    diagnostics = Diagnostics(
        human=human,
        jsonl=_FailsOnKind(OSError("the destination is full")),
    )

    assert diagnostics.emit({"record": "run-finish"}) is None
    assert isinstance(diagnostics.error, OSError)
    assert human.records, "the human sink never received the record"


def test_cancellation_is_not_caught_as_a_sink_failure() -> None:
    """`BaseException` control flow must escape without being remembered."""
    diagnostics = Diagnostics(
        jsonl=_FailsOnKind(_CancelledAfterJsonl()),
    )

    with pytest.raises(_CancelledAfterJsonl):
        diagnostics.emit({"record": "run-finish"})

    assert diagnostics.error is None


class _CancelledAfterJsonl(BaseException):
    """A stand-in for cancellation arriving while evidence is written."""


def test_a_storage_failure_does_not_hide_a_fatal_one() -> None:
    """The first failure is evidence; the first fatal one is still raised.

    A JSONL write that fails with an `OSError` is delivery evidence, but the
    human sink's `RuntimeError` was already fatal to the caller, so both sinks
    are attempted and the fatal failure is the one that propagates.
    """
    storage = OSError("the jsonl sink broke")
    fatal = RuntimeError("the human sink broke")
    diagnostics = Diagnostics(
        jsonl=_FailsOnKind(storage),
        human=_FailsOnKind(fatal),
    )

    with pytest.raises(RuntimeError, match="human sink broke"):
        diagnostics.emit({"record": "run-finish"})

    assert diagnostics.error is storage
