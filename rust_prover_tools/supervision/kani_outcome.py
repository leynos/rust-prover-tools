"""Outcome construction for one Kani attempt.

The adapter decides which outcome applies; this module builds that outcome's
classification from the evidence it retained. Keeping it apart lets the
adapter read as the documented precedence and keeps each module small.
"""

from __future__ import annotations

import dataclasses as dc
import typing as typ

from rust_prover_tools.kani_log import ASSERTION_KIND, HarnessBlock, KaniLog
from rust_prover_tools.supervision.models import (
    ExecutionStatus,
    ProofVerdict,
)
from rust_prover_tools.supervision.results import HarnessClassification

if typ.TYPE_CHECKING:
    from rust_prover_tools.supervision.attempt_evidence import AttemptEvidence
    from rust_prover_tools.supervision.kani_observer import KaniLiveFacts

__all__ = (
    "Observed",
    "classification",
    "classify_log",
    "observe",
    "observed_verdict",
)


@dc.dataclass(frozen=True, slots=True)
class Observed:
    """The evidence one attempt produced, independent of its status.

    Attributes
    ----------
    verdict : ProofVerdict
        Verdict the attempt's own records establish.
    progress : str | None
        Last recognised progress line, when one was observed.
    identities : tuple[str, ...]
        Package-qualified harness identities the attempt observed.
    """

    verdict: ProofVerdict = ProofVerdict.UNKNOWN
    progress: str | None = None
    identities: tuple[str, ...] = ()


def observe(evidence: AttemptEvidence, facts: KaniLiveFacts) -> Observed:
    """Return every fact the attempt produced, independent of its status.

    Parameters
    ----------
    evidence : AttemptEvidence
        Settled attempt supplying the package that qualifies each identity.
    facts : KaniLiveFacts
        Live facts read before the final parse.

    Returns
    -------
    Observed
        The verdict, last progress line, and package-qualified identities.

    Notes
    -----
    Only confirmed live selections are credited. A selection read after a
    multiline description may be prose, so only the authoritative parse can
    establish it, and this fallback must not name it. `observed_verdict`
    applies the same exact-identity check to the verdict records.
    """
    return Observed(
        verdict=observed_verdict(evidence, facts),
        progress=facts.last_progress,
        identities=tuple(
            f"{evidence.spec.package}::{name}" for name in facts.confirmed_records
        ),
    )


def observed_verdict(
    evidence: AttemptEvidence,
    facts: KaniLiveFacts,
) -> ProofVerdict:
    """Return the verdict the attempt's own log already reported, if any.

    Parameters
    ----------
    evidence : AttemptEvidence
        Settled attempt supplying the requested harness identity.
    facts : KaniLiveFacts
        Live selection and verdict records accumulated by the observer.

    Returns
    -------
    ProofVerdict
        `PASSED` or `FAILED` when exactly one live selection and one live
        verdict name the requested harness, otherwise `UNKNOWN`.

    Notes
    -----
    Attribution is exact pretty-name equality, and both records must match: a
    verdict from another harness is not this attempt's evidence. Two targets
    can print one pretty name, so more than one matching selection also leaves
    the verdict `UNKNOWN`. A stop outranks the status but not evidence the
    verifier already produced, which is why the verdict is recorded separately
    from the termination.
    """
    selected = [
        name for name in facts.selection_records if name == evidence.spec.harness
    ]
    matching = [
        verdict for name, verdict in facts.verdicts if name == evidence.spec.harness
    ]
    if len(selected) != 1 or len(matching) != 1:
        # Two targets can print one pretty name; with more than one matching
        # selection there is no single attempt to attribute the verdict to.
        return ProofVerdict.UNKNOWN
    return ProofVerdict.PASSED if matching[0] == "SUCCESSFUL" else ProofVerdict.FAILED


def proof_verdict(block: HarnessBlock) -> ProofVerdict:
    """Return the verifier verdict the block states.

    Parameters
    ----------
    block : HarnessBlock
        Parsed block whose own verdict is read.

    Returns
    -------
    ProofVerdict
        `PASSED` when the block succeeded, `FAILED` when it reports a failure,
        otherwise `UNKNOWN`.

    Notes
    -----
    This function performs no attribution. The caller must establish that
    `block` is the single parsed block for the requested harness, as
    `KaniAdapter` does, before treating the result as that attempt's verdict.
    """
    if block.succeeded:
        return ProofVerdict.PASSED
    if block.verdict == "FAILED":
        return ProofVerdict.FAILED
    return ProofVerdict.UNKNOWN


def is_failed(block: HarnessBlock) -> bool:
    """Whether the block reports a failure that is not an expected panic.

    Parameters
    ----------
    block : HarnessBlock
        Parsed block whose verdict and checks are read.

    Returns
    -------
    bool
        `True` when the block failed, unless every failed check is the panic
        the harness declared with ``should_panic``.

    Notes
    -----
    This function performs no attribution; the caller must have established
    that `block` describes the requested harness.
    """
    if block.verdict == "FAILED":
        return True
    failed = [item for item in block.checks if item.status == "FAILURE"]
    if not failed or not block.panics_as_expected:
        return bool(failed)
    return any(item.kind != ASSERTION_KIND for item in failed)


def termination_status(
    evidence: AttemptEvidence,
    detail: str,
) -> tuple[ExecutionStatus, str] | None:
    """Return the termination classification after a passing log, if any.

    Parameters
    ----------
    evidence : AttemptEvidence
        Settled attempt carrying the exit status and signal.
    detail : str
        Description the caller uses for a non-zero termination.

    Returns
    -------
    tuple[ExecutionStatus, str] | None
        The termination status and its detail, or `None` when the child exited
        zero with no signal.

    Notes
    -----
    A signalled child is `EXIT_NONZERO` even when its exit code is unknown; an
    unknown status with no signal is `ERROR`. This function reads termination
    evidence only, so the caller must keep it behind the proof verdict.
    """
    if evidence.signal_number is not None:
        return ExecutionStatus.EXIT_NONZERO, detail
    if evidence.exit_code is None:
        return ExecutionStatus.ERROR, "no exit status"
    if evidence.exit_code != 0:
        return ExecutionStatus.EXIT_NONZERO, detail
    return None


def termination_detail_text(evidence: AttemptEvidence) -> str:
    """Describe the termination without conflating a policy stop with an OOM.

    Parameters
    ----------
    evidence : AttemptEvidence
        Settled attempt carrying the exit status, signal, and cgroup delta.

    Returns
    -------
    str
        The exit status or signal, followed by the observed ``oom_kill`` delta
        when the cgroup evidence provided one.

    Notes
    -----
    The delta is reported as evidence of a kernel OOM, never as its proof; a
    policy stop is described by the stop reason elsewhere.
    """
    if evidence.exit_code is None and evidence.signal_number is None:
        detail = "the child reported no exit status"
    elif evidence.signal_number is not None:
        detail = f"child ended by signal {evidence.signal_number}"
    else:
        detail = f"child exited {evidence.exit_code}"
    if evidence.os_reported_oom_kill is not None:
        detail = f"{detail}; oom_kill_delta={evidence.os_reported_oom_kill}"
    return detail


def classification(
    status: ExecutionStatus,
    *,
    detail: str,
    observed: Observed | None = None,
) -> HarnessClassification:
    """Build one adapter classification.

    Parameters
    ----------
    status : ExecutionStatus
        Outcome the adapter selected.
    detail : str
        Explanation of that outcome.
    observed : Observed | None
        Verdict, progress, and identities to carry, or `None` for none.

    Returns
    -------
    HarnessClassification
        The status with its observed facts copied verbatim.
    """
    facts = observed or Observed()
    return HarnessClassification(
        status=status,
        proof_verdict=facts.verdict,
        detail=detail,
        last_progress=facts.progress,
        observed=facts.identities,
    )


def classify_log(
    evidence: AttemptEvidence,
    log: KaniLog | None,
    observed: Observed,
    failure_reason: str | None = None,
) -> HarnessClassification:
    """Classify the attempt from its parsed log.

    Parameters
    ----------
    evidence : AttemptEvidence
        Settled attempt whose termination qualifies the block's verdict.
    log : KaniLog | None
        Parsed log retained for the attempt, or `None` when parsing refused.
    observed : Observed
        Facts already observed, copied into the result unless the block
        supplies a verdict.
    failure_reason : str | None
        Why the shared parser refused the log, when it did.

    Returns
    -------
    HarnessClassification
        The verdict and termination outcome selected from the block.

    Notes
    -----
    The caller must verify that the single parsed block names the requested
    harness before relying on this result. `KaniAdapter` performs that check
    against `evidence.spec.harness` before deferring to this function; with a
    block for another harness, the verdict and identity would describe the
    wrong attempt. This function reads the block it is given and does not
    perform the attribution check itself.
    """
    if log is None:
        reason = failure_reason or "unknown refusal"
        return classification(
            ExecutionStatus.ERROR,
            detail=f"malformed verifier output: {reason}",
            observed=observed,
        )
    if len(log.blocks) != 1:
        return classification(
            ExecutionStatus.ERROR,
            detail=(
                "the parsed log does not contain exactly one harness block: "
                f"{len(log.blocks)}"
            ),
            observed=observed,
        )
    (block,) = log.blocks
    verdict = dc.replace(observed, verdict=proof_verdict(block))
    termination_detail = termination_detail_text(evidence)
    if is_failed(block):
        return classification(
            ExecutionStatus.FAILED, detail=termination_detail, observed=verdict
        )
    termination = termination_status(evidence, termination_detail)
    if termination is not None:
        return classification(termination[0], detail=termination[1], observed=verdict)
    if block.succeeded:
        return classification(
            ExecutionStatus.PASSED,
            detail=termination_detail,
            observed=dc.replace(verdict, verdict=ProofVerdict.PASSED),
        )
    return classification(
        ExecutionStatus.ERROR,
        detail=f"{termination_detail}; verifier reported no verdict",
        observed=dc.replace(verdict, verdict=ProofVerdict.UNKNOWN),
    )
