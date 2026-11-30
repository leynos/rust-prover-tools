"""Accumulate Kani's live report facts without any I/O.

This is the pure half of the observation seam. It reads the same grammar the
shared parser uses, so a banner, a selection record, and a verdict have one
definition, and it keeps only bounded facts on the heap. An observer supplies
the lines; the scanner never opens, writes, or reads a file.
"""

from __future__ import annotations

import dataclasses as dc
import typing as typ

from rust_prover_tools.kani_log import (
    BANNER,
    COMPLETE,
    HARNESS_START,
    LIST_WRITTEN,
    NOISE_PREFIXES,
)
from rust_prover_tools.kani_log.syntax import FIELD, NO_HARNESS_MATCH

__all__ = (
    "MAX_LIVE_RECORDS",
    "KaniFactScanner",
    "KaniLiveFacts",
)

#: Live selection and verdict records retained before the facts fail closed.
MAX_LIVE_RECORDS: typ.Final[int] = 256


@dc.dataclass(frozen=True, slots=True)
class _Candidate:
    """One report fact this scanner read, before it is known to be real."""

    kind: str
    value: str | None
    text: str


def _closes_description(text: str) -> bool:
    """Whether a line closes a quoted description.

    Kani escapes nothing inside a description, so a continuation line that
    ends in a quotation mark is still description text; only a field line
    such as ``Location`` closes the frame. A results marker or a check-shaped
    line can likewise be prose and does not close it. A complete log is parsed
    authoritatively; a stopped log that never reaches a field line loses its
    live selection rather than crediting prose.

    A field-shaped line is enough to *end* the run of prose, but not enough to
    *confirm* a selection, because a description can print one. The scanner
    keeps any selection it reads after such a close unconfirmed until a later
    boundary the parser would also accept.
    """
    return FIELD.match(text) is not None


def _is_notable(text: str) -> bool:
    """Whether a non-report line is worth remembering as progress."""
    return bool(text.strip()) and not text.startswith(NOISE_PREFIXES)


def _closes_inline(value: str) -> bool:
    """Whether a quoted description value ends on its own line.

    Kani escapes nothing inside a description, so the closing quote is the
    last character of the value whenever the description is single-line. A
    value starting with a quote and not ending with one continues on the next
    line.

    Parameters
    ----------
    value : str
        Field value, beginning with the opening quotation.

    Returns
    -------
    bool
        `True` when the value ends with an unescaped closing quotation.
    """
    return len(value) > 1 and value.endswith('"')


@dc.dataclass(frozen=True, slots=True)
class KaniLiveFacts:
    """The facts a live attempt has produced so far.

    Attributes
    ----------
    banner_version : str | None
        Release named by the opening banner, when one was seen.
    selection_records : tuple[str, ...]
        Harness names from ``Checking harness`` lines, in arrival order.
    verdicts : tuple[tuple[str, str], ...]
        Always empty in the live facts: a verdict is attributed only from the
        parsed log, because description prose can contain a verdict line.
    last_progress : str | None
        Last line that carried report structure, bounded by the caller.
    completed : bool
        Whether the log declared a completed run or an inventory.
    no_match_reason : str | None
        Kani's own "no harnesses matched" diagnostic, when it printed one.
    confirmed_records : tuple[str, ...]
        The subset of `selection_records` a stopped attempt may credit. Kani
        escapes nothing inside a description, so a quoted description can
        print a field-shaped line, an embedded quotation mark, and further
        harness output as content; a selection read after the first quoted
        description is confirmed only by the authoritative parse. Empty when
        no unconfirmed selection was read.
    """

    banner_version: str | None
    selection_records: tuple[str, ...]
    verdicts: tuple[tuple[str, str], ...]
    last_progress: str | None
    completed: bool
    no_match_reason: str | None
    confirmed_records: tuple[str, ...] = ()


@dc.dataclass(slots=True)
class KaniFactScanner:
    """Accumulate live Kani facts from a line stream, without any I/O.

    Attributes
    ----------
    banner_version : str | None
        Release named by the opening banner, when one was seen.
    selection_records : list[str]
        Harness names from ``Checking harness`` lines, in arrival order.
    verdicts : list[tuple[str, str]]
        Never appended to: see the class note. Kept so ``facts`` has a stable
        shape for callers that read it.
    last_progress : str | None
        Last line that carried report structure.
    completed : bool
        Whether the log declared a completed run or an inventory.
    no_match_reason : str | None
        Kani's own "no harnesses matched" diagnostic, when it printed one.
    facts_truncated : bool
        Whether the live record budget was exceeded. The attempt is then
        classified as an error rather than reported against partial facts.
    """

    banner_version: str | None = None
    selection_records: list[str] = dc.field(default_factory=list)
    verdicts: list[tuple[str, str]] = dc.field(default_factory=list)
    last_progress: str | None = None
    completed: bool = False
    no_match_reason: str | None = None
    facts_truncated: bool = False
    _current: str | None = dc.field(default=None, init=False)
    _in_description: bool = dc.field(default=False, init=False)
    _confirmed_count: int | None = dc.field(default=None, init=False)
    _pending_description: bool = dc.field(default=False, init=False)

    @property
    def facts(self) -> KaniLiveFacts:
        """The facts accumulated so far, without parsing the log."""
        return KaniLiveFacts(
            banner_version=self.banner_version,
            selection_records=tuple(self.selection_records),
            verdicts=tuple(self.verdicts),
            last_progress=self.last_progress,
            completed=self.completed,
            no_match_reason=self.no_match_reason,
            confirmed_records=self._confirmed(),
        )

    def observe(self, text: str) -> None:
        """Update the live facts from one line.

        Kani prints check descriptions without escaping newlines and escapes
        nothing inside them, so description content can contain a line that
        looks like a banner, a selection, a verdict, or the closing quote
        itself. The scanner therefore keeps the frame open from a
        ``Description`` field until a field line such as ``Location`` follows.
        A results marker, a check-shaped line, or a continuation ending in a
        quotation mark can be description content, so none ends the frame.
        Everything between is description content and is never recorded,
        which fails closed: an unresolved frame loses its live facts rather
        than crediting prose, and a complete log is parsed authoritatively.
        """
        if self._pending_description and self._resolve_pending_description(text):
            return
        if self._in_description:
            if not _closes_description(text):
                if _is_notable(text):
                    self.last_progress = text
                return
            # The closing line is field-shaped, but a description can print a
            # field-shaped line as content, so this boundary alone does not
            # establish that what follows is report code.
            self._in_description = False
        if self._opens_description(text):
            return
        candidate = self._candidate(text)
        if candidate is not None:
            self._commit(candidate)
            self.last_progress = text
        elif _is_notable(text):
            self.last_progress = text

    def _opens_description(self, text: str) -> bool:
        """Enter a description frame when a multiline value begins.

        A value that opens a quotation without ending one can continue on the
        next line, so it starts a frame at once. A value that appears to close
        on its own line is not settled here: Kani escapes nothing inside a
        description, so the closing quotation it shows can be embedded content
        and the description can still continue. That case waits one line for
        the field that a genuine single-line description is followed by.

        Parameters
        ----------
        text : str
            One line of the report stream.

        Returns
        -------
        bool
            `True` when the line is consumed as a description opening.
        """
        field = FIELD.match(text)
        if field is None or field["key"] != "Description":
            return False
        value = field["value"]
        if not value.startswith('"'):
            return False
        if _closes_inline(value):
            self._pending_description = True
            return True
        self._freeze_confirmation()
        self._in_description = True
        return True

    def _resolve_pending_description(self, text: str) -> bool:
        """Decide whether an apparently-closed description really ended.

        A real single-line description is followed by another field such as
        ``Location``; a description whose shown quotation is embedded content
        is followed by further prose. Only the first is unambiguous, so only
        then does report parsing resume without freezing confirmation.
        Anything else is an ambiguous opening: confirmation freezes at the
        selections already read, and this line is description content.

        Parameters
        ----------
        text : str
            The line following the description opening.

        Returns
        -------
        bool
            `True` when the line was consumed as description content.
        """
        self._pending_description = False
        if FIELD.match(text) is not None:
            return False
        self._freeze_confirmation()
        self._in_description = True
        if _is_notable(text):
            self.last_progress = text
        return True

    def _freeze_confirmation(self) -> None:
        """Confirm every selection read so far and no later one."""
        if self._confirmed_count is None:
            self._confirmed_count = len(self.selection_records)

    def _confirmed(self) -> tuple[str, ...]:
        """Return the selections that are established without the parse."""
        if self._confirmed_count is None:
            return tuple(self.selection_records)
        return tuple(self.selection_records[: self._confirmed_count])

    @staticmethod
    def _candidate(text: str) -> _Candidate | None:
        """Return the fact `text` reports, or `None` for an ordinary line."""
        if (match := BANNER.match(text)) is not None:
            return _Candidate("banner", match["version"], text)
        if (match := HARNESS_START.match(text)) is not None:
            return _Candidate("selection", match["name"], text)
        if NO_HARNESS_MATCH.match(text) is not None:
            return _Candidate("no-match", None, text)
        if COMPLETE.match(text) is not None or text.startswith(LIST_WRITTEN):
            return _Candidate("complete", None, text)
        return None

    def _commit(self, candidate: _Candidate) -> None:
        """Record one fact this scanner read from a report line.

        A verdict is never attributed live. Kani escapes nothing inside a
        description, so a resolved line can still be prose; the attempt's
        parsed log supplies the verdict instead.
        """
        if candidate.kind == "banner":
            if self.banner_version is None:
                self.banner_version = candidate.value
        elif candidate.kind == "selection":
            self._current = candidate.value
            self._record(self.selection_records, typ.cast("str", candidate.value))
        elif candidate.kind == "no-match":
            self.no_match_reason = candidate.text
        elif candidate.kind == "complete":
            self.completed = True

    def _record[T](self, records: list[T], value: T) -> None:
        """Retain one live record, failing closed when the budget is spent."""
        if len(records) >= MAX_LIVE_RECORDS:
            self.facts_truncated = True
            return
        records.append(value)
