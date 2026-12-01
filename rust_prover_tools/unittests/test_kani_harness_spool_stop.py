"""Hold a supervisor stop to the spool failure it also carries."""

from __future__ import annotations

from rust_prover_tools.supervision import (
    ExecutionStatus,
    HarnessSpec,
    StopReason,
)
from rust_prover_tools.supervision.kani import KaniAdapter
from rust_prover_tools.unittests.kani_harness_classifier_support import (
    _evidence,
    _no_spool,
)


def test_a_timeout_still_reports_the_spool_failure() -> None:
    """The stop status wins, but the lost evidence trail is not discarded."""
    adapter = KaniAdapter(spool_factory=_no_spool)
    observation = adapter.observer(HarnessSpec("alpha", "harnesses::verified")).finish()
    assert observation.spool_error == "OSError: no spool"

    classification = adapter.classify(
        _evidence("harnesses::verified", stop=StopReason.TIMEOUT),
        observation,
    )

    assert classification.status is ExecutionStatus.TIMED_OUT
    assert "cannot retain the verifier log" in classification.detail
    assert "no spool" in classification.detail
