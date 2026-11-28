"""Bounded stage events for qualified Kani release execution.

The caller supplies its own module logger so an application's per-module level
selection keeps working and every record stays on the `kani_release` logger.
Events carry only a stage name, release version, duration, status class and
error category; they never carry paths, arguments, environment or output.
"""

from __future__ import annotations

import dataclasses as dc
import time
import typing as typ

from rust_prover_tools.errors import CommandFailedError, ProverToolError

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import logging

__all__ = ("StageEvent", "emit_stage_event", "observe_stage", "status_class")


def status_class(status: int) -> str:
    """Describe an outcome without including commands or captured payload."""
    if status == 0:
        return "success"
    return "signal" if status < 0 else "nonzero"


@dc.dataclass(frozen=True, slots=True)
class StageEvent:
    """One observed stage and the release identity it belongs to.

    Attributes
    ----------
    stage : str
        Stable stage name such as ``validation`` or ``proof``.
    release : str | collections.abc.Callable[[], str]
        Selected release version, or a callable that resolves it while the
        stage runs. A failed selection reports ``unselected``.
    status_of : collections.abc.Callable[[object], int] | None
        Optional result-to-exit-status adapter. The proof stage uses it to
        classify a nonzero child status; other stages default to success.
    """

    stage: str
    release: str | cabc.Callable[[], str] = "unselected"
    status_of: cabc.Callable[[object], int] | None = None

    def selected_release(self) -> str:
        """Return the release version known when the event is emitted."""
        return self.release if isinstance(self.release, str) else self.release()


def emit_stage_event(
    event: StageEvent,
    logger: logging.Logger,
    started: float,
    fields: cabc.Mapping[str, object],
) -> None:
    """Emit one bounded event for a completed stage, without private payloads.

    Every record carries the same fields, so an application sink can read
    ``stage`` without inspecting the message. A caller may add counts that
    describe a decision, but never names, paths, arguments, or output.
    """
    logger.info(
        "Kani execution stage completed",
        extra={
            "stage": event.stage,
            "release": event.selected_release(),
            "duration_seconds": time.monotonic() - started,
            **fields,
        },
    )


def observe_stage[T](
    event: StageEvent,
    logger: logging.Logger,
    operation: cabc.Callable[[], T],
) -> T:
    """Emit one opt-in structured event for a boundary stage, without payloads.

    When selection fails before a profile is known, `StageEvent` reports
    ``unselected`` so the failure still emits the sanitized stage event.
    """
    started = time.monotonic()
    status, category = "failure", "unexpected"
    try:
        result = operation()
    except CommandFailedError as exc:
        status, category = status_class(exc.exit_code), "command"
        raise
    except ProverToolError:
        category = "validation"
        raise
    else:
        status = status_class(event.status_of(result) if event.status_of else 0)
        category = "none" if status == "success" else "command"
        return result
    finally:
        # INFO keeps the normal CLI output unchanged unless the application
        # explicitly enables logging. Never attach exception text or traceback.
        emit_stage_event(
            event,
            logger,
            started,
            {"status_class": status, "error_category": category},
        )
