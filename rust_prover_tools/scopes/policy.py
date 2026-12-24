"""Validate immutable resource budgets before a caller selects scope execution.

The manager adapter translates these domain units into systemd properties.
"""

from __future__ import annotations

import dataclasses as dc

# The public contract accepts finite budgets only, including combined deadlines.
_FINITE_LIMIT = (1 << 64) - 2
_MAX_CPU_PERCENT = _FINITE_LIMIT * 100 // 1_000_000


def _check(name: str, value: int, low: int, high: int) -> None:
    """Reject booleans and implicit conversions even for untyped callers."""
    if type(value) is not int or not low <= value <= high:
        message = f"{name} must be an integer in [{low}, {high}]"
        raise ValueError(message)


@dc.dataclass(frozen=True, slots=True)
class ScopePolicy:
    """Require finite budgets and optionally limit delegated resources.

    Parameters
    ----------
    runtime_us, grace_us : int
        Positive finite microseconds for execution and stop grace.
    cpu_percent, memory_bytes, swap_bytes, tasks, io_weight, nice : int or None
        Optional limits in percent, bytes, task count, weight and priority.

    Raises
    ------
    ValueError
        A value is non-integral, out of range or the combined deadline overflows.
    """

    runtime_us: int
    grace_us: int
    cpu_percent: int | None = None
    memory_bytes: int | None = None
    swap_bytes: int | None = None
    tasks: int | None = None
    io_weight: int | None = None
    nice: int | None = None

    def __post_init__(self) -> None:
        """Check each setting and the combined nominal deadline before launch."""
        _check("grace_us", self.grace_us, 1, _FINITE_LIMIT)
        _check("runtime_us", self.runtime_us, 1, _FINITE_LIMIT - self.grace_us)
        for field, low, high in (
            ("cpu_percent", 1, _MAX_CPU_PERCENT),
            ("memory_bytes", 1, _FINITE_LIMIT),
            ("swap_bytes", 0, _FINITE_LIMIT),
            ("tasks", 1, _FINITE_LIMIT),
            ("io_weight", 1, 10_000),
            ("nice", -20, 19),
        ):
            value = getattr(self, field)
            if value is not None:
                _check(field, value, low, high)

    def escalation_us(self, start_us: int) -> int:
        """Compute eligibility from actual stop initiation, never infer a kill.

        Parameters
        ----------
        start_us : int
            Actual monotonic stop initiation time.

        Returns
        -------
        int
            Earliest permitted escalation time.

        Raises
        ------
        ValueError
            The start time is invalid or addition overflows.
        """
        _check("start_us", start_us, 0, _FINITE_LIMIT - self.grace_us)
        return start_us + self.grace_us
