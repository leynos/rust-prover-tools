"""Run commands in temporary systemd user scopes and preserve their evidence.

Call ``await run_scoped(attempt, policy)`` for one explicitly selected proof.
Use ``await recover_scope(receipt)`` to reconcile its recorded identity after
interruption. The lifecycle coordinates manager authority, the launcher and
durable storage. See docs/systemd-scope-backend.md for prerequisites and evidence.
"""

import typing as typ

from .decisions import Cause, Outcome, Primary, Request, Stops, Verifier
from .models import ScopeAttempt, ScopeEvidence
from .policy import ScopePolicy

if typ.TYPE_CHECKING:
    from .lifecycle import recover_scope, run_scoped

__all__ = (
    "Cause",
    "Outcome",
    "Primary",
    "Request",
    "ScopeAttempt",
    "ScopeEvidence",
    "ScopePolicy",
    "Stops",
    "Verifier",
    "recover_scope",
    "run_scoped",
)


def __getattr__(name: str) -> object:
    """Load execution adapters only for the two lifecycle entry points."""
    if name not in {"recover_scope", "run_scoped"}:
        raise AttributeError(name)
    from . import lifecycle

    return getattr(lifecycle, name)
