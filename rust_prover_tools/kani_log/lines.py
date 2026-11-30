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
    """A random-access view of log lines that need not all be in memory."""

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
        """Discard every line before `index`, which the cursor has passed."""
        ...


class ListLines:
    """A line source backed by a list the caller already holds."""

    def __init__(self, lines: cabc.Iterable[str]) -> None:
        """Store the lines for random access."""
        self._lines = list(lines)

    def at(self, index: int) -> str | None:
        """Return the line at `index`, or `None` past the end.

        The list is wholly retained, so every non-negative index is
        addressable and no index raises `KaniLogError`.
        """
        if index >= len(self._lines):
            return None
        return self._lines[index]

    @staticmethod
    def release(index: int) -> None:
        """Retain the list; nothing is discarded."""
        del index


class StreamingLines:
    """A bounded window over an iterator of log lines.

    The shared parser needs a small lookahead, never the whole log. This source
    pulls lines on demand, keeps only the window the cursor can still address,
    and drops each line once the parser has consumed it.
    """

    def __init__(
        self,
        lines: cabc.Iterable[str],
        *,
        max_window: int = MAX_WINDOW_LINES,
        max_line_chars: int = MAX_LINE_CHARS,
        max_buffered_chars: int = MAX_BUFFERED_CHARS,
    ) -> None:
        """Wrap `lines` without reading more than one line ahead of the cursor."""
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
        """The number of lines the window currently holds."""
        return len(self._buffer)

    def release(self, index: int) -> None:
        """Drop every line before `index`."""
        while self._base < index and self._buffer:
            self._buffered_chars -= len(self._buffer.popleft())
            self._base += 1
