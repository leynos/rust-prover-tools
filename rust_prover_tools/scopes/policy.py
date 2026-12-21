"""Translate explicit scope budgets and check the manager's effective values."""

from __future__ import annotations

import dataclasses as dc
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# The all-ones value represents infinity on the manager interface.
_MAX = (1 << 64) - 2
_US_PER_PERCENT = 10_000


def _check(name: str, value: int, low: int, high: int) -> None:
    """Reject booleans and implicit conversions even for untyped callers."""
    if type(value) is not int or not low <= value <= high:
        message = f"{name} must be an integer in [{low}, {high}]"
        raise ValueError(message)


@dc.dataclass(frozen=True, slots=True)
class ScopePolicy:
    """Require finite microsecond budgets and optionally limit delegated resources."""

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
        _check("grace_us", self.grace_us, 1, _MAX)
        _check("runtime_us", self.runtime_us, 1, _MAX - self.grace_us)
        for field, low, high in (
            ("cpu_percent", 1, _MAX // _US_PER_PERCENT),
            ("memory_bytes", 1, _MAX),
            ("swap_bytes", 0, _MAX),
            ("tasks", 1, _MAX),
            ("io_weight", 1, 10_000),
            ("nice", -20, 19),
        ):
            value = getattr(self, field)
            if value is not None:
                _check(field, value, low, high)

    def escalation_us(self, start_us: int) -> int:
        """Compute eligibility from actual stop initiation, never infer a kill."""
        _check("start_us", start_us, 0, _MAX - self.grace_us)
        return start_us + self.grace_us

    def properties(self) -> dict[str, str]:
        """Render systemd-run properties, leaving nice to the payload helper."""
        result = {
            "RuntimeMaxSec": f"{self.runtime_us}us",
            "TimeoutStopSec": f"{self.grace_us}us",
            "OOMPolicy": "kill",
        }
        for key, (_, value) in self._limits().items():
            if value is not None:
                result[key] = f"{value}%" if key == "CPUQuota" else str(value)
        return result

    def _limits(self) -> dict[str, tuple[str, int | None]]:
        """Pair optional property names with the controller that enforces them."""
        return {
            "CPUQuota": ("cpu", self.cpu_percent),
            "MemoryMax": ("memory", self.memory_bytes),
            "MemorySwapMax": ("memory", self.swap_bytes),
            "TasksMax": ("pids", self.tasks),
            "IOWeight": ("io", self.io_weight),
        }

    def _expected(self, controllers: cabc.Collection[str]) -> dict[str, object]:
        """Translate requested units only for delegated controllers."""
        expected: dict[str, object] = {
            "RuntimeMaxUSec": self.runtime_us,
            "TimeoutStopUSec": self.grace_us,
            "OOMPolicy": "kill",
        }
        for key, (controller, value) in self._limits().items():
            if value is None:
                continue
            if controller not in controllers:
                message = f"missing delegated controller: {controller}"
                raise ValueError(message)
            if key == "CPUQuota":
                expected["CPUQuotaPerSecUSec"] = value * _US_PER_PERCENT
            else:
                expected[key] = value
        return expected

    def verify(
        self, settings: cabc.Mapping[str, object], controllers: cabc.Collection[str]
    ) -> None:
        """Require delegation and exact unwrapped Scope values before consent."""
        for key, setting in self._expected(controllers).items():
            actual = settings.get(key)
            if type(actual) is not type(setting) or actual != setting:
                message = f"missing or rejected scope property: {key}"
                raise ValueError(message)
