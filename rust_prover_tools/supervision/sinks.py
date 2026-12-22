"""Write live evidence to a human job log and to versioned JSONL.

Both sinks flush after every record. That is the whole point: the Cuprum source
plan notes that the job log was the only evidence that survived the runner
loss, so an unflushed record is worth nothing when the runner dies. The JSONL
sink also tracks its byte offset, so each harness result can name where its own
evidence begins.

Records are bounded. A verbose prover can emit a line of arbitrary length, and
a single pathological line must not size the run's memory or the log. The
sinks truncate with an explicit marker rather than silently, because a reader
must be able to tell a short line from a cut one.
"""

from __future__ import annotations

import contextlib
import dataclasses as dc
import os
import typing as typ

from rust_prover_tools.supervision.formatting import (
    JSONL_SCHEMA_VERSION,
    MIN_LINE_BYTES,
    bounded_text,
    fit_record,
    normalise,
    utc_text,
)
from rust_prover_tools.supervision.human import render_human

if typ.TYPE_CHECKING:
    import collections.abc as cabc

if typ.TYPE_CHECKING:
    from pathlib import Path

    from rust_prover_tools.supervision.results import DiagnosticRef

__all__ = (
    "JSONL_SCHEMA_VERSION",
    "MIN_LINE_BYTES",
    "Diagnostics",
    "HumanSink",
    "JsonlSink",
    "NullSink",
    "Sink",
    "bounded_text",
    "fit_record",
    "jsonl_next_offset",
    "render_human",
    "repair_jsonl_boundary",
    "utc_text",
)


#: Version of the JSONL record schema.
class Sink(typ.Protocol):
    """A destination for one evidence record."""

    def write(self, record: dict[str, object]) -> None:
        """Write one record, flushed before returning."""
        ...

    def flush(self) -> None:
        """Flush everything written so far."""
        ...

    @property
    def offset(self) -> int:
        """The number of bytes written so far."""
        ...


def jsonl_next_offset(path: Path) -> int:
    """Return the byte offset at which the next JSONL record will begin.

    This is a query: it neither creates the destination nor writes to it. A
    file without a final newline would make the next record share its last
    line, so the returned offset includes the byte a repair will insert.

    Parameters
    ----------
    path : Path
        Existing destination, or a path that does not yet exist.

    Returns
    -------
    int
        Byte offset at which the next record begins.

    Raises
    ------
    OSError
        The destination exists but cannot be read.
    """
    if not path.exists():
        return 0
    size = path.stat().st_size
    if size == 0:
        return 0
    with path.open("rb") as reader:
        reader.seek(-1, os.SEEK_END)
        if reader.read(1) == b"\n":
            return size
    return size + 1


def repair_jsonl_boundary(path: Path) -> int:
    """Ensure the destination ends at a line boundary and return the offset.

    This is the explicit write the query above never performs; a destination
    already at a boundary is left untouched.

    Parameters
    ----------
    path : Path
        Destination to repair.

    Returns
    -------
    int
        Byte offset at which the next record begins.

    Raises
    ------
    OSError
        The destination cannot be read or repaired.
    """
    offset = jsonl_next_offset(path)
    size = path.stat().st_size if path.exists() else 0
    if offset > size:
        with path.open("ab") as writer:
            writer.write(b"\n")
    return offset


class JsonlSink:
    """Append one JSON object per line, flushed before returning.

    Attributes
    ----------
    path : Path | None
        Destination, when the sink owns a file.
    """

    def __init__(
        self,
        handle: typ.TextIO,
        *,
        path: Path | None = None,
        max_line_bytes: int = 8 * 1024,
        start_offset: int = 0,
    ) -> None:
        """Create a sink writing newline-delimited JSON to `handle`.

        Parameters
        ----------
        handle : io.TextIOBase
            Open text destination. The sink never closes it.
        path : Path | None
            Destination path, recorded for diagnostics.
        max_line_bytes : int
            Bound for one record, in bytes.
        start_offset : int
            Bytes already present in an appended destination, so a diagnostic
            reference names the new record's absolute offset.
        """
        if max_line_bytes < MIN_LINE_BYTES:
            msg = "max_line_bytes must be at least 64"
            raise ValueError(msg)
        encoding = getattr(handle, "encoding", None)
        normalised = None if encoding is None else encoding.lower().replace("_", "-")
        if normalised not in {None, "utf-8", "utf8"}:
            msg = f"JsonlSink requires a UTF-8 stream, not {encoding!r}"
            raise ValueError(msg)
        self._handle = handle
        self.path = path
        self._limit = max_line_bytes
        self._offset = start_offset
        self._failed = False

    def write(self, record: dict[str, object]) -> None:
        """Write one record and flush it.

        Parameters
        ----------
        record : dict[str, object]
            Record fields. The schema version is added when absent.

        Notes
        -----
        The stream must be UTF-8 and must not translate newlines. Files this
        package opens use ``encoding="utf-8", newline=""``; a caller supplying
        another stream is responsible for the same contract.
        """
        payload = {
            "schema": JSONL_SCHEMA_VERSION,
            **typ.cast("dict[str, object]", normalise(record)),
        }
        # One byte of the budget belongs to the LF the sink appends, so the
        # bytes written never exceed `max_line_bytes`.
        line = fit_record(payload, self._limit - 1)
        try:
            self._handle.write(line + "\n")
            self._handle.flush()
        except BaseException:
            # Any failure here follows a write the handle may have partly
            # taken, leaving the offset uncertain. Marking the sink failed stops
            # the next record joining partial bytes on the same line; the
            # original failure is re-raised. `fit_record` is outside the guard
            # because it writes nothing.
            self._failed = True
            raise
        # The handle contract is UTF-8 without newline translation, so the
        # emitted bytes are the encoded line plus one newline byte.
        self._offset += len((line + "\n").encode("utf-8"))

    def flush(self) -> None:
        """Flush everything written so far."""
        try:
            self._handle.flush()
        except (OSError, ValueError):  # fmt: skip
            self._failed = True
            raise

    @property
    def failed(self) -> bool:
        """Whether a write or flush failed and left the offset uncertain."""
        return self._failed

    @property
    def offset(self) -> int:
        """The number of bytes written so far."""
        return self._offset


class HumanSink:
    """Write human-readable lines to a text stream, flushed per line."""

    def __init__(
        self,
        handle: typ.TextIO,
        *,
        max_line_bytes: int = 8 * 1024,
    ) -> None:
        """Create the sink over an open text destination.

        Parameters
        ----------
        handle : io.TextIOBase
            Open text destination. The sink never closes it.
        max_line_bytes : int
            Bound for one line, in bytes.
        """
        if max_line_bytes < MIN_LINE_BYTES:
            msg = f"max_line_bytes must be at least {MIN_LINE_BYTES}"
            raise ValueError(msg)
        self._handle = handle
        self._limit = max_line_bytes
        self._offset = 0

    def write(self, record: dict[str, object]) -> None:
        """Render and write one record, flushing it."""
        # The appended LF counts against the same bound as the line itself.
        line = bounded_text(render_human(record), self._limit - 1)
        try:
            self._handle.write(line + "\n")
            self._handle.flush()
        except BrokenPipeError:
            # The reader went away. Evidence that cannot be delivered must not
            # replace the prover's status; the JSONL sink is the durable copy.
            return
        self._offset += len(line.encode("utf-8")) + 1

    def flush(self) -> None:
        """Flush everything written so far, tolerating a closed reader."""
        with contextlib.suppress(BrokenPipeError):
            self._handle.flush()

    @property
    def offset(self) -> int:
        """The number of bytes written so far."""
        return self._offset


class NullSink:
    """A sink that discards everything, for a disabled destination."""

    @property
    def offset(self) -> int:
        """Always zero, because nothing is written."""
        return 0

    def write(self, record: dict[str, object]) -> None:
        """Discard one record."""

    def flush(self) -> None:
        """Do nothing."""


@dc.dataclass(frozen=True, slots=True)
class Diagnostics:
    """Fan one evidence record out to the configured sinks.

    Attributes
    ----------
    human : Sink
        Human job-log destination.
    jsonl : Sink
        Versioned JSONL destination, whose offset names each harness's
        evidence.
    """

    human: Sink = dc.field(default_factory=NullSink)
    jsonl: Sink = dc.field(default_factory=NullSink)
    _errors: list[Exception] = dc.field(default_factory=list)
    #: First failure that is neither a storage failure nor a policy error.
    #: A one-item list because the dataclass is frozen; it is reported
    #: separately from `_errors`, which holds the first destination failure
    #: whatever its kind.
    _fatal: list[Exception] = dc.field(default_factory=list)

    @property
    def error(self) -> Exception | None:
        """The first destination failure, when one occurred."""
        return self._errors[0] if self._errors else None

    def _remember(self, error: Exception) -> None:
        """Retain the first destination failure without interrupting the other."""
        if not self._errors:
            self._errors.append(error)

    def _remember_fatal(self, error: Exception) -> None:
        """Retain the first failure that is neither storage nor policy."""
        if not isinstance(error, (OSError, ValueError)) and not self._fatal:
            self._fatal.append(error)

    def emit(self, record: dict[str, object]) -> DiagnosticRef | None:
        """Write `record` to every sink and return its JSONL reference.

        Each sink is attempted independently: one destination's failure must
        not stop evidence reaching the other, which is the durable copy when the
        human log is the one that broke. Failures are collected in sink order,
        so the first is the destination evidence the journal reports. Only
        ordinary failures are caught; `BaseException` control flow unwinds.
        """
        from rust_prover_tools.supervision.results import DiagnosticRef

        start = self.jsonl.offset
        jsonl_ok = not (isinstance(self.jsonl, JsonlSink) and self.jsonl.failed)
        errors: list[Exception] = []
        if jsonl_ok:
            try:
                self.jsonl.write(record)
            except Exception as error:  # ruff: ignore[catch-exception-or-base-exception] - retained
                errors.append(error)
                jsonl_ok = False
        try:
            self.human.write(record)
        except Exception as error:  # ruff: ignore[catch-exception-or-base-exception] - retained
            errors.append(error)
        self._report(errors)
        if not jsonl_ok or isinstance(self.jsonl, NullSink):
            return None
        return DiagnosticRef(sink="jsonl", offset=start)

    def flush(self) -> None:
        """Flush both sinks, retaining the first destination failure.

        As with `emit`, one destination's failure does not skip the other, and
        the failures are handled exactly as `emit` handles them.
        """
        sinks = (self.jsonl, self.human)
        if isinstance(self.jsonl, JsonlSink) and self.jsonl.failed:
            sinks = (self.human,)
        errors: list[Exception] = []
        for sink in sinks:
            try:
                sink.flush()
            except Exception as error:  # ruff: ignore[catch-exception-or-base-exception] - retained
                errors.append(error)
        self._report(errors)

    def _report(self, errors: cabc.Sequence[Exception]) -> None:
        """Retain one destination failure, re-raising the kinds that were.

        A storage failure is delivery evidence the journal reports, so it is
        retained rather than raised: the run's status is what the caller needs.
        Any other ordinary failure was already fatal before the remaining sinks
        were attempted, so it stays fatal. The first failure of any kind is the
        retained evidence; the first non-storage one is raised.
        """
        if not errors:
            return
        self._remember(errors[0])
        for error in errors:
            self._remember_fatal(error)
        if self._fatal:
            raise self._fatal[0]
