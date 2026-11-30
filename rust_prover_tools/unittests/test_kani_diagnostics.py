"""Hold the JSONL boundary rule to its explicit, named preparation step."""

from __future__ import annotations

import contextlib
import io
import typing as typ
from pathlib import Path

import pytest

from rust_prover_tools.kani_diagnostics import (
    _close_tolerating_closed_reader,
    open_destinations,
    prepare_and_open_diagnostics,
    prepare_jsonl_destination,
)
from rust_prover_tools.supervision import (
    Diagnostics,
    DiagnosticSinks,
    JsonlSink,
    MemorySink,
    SupervisionConfig,
    jsonl_next_offset,
)
from rust_prover_tools.unittests.supervision_doubles import unwritten

#: A JSONL record whose last byte is not a line boundary.
_PARTIAL = b'{"record": "output"}'


def _partial(path: Path) -> Path:
    """Return a JSONL destination whose final record has no newline."""
    path.write_bytes(_PARTIAL)
    return path


def test_preparation_completes_a_partial_record(tmp_path: Path) -> None:
    """The explicit step appends the boundary byte and names the next offset."""
    path = _partial(tmp_path / "evidence.jsonl")

    offset = prepare_jsonl_destination(path)

    assert offset == len(_PARTIAL) + 1
    assert path.read_bytes() == _PARTIAL + b"\n"
    assert prepare_jsonl_destination(path) == offset
    assert path.read_bytes() == _PARTIAL + b"\n", "a prepared file was rewritten"


def test_opening_never_prepares_the_jsonl_boundary(tmp_path: Path) -> None:
    """A direct opener leaves a partial record exactly as it found it."""
    path = _partial(tmp_path / "evidence.jsonl")

    with contextlib.ExitStack() as stack:
        diagnostics = open_destinations(
            stack,
            DiagnosticSinks(jsonl_path=path),
            human_stream=None,
            max_line_bytes=1024,
        )

        assert isinstance(diagnostics.jsonl, JsonlSink)
        assert diagnostics.jsonl.offset == 0

    assert path.read_bytes() == _PARTIAL


def test_the_opener_names_the_preparation_it_performs(tmp_path: Path) -> None:
    """The named opener repairs once, and its sinks start at that offset.

    The repaired offset is where the first record lands, so a run that follows
    an unterminated record writes into a file with exactly one new boundary
    byte and no duplicated record.
    """
    path = _partial(tmp_path / "evidence.jsonl")
    config = SupervisionConfig(sinks=DiagnosticSinks(jsonl_path=path))
    repaired = len(_PARTIAL) + 1

    with prepare_and_open_diagnostics(config, None) as diagnostics:
        assert isinstance(diagnostics.jsonl, JsonlSink)
        assert diagnostics.jsonl.offset == repaired

    assert path.read_bytes() == _PARTIAL + b"\n", "the boundary was written twice"
    assert jsonl_next_offset(path) == repaired


def test_a_provided_diagnostics_skips_preparation(tmp_path: Path) -> None:
    """A caller-owned object is yielded unchanged and nothing is written."""
    from rust_prover_tools.supervision import Diagnostics, MemorySink

    path = _partial(tmp_path / "evidence.jsonl")
    config = SupervisionConfig(sinks=DiagnosticSinks(jsonl_path=path))
    provided = Diagnostics(jsonl=MemorySink())

    with prepare_and_open_diagnostics(config, provided) as diagnostics:
        assert diagnostics is provided

    assert path.read_bytes() == _PARTIAL


def test_the_offset_query_never_writes(tmp_path: Path) -> None:
    """A partial record and a missing destination are both left untouched."""
    path = _partial(tmp_path / "evidence.jsonl")
    missing = tmp_path / "missing.jsonl"

    assert jsonl_next_offset(path) == len(_PARTIAL) + 1
    assert path.read_bytes() == _PARTIAL
    assert jsonl_next_offset(missing) == 0
    assert unwritten(missing), "the query created the destination"


def test_a_jsonl_destination_may_not_alias_the_human_stream(
    tmp_path: Path,
) -> None:
    """The effective human stream and the JSONL file cannot be one handle."""
    path = tmp_path / "evidence.jsonl"
    path.touch()
    config = SupervisionConfig(sinks=DiagnosticSinks(jsonl_path=path))

    with (
        path.open("a", encoding="utf-8") as handle,
        pytest.raises(ValueError, match="human stream"),
        prepare_and_open_diagnostics(config, None, human_stream=handle),
    ):
        pass


def test_a_report_destination_may_not_alias_the_human_stream(
    tmp_path: Path,
) -> None:
    """The effective human stream and the report file cannot be one handle."""
    path = tmp_path / "report.json"
    path.touch()
    config = SupervisionConfig(sinks=DiagnosticSinks(report_path=path))

    with (
        path.open("a", encoding="utf-8") as handle,
        pytest.raises(ValueError, match="report destination"),
        prepare_and_open_diagnostics(config, None, human_stream=handle),
    ):
        pass


def test_a_configured_human_path_replaces_the_fallback_stream(
    tmp_path: Path,
) -> None:
    """A human path wins, so an aliased fallback stream is never used."""
    path = tmp_path / "report.json"
    path.touch()
    config = SupervisionConfig(
        sinks=DiagnosticSinks(
            human_path=tmp_path / "human.log",
            report_path=path,
        )
    )

    with (
        path.open("a", encoding="utf-8") as handle,
        prepare_and_open_diagnostics(config, None, human_stream=handle) as opened,
    ):
        assert opened.human is not None


def test_a_provided_diagnostics_still_validates_the_configured_sinks(
    tmp_path: Path,
) -> None:
    """An override cannot hide two configured roles naming one file."""
    shared = tmp_path / "evidence.jsonl"
    shared.touch()
    config = SupervisionConfig(
        sinks=DiagnosticSinks(jsonl_path=shared, report_path=shared)
    )
    provided = Diagnostics(jsonl=MemorySink())

    with (
        pytest.raises(ValueError, match="distinct"),
        prepare_and_open_diagnostics(config, provided),
    ):
        pass


class _CloseFailingStream(io.StringIO):
    """An owned text stream whose first close replays a storage failure."""

    def __init__(self, error: Exception) -> None:
        """Remember the failure the first close must replay."""
        super().__init__()
        self._error = error

    def close(self) -> None:
        """Fail the way a pending flush would, then close normally."""
        error, self._error = self._error, None
        super().close()
        if error is not None:
            raise error


def test_an_owned_human_stream_tolerates_a_closed_reader() -> None:
    """A close-time broken pipe is delivery failure, not a run failure."""
    handle = _CloseFailingStream(BrokenPipeError())

    _close_tolerating_closed_reader(handle)


def test_an_owned_human_stream_keeps_other_storage_failures() -> None:
    """A close failure other than a broken pipe still reaches the caller."""
    handle = _CloseFailingStream(OSError("the destination is full"))

    with pytest.raises(OSError, match="destination is full"):
        _close_tolerating_closed_reader(handle)


def _open_human_path_over(
    monkeypatch: pytest.MonkeyPatch,
    handle: io.StringIO,
) -> None:
    """Make the human-path opener return `handle` instead of a real file."""
    original = Path.open

    def fake_open(self: Path, *args: object, **kwargs: object) -> typ.TextIO:
        """Return the prepared stream for the human destination only."""
        del args, kwargs
        if self.name == "human.log":
            return handle
        return original(self)

    monkeypatch.setattr(Path, "open", fake_open)


def test_the_opener_tolerates_a_close_time_broken_pipe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owned human stream is closed through the tolerant helper.

    A reader that closed early must not make the context manager replace the
    run's status, so exiting the opener neither raises nor hides the reason.
    """
    handle = _CloseFailingStream(BrokenPipeError())
    _open_human_path_over(monkeypatch, handle)
    config = SupervisionConfig(sinks=DiagnosticSinks(human_path=tmp_path / "human.log"))

    with prepare_and_open_diagnostics(config, None):
        pass


def test_the_opener_keeps_a_close_time_storage_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the delivery failure is suppressed; real storage errors surface."""
    handle = _CloseFailingStream(OSError("the destination is full"))
    _open_human_path_over(monkeypatch, handle)
    config = SupervisionConfig(sinks=DiagnosticSinks(human_path=tmp_path / "human.log"))

    with (
        pytest.raises(OSError, match="destination is full"),
        prepare_and_open_diagnostics(config, None),
    ):
        pass
