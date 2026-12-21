"""Check the units and enforcement boundary of explicit scope policy."""

from __future__ import annotations

import dataclasses as dc

import pytest
from hypothesis import given
from hypothesis import strategies as st

from rust_prover_tools.scopes.manager import Settings
from rust_prover_tools.scopes.policy import ScopePolicy

LIMIT = 2**64 - 1
DEFAULT = ScopePolicy(runtime_us=5_000_000, grace_us=200_000)
FULL = dc.replace(
    DEFAULT,
    cpu_percent=150,
    memory_bytes=4096,
    swap_bytes=0,
    tasks=4,
    io_weight=100,
    nice=3,
)
CONTROLLERS = {"cpu", "memory", "pids", "io"}
SETTINGS = {
    "RuntimeMaxUSec": 5_000_000,
    "TimeoutStopUSec": 200_000,
    "OOMPolicy": "kill",
    "CPUQuotaPerSecUSec": 1_500_000,
    "MemoryMax": 4096,
    "MemorySwapMax": 0,
    "TasksMax": 4,
    "IOWeight": 100,
}


def test_selection() -> None:
    """Optional properties are absent unless requested, including zero swap."""
    assert Settings(DEFAULT).properties() == {
        "RuntimeMaxSec": "5000000us",
        "TimeoutStopSec": "200000us",
        "OOMPolicy": "kill",
    }
    assert Settings(FULL).properties() == Settings(DEFAULT).properties() | {
        "CPUQuota": "150%",
        "MemoryMax": "4096",
        "MemorySwapMax": "0",
        "TasksMax": "4",
        "IOWeight": "100",
    }
    assert FULL.nice == 3
    Settings(FULL).verify(SETTINGS, CONTROLLERS)
    Settings(DEFAULT).verify(SETTINGS, set())


@pytest.mark.parametrize("key", SETTINGS)
def test_effective_setting_required(key: str) -> None:
    """Reject missing, defaulted or clamped settings before release."""
    for replacement in ({}, {key: "unsupported"}):
        actual = {k: v for k, v in SETTINGS.items() if k != key}
        with pytest.raises(ValueError, match=key):
            Settings(FULL).verify(actual | replacement, CONTROLLERS)


@pytest.mark.parametrize("controller", sorted(CONTROLLERS))
def test_delegation_required(controller: str) -> None:
    """A property readback alone cannot demonstrate delegation."""
    with pytest.raises(ValueError, match=controller):
        Settings(FULL).verify(SETTINGS, CONTROLLERS - {controller})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("runtime_us", 0),
        ("runtime_us", None),
        ("runtime_us", True),
        ("runtime_us", float("inf")),
        ("grace_us", 0),
        ("grace_us", LIMIT),
        ("runtime_us", LIMIT - 1),
        ("cpu_percent", 0),
        ("cpu_percent", LIMIT),
        ("memory_bytes", -1),
        ("memory_bytes", 0),
        ("swap_bytes", -1),
        ("tasks", 0),
        ("tasks", LIMIT),
        ("io_weight", 0),
        ("io_weight", 10_001),
        ("nice", -21),
        ("nice", 20),
        ("nice", False),
    ],
)
def test_bad_limit(field: str, value: object) -> None:
    """Reject invalid or ambiguous limits at construction."""
    with pytest.raises(ValueError, match=field):
        dc.replace(DEFAULT, **{field: value})


@pytest.mark.parametrize("start", [-1, LIMIT - DEFAULT.grace_us])
def test_bad_start(start: int) -> None:
    """Do not wrap or saturate an invalid grace deadline."""
    with pytest.raises(ValueError, match="start_us"):
        DEFAULT.escalation_us(start)


@given(offset=st.integers(1, 1_000_000), grace=st.integers(1, 500_000))
def test_stop_clock(offset: int, grace: int) -> None:
    """Early watchdog and late manager stops shift the boundary both ways."""
    policy = dc.replace(DEFAULT, grace_us=grace)
    for start in (policy.runtime_us - offset, policy.runtime_us + offset):
        boundary = policy.escalation_us(start)
        for tick in (-1, 0, 1):
            now = start + grace + tick
            assert (now >= boundary) == (tick >= 0)


@pytest.mark.parametrize("value", [True, 1.0, "1"])
def test_adapter_exact_type(value: object) -> None:
    """Values equal to an integer cannot substitute another D-Bus type.

    Parameters
    ----------
    value : object
        Non-integer representation of the effective TasksMax setting.
    """
    with pytest.raises(ValueError, match="TasksMax"):
        Settings(dc.replace(FULL, tasks=1)).verify(
            SETTINGS | {"TasksMax": value}, CONTROLLERS
        )
