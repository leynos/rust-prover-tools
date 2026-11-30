"""Line sources the Kani parser can read from.

A parser call needs random access to a small lookahead, not the whole log.
These sources supply that: one wraps a list a caller already holds, and one
streams an iterator while retaining only the window the cursor can still
address.
"""

from __future__ import annotations

import collections
import typing as typ

from rust_prover_tools.kani_log.syntax import KaniLogError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = ("MAX_WINDOW_LINES", "LineSource", "ListLines", "StreamingLines")

#: Largest lookahead window the streaming source retains.
MAX_WINDOW_LINES: typ.Final[int] = 4_096
#: Largest single line the streaming source retains, in characters.
#: Larger than the check-description budget, so a description exactly at its
#: own limit still fits on one line, and small enough that several lines of
#: lookahead cannot size the caller's memory.
MAX_LINE_CHARS: typ.Final[int] = 4 * 1024 * 1024
#: Largest number of characters the streaming source retains at once.
#: The window bounds how many lines are held and the line budget bounds one
#: line; this bounds their product, so lookahead that inspects many long lines
#: cannot size the caller's memory. Larger than one description budget, so a
#: description at its own limit still parses.
MAX_BUFFERED_CHARS: typ.Final[int] = 8 * 1024 * 1024


class LineSource(typ.Protocol):
    """A random-access view of log lines that need not all be in memory.

    The parser reads through this interface so it never needs the whole log:
    `at` addresses one line, and `release` says which lines it has finished
    with. A source that cannot serve an index must raise `KaniLogError` rather
    than guess, because a guessed line would change a parse's facts.
    """

    def at(self, index: int) -> str | None:
        """Return the line at `index`, or `None` past the end.

        Parameters
        ----------
        index : int
            Zero-based line index.

        Returns
        -------
        str | None
            The line, or `None` when `index` is past the end and still
            inside the retained lookahead window.

        Raises
        ------
        KaniLogError
            If `index` names a line before the retained window or one that
            needs more lookahead than the source keeps. A streaming source
            retains only the window the parser can address, so an index
            outside it is refused rather than read.
        """
        ...

    def release(self, index: int) -> None:
        """Discard every line before `index`, which the cursor has passed.

        Parameters
        ----------
        index : int
            Zero-based index of the first line the parser may still address.
            Earlier lines are no longer readable from this source.

        Returns
        -------
        None
            Nothing is returned; a later `at` for a released index is refused.
        """
        ...


class ListLines:
    """A line source backed by a list the caller already holds.

    Nothing is bounded here: the caller has already materialised the lines, so
    this source adds no limit of its own and retains the whole list until it is
    discarded. Use `StreamingLines` when the input must stay bounded.
    """

    def __init__(self, lines: cabc.Iterable[str]) -> None:
        """Store the lines for random access.

        Parameters
        ----------
        lines : cabc.Iterable[str]
            Log lines without terminators. They are copied into a list, so a
            generator argument is consumed once here.
        """
        self._lines = list(lines)

    def at(self, index: int) -> str | None:
        """Return the line at `index`, or `None` past the end.

        Parameters
        ----------
        index : int
            Zero-based line index.

        Returns
        -------
        str | None
            The line, or `None` when `index` is past the end.

        Notes
        -----
        The list is wholly retained, so every non-negative index is addressable
        and no index raises `KaniLogError`.
        """
        if index >= len(self._lines):
            return None
        return self._lines[index]

    @staticmethod
    def release(index: int) -> None:
        """Retain the list; nothing is discarded.

        Parameters
        ----------
        index : int
            Zero-based index of the first line the parser may still address.
            It is accepted for interface parity and ignored.

        Returns
        -------
        None
            Nothing is returned; every line stays readable.
        """
        del index


class StreamingLines:
    """A bounded window over an iterator of log lines.

    The shared parser needs a small lookahead, never the whole log. This source
    pulls lines on demand, keeps only the window the cursor can still address,
    and drops each line once the parser has consumed it.

    Three limits bound what this source retains, all expressed in characters
    except where noted. They are independent of the parser's cumulative
    `max_retained_bytes` budget, which is measured in UTF-8 bytes of the whole
    input a parse reads; these bound what is held at one instant. A log can
    pass the cumulative budget and still be refused here, and the reverse: a
    single lookahead window of long lines is refused even though the whole log
    would fit the cumulative budget.
    """

    def __init__(
        self,
        lines: cabc.Iterable[str],
        *,
        max_window: int = MAX_WINDOW_LINES,
        max_line_chars: int = MAX_LINE_CHARS,
        max_buffered_chars: int = MAX_BUFFERED_CHARS,
    ) -> None:
        """Wrap `lines` without reading more than one line ahead of the cursor.

        Parameters
        ----------
        lines : cabc.Iterable[str]
            Log lines without terminators, pulled on demand.
        max_window : int
            Largest lookahead this source retains, in lines. An index further
            than this many lines past the released base is refused rather than
            pulled, which is what bounds a description spanning a long run of
            blank lines.
        max_line_chars : int
            Largest single line this source retains, in characters. The window
            bounds how many lines are held; this bounds how large one may be.
        max_buffered_chars : int
            Largest total the retained window may hold, in characters. It
            bounds the product of the other two, so many long lines in
            lookahead cannot size the caller's memory.
        """
        self._lines = iter(lines)
        self._buffer: collections.deque[str] = collections.deque()
        self._base = 0
        self._eof = False
        self._max_window = max_window
        self._max_line_chars = max_line_chars
        self._max_buffered_chars = max_buffered_chars
        self._buffered_chars = 0

    def at(self, index: int) -> str | None:
        """Return the line at `index`, pulling from the iterator as needed.

        Parameters
        ----------
        index : int
            Zero-based line index, relative to the pull order.

        Returns
        -------
        str | None
            The line, or `None` when `index` is past the end and still
            inside the retained lookahead window.

        Raises
        ------
        KaniLogError
            If `index` names a released line or lies beyond the retained
            lookahead window.
        """
        if index < self._base:
            msg = f"line {index + 1} was released before the parser read it"
            raise KaniLogError(msg)
        if index - self._base >= self._max_window:
            msg = (
                "the log needs more lookahead than the parser retains "
                f"({self._max_window} lines)"
            )
            raise KaniLogError(msg)
        while self._base + len(self._buffer) <= index and not self._eof:
            try:
                line = next(self._lines)
            except StopIteration:
                self._eof = True
            else:
                position = self._base + len(self._buffer)
                self._buffer.append(self._bounded(line, position))
                self._buffered_chars += len(line)
        offset = index - self._base
        if offset >= len(self._buffer):
            return None
        return self._buffer[offset]

    def _bounded(self, line: str, position: int) -> str:
        """Refuse a line larger than this source retains.

        The window bounds how many lines are held, not how large one may be.
        A caller that streams untrusted output could otherwise hand the parser
        one enormous line, and description lookahead could retain several. The
        supervised route buffers each line at the launcher, and this check is
        the parser's own guarantee for every other caller.
        """
        if len(line) > self._max_line_chars:
            msg = (
                f"line {position + 1} is longer than the "
                f"{self._max_line_chars}-character line budget"
            )
            raise KaniLogError(msg)
        if self._buffered_chars + len(line) > self._max_buffered_chars:
            msg = (
                "the log's lookahead needs more than the "
                f"{self._max_buffered_chars}-character retention budget"
            )
            raise KaniLogError(msg)
        return line

    @property
    def buffered(self) -> int:
        """The number of lines the window currently holds.

        Returns
        -------
        int
            Retained line count, never more than `max_window`.
        """
        return len(self._buffer)

    def release(self, index: int) -> None:
        """Drop every line before `index`.

        Parameters
        ----------
        index : int
            Zero-based index of the first line the parser may still address.
            Releasing past the buffered window stops at the last held line.

        Returns
        -------
        None
            Nothing is returned; the released lines are no longer readable.
        """
        while self._base < index and self._buffer:
            self._buffered_chars -= len(self._buffer.popleft())
            self._base += 1
