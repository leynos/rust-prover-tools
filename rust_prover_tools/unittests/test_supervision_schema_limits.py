"""Hold schema value checks to their numeric and nullability boundaries."""

from __future__ import annotations

import json
import typing as typ

import pytest

from rust_prover_tools.supervision import (
    EvidenceFormatError,
    MemorySink,
    decode_jsonl,
    decode_measurement,
    report_document,
    validate_report_document,
)
from rust_prover_tools.supervision.schema_values import require_str
from rust_prover_tools.unittests.supervision_evidence_support import (
    _record,
    _report,
    _valid_record,
)

#: An integer far beyond the range a float can represent.
_HUGE = 10**400


@pytest.mark.parametrize("duration", [_HUGE, -_HUGE])
def test_a_large_integer_duration_stays_within_the_error_boundary(
    duration: int,
) -> None:
    """An integer beyond float range is finite; only its sign can refuse it."""
    document = report_document(_report())
    results = typ.cast("list[dict[str, object]]", document["results"])
    results[0]["duration_seconds"] = duration

    if duration < 0:
        with pytest.raises(EvidenceFormatError, match="duration_seconds"):
            validate_report_document(document)
    else:
        validate_report_document(document)


def test_a_null_detail_is_refused_and_an_empty_detail_is_kept() -> None:
    """`detail` is always written: null is ambivalent, empty is a valid none."""
    null_document = report_document(_report())
    null_results = typ.cast("list[dict[str, object]]", null_document["results"])
    null_results[0]["detail"] = None
    with pytest.raises(EvidenceFormatError, match="detail"):
        validate_report_document(null_document)

    empty_document = report_document(_report())
    empty_results = typ.cast("list[dict[str, object]]", empty_document["results"])
    empty_results[0]["detail"] = ""
    validate_report_document(empty_document)


def test_a_disabled_watchdog_is_accepted_by_the_run_start_reader() -> None:
    """A run-start record may say the watchdog is disabled."""
    sink = MemorySink()
    sink.write(_record(watchdog_threshold_bytes=None))

    (record,) = decode_jsonl(sink.text)

    assert record["watchdog_threshold_bytes"] is None


def test_a_negative_watchdog_threshold_is_refused() -> None:
    """A byte floor is a count, so it cannot be negative."""
    sink = MemorySink()
    sink.write(_record(watchdog_threshold_bytes=-1))

    with pytest.raises(EvidenceFormatError, match="watchdog_threshold_bytes"):
        decode_jsonl(sink.text)


def test_a_zero_watchdog_threshold_is_accepted() -> None:
    """A zero floor is a configured watchdog, distinct from a disabled one."""
    sink = MemorySink()
    sink.write(_record(watchdog_threshold_bytes=0))

    (record,) = decode_jsonl(sink.text)

    assert record["watchdog_threshold_bytes"] == 0


def test_an_optional_string_is_not_implicitly_emptiable() -> None:
    """Nullability and empty-string permission are separate schema facts."""
    require_str(None, subject="field", optional=True)
    require_str("", subject="field", emptiable=True)

    with pytest.raises(EvidenceFormatError, match="empty string"):
        require_str("", subject="field", optional=True)


def test_an_empty_finished_at_is_refused() -> None:
    """A nullable timestamp is never an empty string."""
    document = report_document(_report())
    results = typ.cast("list[dict[str, object]]", document["results"])
    results[0]["finished_at"] = ""

    with pytest.raises(EvidenceFormatError, match="finished_at"):
        validate_report_document(document)


def test_an_empty_last_output_is_kept_in_report_and_record() -> None:
    """A decoded output line may be empty, so both readers keep it."""
    document = report_document(_report())
    results = typ.cast("list[dict[str, object]]", document["results"])
    results[0]["last_output"] = ""
    validate_report_document(document)

    record = _valid_record("harness-finish")
    record["last_output"] = ""
    (decoded,) = decode_jsonl(json.dumps(record))

    # The value is read back from the decoded record, so compare it directly:
    # the assertion is about the retained text, not about falsiness.
    assert decoded["last_output"] is not None
    assert not decoded["last_output"]


def test_an_unavailable_measurement_needs_a_non_empty_reason() -> None:
    """A measurement must carry either a value or a usable explanation."""
    decode_measurement({"value": 0})
    decode_measurement({"unavailable_reason": "the counter is absent"})

    with pytest.raises(EvidenceFormatError, match="unavailable_reason"):
        decode_measurement({"unavailable_reason": ""})
