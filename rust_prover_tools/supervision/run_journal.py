"""Emit one run's live evidence and publish its final report.

The supervision loop decides what happened; this collaborator decides what to
write about it. Keeping the two apart means the loop can read as the stop and
accounting rules, while every sink write and the report publication sit in one
place that a test can replace or make fail without touching the loop.
"""

from __future__ import annotations

import dataclasses as dc
import typing as typ

from rust_prover_tools.supervision.events import (
    RunStart,
    harness_finish_record,
    harness_start_record,
    run_finish_record,
    run_start_record,
)
from rust_prover_tools.supervision.run_finalize import (
    ReportInput,
    RunLedger,
    assemble_report,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt

    from rust_prover_tools.supervision.config import SupervisionConfig
    from rust_prover_tools.supervision.models import HarnessSpec
    from rust_prover_tools.supervision.protocols import Clock, ReportWriter
    from rust_prover_tools.supervision.results import (
        DiagnosticRef,
        HarnessResult,
        RunReport,
    )
    from rust_prover_tools.supervision.sinks import Diagnostics

__all__ = ("RunJournal",)


@dc.dataclass(slots=True)
class RunJournal:
    """Write one run's live records and publish its final report.

    Attributes
    ----------
    run_id : str
        Unique run identifier.
    config : SupervisionConfig
        Policy supplying the configured report destination.
    diagnostics : Diagnostics
        Live evidence destinations.
    report_writer : ReportWriter
        Publishes the final report.
    clock : Clock
        Wall-clock source for the closing record.
    """

    run_id: str
    config: SupervisionConfig
    diagnostics: Diagnostics
    report_writer: ReportWriter
    clock: Clock

    def emit_start(
        self,
        expected: cabc.Sequence[HarnessSpec],
        started_at: dt.datetime,
        ledger: RunLedger,
    ) -> None:
        """Write the run's opening evidence record, retaining a sink failure."""
        packages = tuple(dict.fromkeys(spec.package for spec in expected))
        try:
            self.diagnostics.emit(
                run_start_record(
                    RunStart(
                        run_id=self.run_id,
                        timestamp=started_at,
                        packages=packages,
                        harness_count=len(expected),
                        config=self.config,
                    )
                )
            )
        except (OSError, ValueError) as error:
            ledger.diagnostic_error = error

    def emit_harness_start(
        self,
        spec: HarnessSpec,
        timestamp: dt.datetime,
        ledger: RunLedger,
    ) -> DiagnosticRef | None:
        """Write one harness's opening record, retaining a sink failure."""
        try:
            return self.diagnostics.emit(
                harness_start_record(
                    run_id=self.run_id,
                    spec=spec,
                    timestamp=timestamp,
                )
            )
        except (OSError, ValueError) as error:
            ledger.diagnostic_error = error
            return None

    def emit_finish(self, result: HarnessResult, ledger: RunLedger) -> None:
        """Write one harness-finish record, retaining a sink failure."""
        try:
            self.diagnostics.emit(
                harness_finish_record(run_id=self.run_id, result=result)
            )
        except (OSError, ValueError) as error:
            if ledger.diagnostic_error is None:
                ledger.diagnostic_error = error

    def finalize(
        self,
        ledger: RunLedger,
        started_at: dt.datetime,
        expected: cabc.Sequence[HarnessSpec],
        signum_of: cabc.Callable[[], int | None],
    ) -> RunReport:
        """Build, emit, and optionally write the run's final report.

        The interruption signal is read twice: once to assemble the report,
        and once after the closing evidence has been written. A signal that
        arrives while the `run-finish` record or the report is being written
        still publishes and returns an interrupted report, and the corrected
        report is emitted as a second `run-finish` record so the JSONL closing
        diagnostics describe the same outcome the returned report does. A run
        that receives no signal keeps its single assembled result.
        """
        signum = signum_of()
        if signum is not None:
            ledger.interrupted = True
            ledger.interrupt_signal = signum
        ledger.finished_at = self.clock.now()
        report = self._assemble(ledger, started_at, expected)
        diagnostic_error = ledger.diagnostic_error or self.diagnostics.error
        # The report destination is independent of the live sinks. A sink may
        # raise anything, so every failure is retained here and the report is
        # published before the first evidence failure is re-raised.
        retained: Exception | None = None
        try:
            self._emit_finish(ledger.finished_at, report)
        except Exception as error:  # ruff: ignore[catch-exception-or-base-exception] - retained
            retained = error
        self._write_report(report)
        latest = signum_of()
        if latest is not None and latest != signum:
            # A signal that landed while the closing evidence was written
            # changes what the run means, so publish the corrected report and
            # the closing record that describes it.
            ledger.interrupted = True
            ledger.interrupt_signal = latest
            report = self._assemble(ledger, started_at, expected)
            try:
                self._emit_finish(ledger.finished_at, report)
            except Exception as error:  # ruff: ignore[catch-exception-or-base-exception] - retained
                if retained is None:
                    retained = error
            self._write_report(report)
        failure = diagnostic_error or self.diagnostics.error or retained
        if failure is not None:
            raise failure
        return report

    def _emit_finish(self, timestamp: dt.datetime, report: RunReport) -> None:
        """Emit and flush one run-finish record for `report`."""
        self.diagnostics.emit(
            run_finish_record(
                run_id=self.run_id,
                timestamp=timestamp,
                report=report,
            )
        )
        self.diagnostics.flush()

    def _assemble(
        self,
        ledger: RunLedger,
        started_at: dt.datetime,
        expected: cabc.Sequence[HarnessSpec],
    ) -> RunReport:
        """Assemble the typed report from the ledger's current facts."""
        return assemble_report(
            ReportInput(
                expected=tuple(expected),
                results=tuple(ledger.results),
                executed=tuple(ledger.executed),
                interrupted=ledger.interrupted,
                interrupt_signal=ledger.interrupt_signal,
                run_id=self.run_id,
                started_at=started_at,
                finished_at=typ.cast("dt.datetime", ledger.finished_at),
            )
        )

    def _write_report(self, report: RunReport) -> None:
        """Write the JSON report when a destination is configured."""
        path = self.config.sinks.report_path
        if path is not None:
            self.report_writer(path, report)
