"""Deciding whether two readings of a release describe the same state.

A publication step reads the release, then does something that takes time — a
download, a verification, a write — and then has to decide what it may believe.
The answer this module owns is narrow and used at every such boundary: which
parts of a reading describe the release, so that a reading taken across a
change can be told apart from one taken of the same state.

Keeping it apart from the orchestration lets `publish` spend its budget on the
state machine, and keeps the comparison testable on its own.
"""

from __future__ import annotations

import dataclasses as dc
import time
import typing as typ

from rust_prover_tools.errors import ProverToolError
from rust_prover_tools.kani_snapshot.release_model import (
    ObservedRelease,
    ReleaseTransientError,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from rust_prover_tools.kani_snapshot.release_port import ReleaseApi

__all__ = (
    "CreatedDraft",
    "VisibilityWait",
    "await_created",
    "observe_or_keep",
    "settle",
    "state_key",
)

#: Observations spent waiting for a draft the run has just created. GitHub's
#: release list showed one a second late, so a few seconds each way is generous
#: and still ends: running out is a failure, never a reason to create again.
_VISIBILITY_ATTEMPTS: typ.Final[int] = 10

#: Seconds between those observations.
_VISIBILITY_DELAY_SECONDS: typ.Final[float] = 2.0


@dc.dataclass(frozen=True)
class VisibilityWait:
    """How long a run waits for a draft it created to appear in a reading.

    Attributes
    ----------
    attempts : int
        Further observations to make before giving up.
    delay_seconds : float
        Seconds to wait before each of them.
    sleep : Callable[[float], None]
        How the wait is spent; tests replace it so no real time passes.
    """

    attempts: int = _VISIBILITY_ATTEMPTS
    delay_seconds: float = _VISIBILITY_DELAY_SECONDS
    sleep: cabc.Callable[[float], None] = time.sleep


@dc.dataclass(frozen=True)
class CreatedDraft:
    """A draft this run asked GitHub to create.

    Attributes
    ----------
    tag : str
        Tag the draft was created for.
    release_id : int | None
        Identifier from the create response, the one fact a lagging release list
        cannot withhold. `None` when the call failed transiently: the draft may
        or may not exist, and the run cannot tell which.
    """

    tag: str
    release_id: int | None = None


def state_key(observed: ObservedRelease) -> tuple[object, ...]:
    """Return the parts of an observation the policy decides from.

    Every field the policy reads is included, not only the asset set: a draft
    can be retargeted or re-bodied while its bytes are being downloaded, and
    the newer reading is the one that would be refused. Only the computed
    digests are left out, because the two readings sit on either side of a
    download, so one of them carries hashes the other cannot, and that
    difference alone is not a change of state.

    Parameters
    ----------
    observed : ObservedRelease
        The reading to reduce.

    Returns
    -------
    tuple[object, ...]
        The fields the policy decides from, in a stable order.
    """
    return (
        observed.exists,
        observed.is_draft,
        observed.release_id,
        observed.tag,
        observed.target_commitish,
        observed.tag_commit,
        observed.body,
        tuple(
            sorted(
                (asset.name, asset.size, asset.asset_id) for asset in observed.assets
            )
        ),
    )


def settle(
    api: ReleaseApi,
    tag: str,
    observed: ObservedRelease,
    completed: ObservedRelease,
) -> ObservedRelease:
    """Return the reading a completed download may be decided from.

    A download takes time, and its listing may have gone out of date by the
    time it finishes: an asset can be removed after its own bytes were read, a
    draft retargeted, a release's notes rewritten. The completed reading only
    describes the release the policy saw if the release still matches it, so
    the state is read once more and the completed reading is discarded when it
    does not. The newer reading then carries no verification verdict, and the
    next decision asks for the download it needs rather than trusting one taken
    across a change.

    Parameters
    ----------
    api : ReleaseApi
        Adapter that reads release state.
    tag : str
        Release both readings describe.
    observed : ObservedRelease
        Reading the completed work started from.
    completed : ObservedRelease
        Reading the completed work produced. It must derive from `observed`,
        because it is believed only while the release still matches that
        reading.

    Returns
    -------
    ObservedRelease
        `completed` when the release still matches `observed`, otherwise the
        newer reading, which carries no verification verdict.
    """
    confirmed = api.observe(tag)
    if state_key(confirmed) != state_key(observed):
        return confirmed
    return completed


def observe_or_keep(
    api: ReleaseApi,
    tag: str,
    observed: ObservedRelease | None,
) -> ObservedRelease | None:
    """Observe the release once, keeping the previous state after a retryable error.

    Parameters
    ----------
    api : ReleaseApi
        Adapter that reads release state.
    tag : str
        Release to read.
    observed : ObservedRelease | None
        A reading the caller already holds. Supplying one returns it without a
        fresh API read, so a caller that has just observed does not pay for a
        second query.

    Returns
    -------
    ObservedRelease | None
        The supplied or newly read observation, or `None` when none was
        supplied and the read failed in a way a later attempt may survive.
    """
    if observed is not None:
        return observed
    try:
        return api.observe(tag)
    except ReleaseTransientError:
        return None


def await_created(
    api: ReleaseApi,
    created: CreatedDraft,
    observed: ObservedRelease,
    wait: VisibilityWait,
) -> ObservedRelease:
    """Return a reading that shows the draft this run created.

    The release list lags a write, and the tag endpoint never shows drafts, so a
    reading taken just after a create can report the release absent. That
    absence is only "not visible yet": the run holds the identifier GitHub
    assigned, and the draft exists. Deciding from the stale reading would
    create a second draft, so the run observes again, a bounded number of times,
    until the draft appears.

    A create call that failed transiently reports no identifier, so the draft may
    or may not exist; the same wait applies, and running out of it stops the run
    instead of creating a draft that could duplicate one that landed.

    A reading that shows any release is returned unchanged for the policy to
    judge; only absence is waited on.

    Parameters
    ----------
    api : ReleaseApi
        Adapter that reads release state.
    created : CreatedDraft
        The draft this run asked for, by tag and, when known, identifier.
    observed : ObservedRelease
        The reading the run holds.
    wait : VisibilityWait
        How many observations to spend, and how to wait between them.

    Returns
    -------
    ObservedRelease
        A reading in which the release exists.

    Raises
    ------
    ProverToolError
        Raised when the draft is still not visible after the bounded wait. The
        run stops rather than create another draft.
    """
    for _ in range(wait.attempts):
        if observed.exists:
            return observed
        wait.sleep(wait.delay_seconds)
        try:
            observed = api.observe(created.tag)
        except ReleaseTransientError:
            continue
    if observed.exists:
        return observed
    if created.release_id is None:
        msg = (
            f"a create call for {created.tag} failed before reporting a release "
            f"id, and no release is visible after {wait.attempts} observations; "
            "it may have landed, so refusing to create a draft that could "
            "duplicate it. Check the repository's releases for a draft with this "
            "tag, then run again"
        )
        raise ProverToolError(msg)
    msg = (
        f"release {created.release_id} was created for {created.tag} but is not "
        f"visible after {wait.attempts} observations; refusing to create a second "
        "draft. Check the repository's releases for a draft with this tag"
    )
    raise ProverToolError(msg)
