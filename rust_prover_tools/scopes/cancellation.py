"""Record reporter stop intent before the lifecycle drives manager effects.

The coordinator supplies recovery intent separately from storage state.
"""

from __future__ import annotations

import dataclasses as dc
import logging
import typing as typ

from rust_prover_tools.observability import log_event

from .decisions import Request

if typ.TYPE_CHECKING:
    from .lifecycle import _Run


def _record_cancellation(run: _Run) -> bool:
    """Record the first local signal independently of manager attribution."""
    if run.record.stops.request:
        return True
    try:
        request = run.cancelled
        if not request and run.cancellation is not None:
            request = run.cancellation()
    except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception] - stop when the caller fails
        run.error("cancellation", exc)
        run.cancellation = None
        request = Request.EVIDENCE
    return _record_request(run, request=request)


def _record_request(run: _Run, *, request: bool | Request | None) -> bool:
    """Apply one observation without replacing the first cause."""
    if not request and run.record.errors:
        request = Request.EVIDENCE
    if request:
        reason = request if isinstance(request, Request) else Request.CANCEL
        log_event(logging.getLogger(__name__), "scope.request", reason=reason.value)
        run.record = dc.replace(
            run.record,
            stops=run.record.stops.observe(reason),
            interrupted=reason == Request.CANCEL,
        )
    return bool(request or run.record.errors)


def _request_cleanup(run: _Run, *, recovering: bool) -> bool:
    """Stop an active workload after lost consent or cancellation."""
    if run.released or run.record.stops.request:
        return _record_cancellation(run)
    reason = Request.CANCEL if recovering else Request.EVIDENCE
    return _record_request(run, request=reason)
