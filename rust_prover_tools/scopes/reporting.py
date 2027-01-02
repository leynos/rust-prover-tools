"""Capture output and emit bounded scope diagnostics without payload data.

The coordinator owns stream lifetime and records failures in its receipt.
"""

from __future__ import annotations

import dataclasses as dc
import logging
import typing as typ

from rust_prover_tools.observability import log_event

if typ.TYPE_CHECKING:
    import contextlib

    from rust_prover_tools.supervision.models import OutputLine

    from .storage import _Receipt

_LOG = logging.getLogger(__name__)


def _state(state: str, ordinal: int) -> None:
    """Expose only a bounded state label and attempt ordinal."""
    log_event(_LOG, "scope.state", state=state, ordinal=ordinal)


def _failure(stage: str, category: str) -> None:
    """Exclude exception messages from diagnostics."""
    log_event(_LOG, "scope.error", stage=stage, category=category)


@dc.dataclass
class _Capture:
    """Keep output failures independent of receipt publication."""

    stream: typ.TextIO | None = None

    def close(self, stack: contextlib.ExitStack, receipt: _Receipt) -> None:
        """Close the capture stack without masking pending cancellation."""
        try:
            stack.close()
        except OSError as exc:
            receipt.error("capture close", exc)
            receipt.save()  # Report closure errors without masking cancellation.
        finally:
            self.stream = None

    def write(self, line: OutputLine, receipt: _Receipt) -> None:
        """Write and flush one tagged output line independently of observers."""
        if self.stream:
            try:
                self.stream.write(f"{line.stream} {line.text}\n")
                self.stream.flush()
            except OSError as exc:
                receipt.error("capture", exc)
