"""Shared doubles for the supervision runner teardown tests."""

from __future__ import annotations

import typing as typ

from rust_prover_tools.supervision import (
    ExecutionStatus,
    HarnessClassification,
    HarnessSpec,
    ProofVerdict,
    ResourceSample,
)
from rust_prover_tools.unittests.supervision_runner_support import NullObserver

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt

    from rust_prover_tools.supervision import AttemptEvidence


class _ProbeFailedError(RuntimeError):
    """The test probe failed while sampling."""

    def __init__(self) -> None:
        """Record the failure."""
        super().__init__("probe failed")


class _ExplodingProbe:
    """A probe whose first sample fails, to prove the monitor surfaces it."""

    def sample(
        self,
        spec: HarnessSpec,
        *,
        group_id: int | None,
        started_at: dt.datetime,
        started_monotonic: float,
    ) -> ResourceSample:
        """Raise instead of measuring."""
        del spec, group_id, started_at, started_monotonic
        raise _ProbeFailedError


class _UnreadableSpool:
    """A spool that accepts writes but fails when the log is read back."""

    def __init__(self, attempts: list[int]) -> None:
        """Record each read attempt in the caller's list."""
        self._attempts = attempts

    def write(self, text: str) -> None:
        """Accept one piece of the log; the failure is on read."""

    def lines(self) -> cabc.Iterator[str]:
        """Record the read attempt, then fail as a flush failure would."""
        self._attempts.append(1)
        msg = "the spool could not be read"
        raise OSError(msg)

    def close(self) -> None:
        """Release nothing."""


class _UnclosableObserver(NullObserver):
    """An observer whose cleanup always fails."""

    def close(self) -> None:
        """Fail as a released handle or a broken spool would."""
        msg = "the spool could not be closed"
        raise RuntimeError(msg)


class _UnclosableAdapter:
    """An adapter that always supplies the failing observer."""

    def observer(self, spec: HarnessSpec) -> _UnclosableObserver:
        """Return the observer whose close raises."""
        del spec
        return _UnclosableObserver()

    def classify(
        self,
        evidence: AttemptEvidence,
        observation: object,
    ) -> HarnessClassification:
        """Report a clean exit as PASSED; the test is about its close."""
        del observation
        if evidence.exit_code == 0:
            return HarnessClassification(
                status=ExecutionStatus.PASSED,
                proof_verdict=ProofVerdict.PASSED,
            )
        return HarnessClassification(status=ExecutionStatus.INTERRUPTED)
