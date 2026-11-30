"""Hold the JSONL closing evidence to a report corrected by a late signal."""

from __future__ import annotations

from rust_prover_tools.supervision import (
    Diagnostics,
    RunOutcome,
    run_supervised,
)
from rust_prover_tools.unittests.supervision_doubles import (
    ScriptedLauncher,
    StepInterrupts,
    VirtualClock,
    spec,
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


class _InterruptingSink:
    """A sink that fires a signal while a chosen record is written."""

    def __init__(self, interrupts: StepInterrupts, trigger: str) -> None:
        """Wrap the interrupt source and the record kind that fires it."""
        self._interrupts = interrupts
        self._trigger = trigger
        self.records: list[dict[str, object]] = []

    def write(self, record: dict[str, object]) -> None:
        """Record the payload and fire once the trigger record is written."""
        self.records.append(record)
        if record.get("record") == self._trigger:
            self._interrupts.fire(15)

    def flush(self) -> None:
        """Do nothing: the sink is in memory."""

    @property
    def offset(self) -> int:
        """A monotonic record count as a stand-in offset."""
        return len(self.records)


@_async_test
async def test_a_signal_during_the_closing_record_corrects_it() -> None:
    """A corrected report is also published as a corrected closing record."""
    clock = VirtualClock()
    interrupts = StepInterrupts()
    sink = _InterruptingSink(interrupts, trigger="run-finish")
    environment = _environment(
        ScriptedLauncher(clock=clock),
        clock,
        interrupts=interrupts,
        sinks=Diagnostics(jsonl=sink),
    )

    report = await run_supervised((spec(),), _config(), environment)

    assert report.outcome is RunOutcome.INTERRUPTED
    finishes = [record for record in sink.records if record["record"] == "run-finish"]
    assert len(finishes) == 2, "the corrected closing record was not published"
    assert finishes[-1]["outcome"] == RunOutcome.INTERRUPTED
    assert finishes[-1]["interrupted"] is True
    assert finishes[-1]["interrupt_signal"] == 15
