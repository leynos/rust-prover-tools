"""Exhaust the scope decision table independently of the manager adapter."""

from __future__ import annotations

import dataclasses as dc
import itertools

import pytest

from rust_prover_tools.scopes.decisions import (
    Cause,
    Outcome,
    Primary,
    Request,
    Stops,
    Verifier,
)
from rust_prover_tools.scopes.models import ScopeEvidence
from rust_prover_tools.scopes.policy import ScopePolicy

RECORD = ScopeEvidence(
    run="proof",
    ordinal=1,
    unit="a.scope",
    token=__name__,
    policy=ScopePolicy(100, 10),
    diagnostic=False,
    capture="output.log",
    started_us=5,
    boot="aa-bb",
    inactive_us=110,
    invocation="123",
    manager="timeout",
)
ROWS = tuple(
    itertools.product(
        (Verifier.PASS, Verifier.FAIL, None),
        ("success", "timeout", "oom-kill", "failed", None),
        (True, False),
        (False, True),
    )
)


@pytest.mark.parametrize("status", [0, 7, -15, None])
@pytest.mark.parametrize("case", ROWS)
def test_outcome(
    *,
    case: tuple[Verifier | None, str | None, bool, bool],
    status: int | None,
) -> None:
    """Only one of 240 rows passes, regardless of conflicting success signals."""
    verifier, manager, cleaned, stopped = case
    stops = Stops().observe(runtime=stopped)
    result = Outcome(verifier, manager, status, cleaned=cleaned, stops=stops)
    receipt = dc.replace(
        RECORD,
        verifier=verifier,
        manager=manager,
        status=status,
        cleaned=cleaned,
        stops=stops,
    )
    assert receipt.outcome == result, "receipt changed decision inputs"
    row = (verifier, manager, cleaned, stopped, status)
    eligible = row == ("pass", "success", True, False, 0)
    assert result.passed == eligible, f"unexpected pass classification for {row}"
    missing = manager is None or status is None or not cleaned
    unexplained = manager != "success" or (
        not eligible and verifier is not Verifier.FAIL
    )
    infrastructure = missing or (not stopped and unexplained)
    assert result.infrastructure_failure == infrastructure, f"wrong diagnosis for {row}"
    if eligible:
        assert result.primary is None, f"passing row has primary cause: {row}"
    if stopped and verifier is not Verifier.FAIL:
        assert result.primary is Primary.RUNTIME, f"stopped row primary for {row}"
    assert (result.verifier, result.manager, result.status) == (
        verifier,
        manager,
        status,
    ), f"outcome overwrote independent input for {row}"
    if verifier is Verifier.FAIL:
        assert result.primary is Primary.VERIFIER, f"lost verifier failure for {row}"


@pytest.mark.parametrize("veto", ["interrupted", "setup_failed", "evidence_failed"])
def test_veto(veto: str) -> None:
    """Each independent veto suffices on the otherwise eligible row."""
    result = Outcome(
        Verifier.PASS,
        "success",
        0,
        cleaned=True,
        interrupted=veto == "interrupted",
        setup_failed=veto == "setup_failed",
        evidence_failed=veto == "evidence_failed",
    )
    assert not result.passed


def test_requested_stop() -> None:
    """Even without manager confirmation a request precludes success."""
    assert not Outcome(
        Verifier.PASS, "success", 0, cleaned=True, stops=Stops(request=Request.WATCHDOG)
    ).passed


def test_verifier_primary() -> None:
    """Retain the proof failure through missing output and cleanup failure."""
    result = Outcome(Verifier.FAIL, None, 7, cleaned=False, evidence_failed=True)
    assert result.primary is Primary.VERIFIER
    assert result.infrastructure_failure, "missing evidence must fail infrastructure"


def test_stop_order() -> None:
    """Observe turns in sequence and give runtime priority within one turn."""
    initial = Stops()
    runtime = initial.observe(runtime=True)
    watchdog = initial.observe(Request.WATCHDOG)
    tie = initial.observe(Request.WATCHDOG, runtime=True)
    assert runtime == Stops(None, Cause.RUNTIME)
    assert tie == Stops(Request.WATCHDOG, Cause.RUNTIME)
    assert runtime.observe(Request.WATCHDOG) == tie
    assert watchdog.observe(runtime=True) == watchdog
    assert watchdog.observe(Request.CANCEL) == watchdog
    cancelled = initial.observe(Request.CANCEL)
    assert cancelled.observe(Request.WATCHDOG, runtime=True) == Stops(
        Request.CANCEL, Cause.CANCEL
    )
    assert initial == Stops()


def test_escalation_is_not_runtime() -> None:
    """Generic timeout cannot supersede a known cause or prove runtime expiry."""
    generic = Outcome(Verifier.PASS, "timeout", 0, cleaned=True)
    assert generic.infrastructure_failure
    assert generic.stops.cause is None
    watchdog = Outcome(
        Verifier.PASS,
        "timeout",
        0,
        cleaned=True,
        stops=Stops().observe(Request.WATCHDOG),
    )
    assert watchdog.primary is Primary.WATCHDOG


def test_unknown_manager_result() -> None:
    """Preserve unfamiliar manager evidence and fail closed."""
    raw = "future-manager-result"
    result = Outcome(Verifier.FAIL, raw, 0, cleaned=True)
    assert result.manager == raw
    assert result.primary is Primary.VERIFIER
    assert result.infrastructure_failure, "missing evidence must fail infrastructure"


@pytest.mark.parametrize("failure", ["none", "setup", "evidence"])
def test_secondary_failure(failure: str) -> None:
    """A verifier failure alone is independent of evidence and setup failures."""
    result = Outcome(
        Verifier.FAIL,
        "success",
        7,
        cleaned=True,
        setup_failed=failure == "setup",
        evidence_failed=failure == "evidence",
    )
    assert result.infrastructure_failure == (failure != "none")


def test_oom_attribution() -> None:
    """Runtime then OOM precede a simultaneous request, never an earlier one."""
    initial = Stops()
    oom = initial.observe(Request.CANCEL, oom=True)
    assert oom.request is Request.CANCEL
    assert oom.cause is Cause.OOM
    assert (
        initial.observe(Request.CANCEL, runtime=True, oom=True).cause is Cause.RUNTIME
    )
    assert initial.observe(Request.WATCHDOG).observe(oom=True).cause is Cause.WATCHDOG
    result = Outcome(Verifier.PASS, "oom-kill", -9, cleaned=True, stops=oom)
    assert result.primary is Primary.OOM
    assert not result.infrastructure_failure
