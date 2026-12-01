"""Hold live selection confirmation at an ambiguous description opening."""

from __future__ import annotations

from rust_prover_tools.supervision import (
    ExecutionStatus,
    StopReason,
)
from rust_prover_tools.supervision.kani import KaniAdapter
from rust_prover_tools.unittests.kani_harness_classifier_support import (
    _evidence,
    _finish,
    _log,
    _observed_log,
)

#: The description a stopped attempt can read before its frame closes.
_AMBIGUOUS_DESCRIPTION = [
    '\t - Description: "first embedded"',
    "Checking harness fake...",
    "ordinary continuation",
    'last"',
]


def test_an_inline_quote_description_freezes_live_confirmation() -> None:
    """A stopped attempt credits only selections read before the opening.

    Kani escapes nothing inside a description, so the quotation mark ending
    this opening can be embedded content. Later harness output could therefore
    be prose, and the stopped attempt must not name it as an execution.
    """
    log = _log("verified", "harnesses::verified")
    description = next(
        index for index, line in enumerate(log) if "Description:" in line
    )
    log[description : description + 1] = _AMBIGUOUS_DESCRIPTION
    # Stop while the description frame is still open: the corpus's real
    # `Location:` line follows, and reaching it would end the prose.
    observer = _observed_log(log[: description + len(_AMBIGUOUS_DESCRIPTION)])

    assert "fake" not in observer.facts.selection_records
    assert observer.facts.confirmed_records == ("harnesses::verified",)

    classification = KaniAdapter().classify(
        _evidence(
            "harnesses::verified",
            stop=StopReason.TIMEOUT,
            exit_code=None,
            detail="timed out",
        ),
        _finish(observer),
    )

    assert classification.status is ExecutionStatus.TIMED_OUT
    assert classification.observed == ("alpha::harnesses::verified",)


def test_a_genuine_selection_before_the_opening_stays_confirmed() -> None:
    """Freezing confirmation keeps the selection read before the frame."""
    log = _log("verified", "harnesses::verified")
    description = next(
        index for index, line in enumerate(log) if "Description:" in line
    )
    log[description : description + 1] = _AMBIGUOUS_DESCRIPTION
    observer = _observed_log(
        log[: description + len(_AMBIGUOUS_DESCRIPTION) + 1],
    )

    assert observer.facts.confirmed_records == ("harnesses::verified",)


def test_a_single_line_description_does_not_freeze_confirmation() -> None:
    """A description followed by a field really closed, so parsing resumes.

    Two compiled copies of one pretty name print two selection records with
    ordinary single-line descriptions. Neither opening is ambiguous, so both
    stay confirmed and the live facts can report the duplicate.
    """
    observer = _observed_log([
        "Checking harness collision_proof...",
        '\t - Description: "first"',
        "\t - Location: src/lib.rs:1:1 in function collision_proof",
        "Checking harness collision_proof...",
    ])

    assert observer.facts.selection_records == (
        "collision_proof",
        "collision_proof",
    )
    assert observer.facts.confirmed_records == (
        "collision_proof",
        "collision_proof",
    )


def test_a_complete_log_still_uses_the_parsed_blocks() -> None:
    """A complete log is classified from the parse, not the live confirmation."""
    log = _log("verified", "harnesses::verified")
    description = next(
        index for index, line in enumerate(log) if "Description:" in line
    )
    log[description : description + 1] = _AMBIGUOUS_DESCRIPTION
    observer = _observed_log(log)

    classification = KaniAdapter().classify(
        _evidence("harnesses::verified"), _finish(observer)
    )

    assert classification.status is ExecutionStatus.PASSED
    assert classification.observed == ("alpha::harnesses::verified",)
