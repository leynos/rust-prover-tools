"""Hold a supervised run to requiring at least one expected identity."""

from __future__ import annotations

import pytest

from rust_prover_tools.supervision import run_supervised
from rust_prover_tools.supervision.run_orchestrator import SupervisedRun
from rust_prover_tools.unittests.supervision_doubles import (
    ScriptedLauncher,
    VirtualClock,
)
from rust_prover_tools.unittests.supervision_runner_support import (
    async_test as _async_test,
)
from rust_prover_tools.unittests.supervision_runner_support import (
    config as _config,
)
from rust_prover_tools.unittests.supervision_runner_support import (
    environment as _environment,
)


@_async_test
async def test_run_supervised_refuses_an_empty_selection() -> None:
    """An empty run cannot report a vacuous pass."""
    clock = VirtualClock()
    environment = _environment(ScriptedLauncher(clock=clock), clock)

    with pytest.raises(ValueError, match="at least one"):
        await run_supervised((), _config(), environment)


def test_direct_construction_refuses_an_empty_expected_set() -> None:
    """The public value type enforces the same rule as the runner."""
    clock = VirtualClock()
    environment = _environment(ScriptedLauncher(clock=clock), clock)

    with pytest.raises(ValueError, match="at least one"):
        SupervisedRun(expected=(), config=_config(), environment=environment)
