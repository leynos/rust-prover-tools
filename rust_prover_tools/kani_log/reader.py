"""Walk one Kani log line by line with the grammar from :mod:`.syntax`.

This is the cursor half of the extractor: it consumes one report construct at a
time and raises :class:`KaniLogError` wherever the next line is not one the
grammar accounts for.  The report readers live in :mod:`.reports` and the
block-level reconciliation in :mod:`.reconcile`; splitting them keeps each
module within the repository's size limit while leaving this one as the part a
new Kani release is compared against.
"""

from __future__ import annotations

import dataclasses as dc
import typing as typ

from rust_prover_tools.kani_log import reconcile, reports, unsupported
from rust_prover_tools.kani_log.lines import LineSource, ListLines, StreamingLines
from rust_prover_tools.kani_log.model import HarnessBlock, ManualSummary
from rust_prover_tools.kani_log.syntax import (
    BANNER,
    CBMC_FAILED,
    HARNESS_START,
    NOISE_PREFIXES,
    SOLVER_COMMAND,
    TIMED_OUT,
    UNSUPPORTED_REACHABLE,
    UNWINDING_FAILED,
    VERIFICATION,
    VERIFICATION_TIME,
    FailedCheck,
    KaniLogError,
    PropertyResult,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import re

__all__ = ("Reader", "StreamingLines")


@dc.dataclass(slots=True)
class _BlockBuilder:
    """Accumulate one harness block before it becomes a frozen record."""

    name: str
    properties: list[PropertyResult] = dc.field(default_factory=list)
    check_ids: set[str] = dc.field(default_factory=set)
    failures: list[FailedCheck] = dc.field(default_factory=list)
    # Built on the first explanation and reused for the rest: the results
    # section is complete by then, and rebuilding it per explanation would
    # rescan every property once per failure.
    failed_descriptions: tuple[str, ...] | None = None
    failed_count: int | None = None
    total_count: int | None = None
    other_counts: dict[str, int] = dc.field(default_factory=dict)
    covered_satisfied: int | None = None
    covered_total: int | None = None
    covered_unreachable: int | None = None
    covered_undetermined: int | None = None
    verdict: str | None = None
    panics_as_expected: bool = False
    solver_command: str | None = None
    seen_verification_time: bool = False
    timed_out: bool = False
    unwinding_reported: bool = False
    has_results: bool = False
    saw_summary: bool = False

    @property
    def checks(self) -> tuple[PropertyResult, ...]:
        """The accumulated checks that are not covers."""
        return tuple(item for item in self.properties if not item.is_cover)

    @property
    def covers(self) -> tuple[PropertyResult, ...]:
        """The accumulated cover properties."""
        return tuple(item for item in self.properties if item.is_cover)

    def build(self) -> HarnessBlock:
        """Freeze the accumulated fields into their public record."""
        return HarnessBlock(
            name=self.name,
            properties=tuple(self.properties),
            failures=tuple(self.failures),
            failed_count=self.failed_count,
            total_count=self.total_count,
            other_counts=tuple(self.other_counts.items()),
            covered_satisfied=self.covered_satisfied,
            covered_total=self.covered_total,
            covered_unreachable=self.covered_unreachable,
            covered_undetermined=self.covered_undetermined,
            verdict=self.verdict,
            panics_as_expected=self.panics_as_expected,
            solver_command=self.solver_command,
            seen_verification_time=self.seen_verification_time,
            timed_out=self.timed_out,
            unwinding_reported=self.unwinding_reported,
            has_results=self.has_results,
        )


def _is_source(lines: object) -> typ.TypeGuard[LineSource]:
    """Whether `lines` is already a random-access line source."""
    return hasattr(lines, "at")


class Reader:
    """Walk the log once, keeping the cursor position for error messages."""

    def __init__(self, lines: cabc.Iterable[str] | LineSource) -> None:
        """Start at the first line of a log, list-backed or streaming."""
        source: LineSource = (
            lines
            if _is_source(lines)
            else ListLines(typ.cast("cabc.Iterable[str]", lines))
        )
        self._lines = source
        self._index = 0

    @property
    def exhausted(self) -> bool:
        """Report whether every line has been consumed."""
        return self._lines.at(self._index) is None

    def where(self) -> str:
        """Describe the current position as a one-based line number."""
        return f"line {self._index + 1}"

    def peek(self) -> str:
        """Return the current line without consuming it.

        Returns
        -------
        str
            The line at the cursor.

        Raises
        ------
        IndexError
            If the cursor is exhausted.  Callers that may sit at the end check
            `exhausted` first; `peek_at` is the EOF-safe lookahead.

        """
        line = self._lines.at(self._index)
        if line is None:
            raise IndexError(self._index)
        return line

    def peek_at(self, offset: int) -> str | None:
        """Return the line ``offset`` lines ahead, or ``None`` past the end.

        A description holding a newline can print a blank line as content, so
        deciding whether a blank line closes an entry needs the next line that
        is not blank.  The lookahead never moves the cursor.

        Parameters
        ----------
        offset : int
            How many lines past the current one to read.  It must not be
            negative: a negative offset would address the lines already read.

        Returns
        -------
        str | None
            The line at that offset, or ``None`` when the log ends first
            while the offset stays inside the retained lookahead window.

        Raises
        ------
        KaniLogError
            If the offset needs more lookahead than a streaming source
            retains. A list-backed source imposes no such bound.
        """
        return self._lines.at(self._index + offset)

    def take(self) -> str:
        """Consume and return the current line, or refuse a truncated log.

        Returns
        -------
        str
            The consumed line.

        Raises
        ------
        KaniLogError
            If the cursor is already past the end of the log.

        """
        if self.exhausted:
            msg = f"{self.where()}: the log ends where more output was required"
            raise KaniLogError(msg)
        line = self._lines.at(self._index)
        if line is None:
            msg = f"{self.where()}: the log ends where more output was required"
            raise KaniLogError(msg)
        self._index += 1
        self._lines.release(self._index)
        return line

    def banner(self) -> tuple[str, str] | None:
        """Consume the version banner if the log opens with one."""
        if self.exhausted:
            return None
        first = self._lines.at(0)
        if first is None:
            return None
        match = BANNER.match(first)
        if match is None:
            return None
        self.take()
        return match["version"], match["kind"]

    def results(self, builder: _BlockBuilder) -> None:
        """Consume the ``RESULTS:`` section into ``builder``."""
        reports.results(self, builder)

    def summary(self, builder: _BlockBuilder) -> None:
        """Consume the ``SUMMARY:`` section into ``builder``."""
        reports.summary(self, builder)

    def verification(
        self,
        builder: _BlockBuilder,
        match: re.Match[str],
    ) -> None:
        """Record one already-matched ``VERIFICATION:`` line on ``builder``."""
        reports.verification(self, builder, match)

    def manual(self) -> ManualSummary:
        """Consume the ``Manual Harness Summary`` that ends a complete run."""
        return reports.manual(self)

    def unsupported_constructs(self) -> list[str]:
        """Consume Kani's pre-flight list of constructs it cannot model."""
        return unsupported.unsupported_constructs(self)

    def block(self, match: re.Match[str]) -> HarnessBlock:
        """Consume one ``Checking harness`` block through its verification time.

        Parameters
        ----------
        match : re.Match[str]
            The already-matched harness header.

        Returns
        -------
        HarnessBlock
            The completed block.

        Raises
        ------
        KaniLogError
            If the block is truncated or contains an unrecognised report line.

        """
        builder = _BlockBuilder(name=match["name"])
        self.take()
        while not self.exhausted:
            line = self.peek()
            verdict = VERIFICATION.match(line)
            if line == "RESULTS:":
                self.take()
                self.results(builder)
            elif line == "SUMMARY:":
                self.take()
                self.summary(builder)
            elif verdict is not None:
                self.verification(builder, verdict)
            elif (ended := self._end_block(builder, line)) is not None:
                return ended
            elif self._note_marker(builder, line):
                continue
            elif _is_solver_transcript(builder):
                # The solver's own transcript sits between the harness header
                # and the report.  Its wording belongs to CBMC, not to Kani, so
                # it is skipped by position rather than by matching every line.
                self.take()
            else:
                msg = (
                    f"{self.where()}: unrecognised line in the block for "
                    f"{builder.name!r}: {line!r}"
                )
                raise KaniLogError(msg)
        msg = f"the log is truncated inside the block for {builder.name!r}"
        raise KaniLogError(msg)

    def _end_block(
        self,
        builder: _BlockBuilder,
        line: str,
    ) -> HarnessBlock | None:
        """Finish the block if ``line`` ends it or begins the next one.

        A second harness header ends the current block without being consumed:
        the outer loop reads it as the next block.  Only a timed-out block can
        end that way, because every block that ran has a verification time.
        """
        if VERIFICATION_TIME.match(line) is not None:
            self.take()
            builder.seen_verification_time = True
        elif line != "Manual Harness Summary:" and HARNESS_START.match(line) is None:
            return None
        reconcile.require_complete(builder)
        return builder.build()

    def _note_marker(self, builder: _BlockBuilder, line: str) -> bool:
        """Record a one-line block marker in ``builder`` and consume it.

        Returns
        -------
        bool
            Whether ``line`` was one of the markers this method knows.

        Raises
        ------
        KaniLogError
            If the line is a second Kani banner.  The solver transcript is
            skipped by position, so a banner inside a block would otherwise
            disappear without a trace.
        """
        if BANNER.match(line) is not None:
            msg = (
                f"{self.where()}: a second Kani banner, so the log holds "
                "two invocations"
            )
            raise KaniLogError(msg)
        if line == UNWINDING_FAILED:
            builder.unwinding_reported = True
        elif line.startswith(TIMED_OUT):
            builder.timed_out = True
        elif line.startswith(SOLVER_COMMAND):
            _record_solver_command(builder, line)
        elif line in {CBMC_FAILED, UNSUPPORTED_REACHABLE} or _is_noise(line):
            # Build and driver chatter carries no fact the analysis reads.
            pass
        else:
            return False
        self.take()
        return True


def _record_solver_command(builder: _BlockBuilder, line: str) -> None:
    """Record one solver echo, refusing a second that disagrees.

    The run mode reads the echoed command to learn whether the unwinding
    assertions were generated, and one block is one solver invocation.  Two
    different echoes cannot both describe it, so keeping whichever came last
    would let the reported profile depend on line order.  A repeated identical
    echo adds no fact and is accepted.

    Raises
    ------
    KaniLogError
        If the block already echoed a different command.

    """
    if builder.solver_command is None:
        builder.solver_command = line
        return
    if builder.solver_command != line:
        msg = (
            f"the block for {builder.name!r} echoes two different solver "
            f"commands: {builder.solver_command!r} and {line!r}"
        )
        raise KaniLogError(msg)


def _is_solver_transcript(builder: _BlockBuilder) -> bool:
    """Report whether the block has not yet reached its own report."""
    if builder.verdict is not None:
        return False
    if builder.has_results:
        return False
    return builder.failed_count is None


def _is_noise(line: str) -> bool:
    """Report whether a line is build or driver chatter, not report content."""
    return not line.strip() or line.startswith(NOISE_PREFIXES)
