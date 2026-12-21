"""Record reporter stop intent before the lifecycle drives manager effects.

Receipt storage supplies durable evidence and error isolation for this policy.
"""

from __future__ import annotations

import dataclasses as dc
import logging
import typing as typ

from rust_prover_tools.observability import log_event

from .decisions import Request
from .storage import _Receipt

if typ.TYPE_CHECKING:
    from .models import Cancellation


@dc.dataclass
class _Cancellation(_Receipt):
    """Keep local intent independent of manager attribution and caller status."""

    released: bool = dc.field(default=False, init=False)
    cancellation: Cancellation | None = None
    cancelled: bool = dc.field(default=False, init=False)

    def poll_cancellation(self) -> bool:
        """Record the first local signal independently of manager attribution."""
        if self.record.stops.request:
            return True
        try:
            request = self.cancelled
            if not request and self.cancellation is not None:
                request = self.cancellation()
        except Exception as exc:  # ruff: ignore[blind-except] - stop when the caller fails
            self.error("cancellation", exc)
            self.cancellation = None
            request = Request.EVIDENCE
        return self.record_request(request=request)

    def record_request(self, *, request: bool | Request | None) -> bool:
        """Apply one observation without replacing the first cause."""
        if not request and self.record.errors:
            request = Request.EVIDENCE
        if request:
            reason = request if isinstance(request, Request) else Request.CANCEL
            log_event(logging.getLogger(__name__), "scope.request", reason=reason.value)
            self.record = dc.replace(
                self.record,
                stops=self.record.stops.observe(reason),
                interrupted=reason == Request.CANCEL,
            )
        return bool(request or self.record.errors)

    def request_cleanup(self) -> bool:
        """Stop an active workload after lost consent or cancellation."""
        if self.released or self.record.stops.request:
            return self.poll_cancellation()
        reason = Request.CANCEL if self.capture is None else Request.EVIDENCE
        return self.record_request(request=reason)
