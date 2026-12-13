"""A draft that was just created must never be created a second time.

GitHub's release list is eventually consistent: a draft created a moment ago may
not appear in it yet, and the tag endpoint never shows drafts at all. A publisher
that treats that silence as absence creates a second draft and then collides
with itself on the first upload (https://github.com/leynos/rust-prover-tools/issues/304).
These tests drive the real orchestration over a double whose observation lags
its own write, and hold the lemma that one run creates one draft.
"""

from __future__ import annotations

import typing as typ

import pytest

from rust_prover_tools.errors import ProverToolError
from rust_prover_tools.kani_snapshot.publish import publish_release
from rust_prover_tools.kani_snapshot.publish_observation import VisibilityWait
from rust_prover_tools.kani_snapshot.release_policy import ReleaseAction
from tests import kani_publish_fixtures as fixtures
from tests.kani_release_api_fixtures import FakeReleaseApi

if typ.TYPE_CHECKING:
    import pathlib


def _no_sleep(_seconds: float) -> None:
    """Skip the real delay; the double lags by calls, not by time."""


def _visibility(attempts: int) -> VisibilityWait:
    """Return a bounded wait that costs no time."""
    return VisibilityWait(attempts=attempts, delay_seconds=0.0, sleep=_no_sleep)


@pytest.mark.parametrize("lag", [1, 2, 4])
def test_a_lagging_observation_yields_one_draft_and_one_upload_per_asset(
    tmp_path: pathlib.Path, lag: int
) -> None:
    """A draft that is not visible yet is waited for, never created again."""
    api = FakeReleaseApi()
    api.observe_lag = lag
    decision = publish_release(
        fixtures.request(tmp_path), api, visibility=_visibility(attempts=6)
    )
    assert decision.action is ReleaseAction.NOOP, "the publication did not converge"
    assert api.created == 1, f"{api.created} drafts were created for one tag"
    assert api.uploads == sorted(fixtures.PAYLOADS), (
        "every asset must be uploaded exactly once"
    )
    assert api.stored == fixtures.PAYLOADS


def test_a_draft_that_never_becomes_visible_is_refused_not_recreated(
    tmp_path: pathlib.Path,
) -> None:
    """The wait is bounded, and running out of it is a failure, not absence."""
    api = FakeReleaseApi()
    api.observe_lag = 50
    with pytest.raises(ProverToolError, match=r"release 99.*not visible"):
        publish_release(
            fixtures.request(tmp_path), api, visibility=_visibility(attempts=3)
        )
    assert api.created == 1, "a second draft was created while the first was unseen"
    assert not api.uploads, "nothing may be uploaded into a draft nobody can see"


def test_a_visible_draft_costs_no_extra_observation(tmp_path: pathlib.Path) -> None:
    """With no lag the wait is not entered, so the common path is unchanged."""
    waited: list[float] = []
    api = FakeReleaseApi()
    publish_release(
        fixtures.request(tmp_path),
        api,
        visibility=VisibilityWait(attempts=6, delay_seconds=1.0, sleep=waited.append),
    )
    assert not waited, "a draft that was already visible must not be waited for"


def test_a_lost_create_response_waits_for_the_draft_it_may_have_made(
    tmp_path: pathlib.Path,
) -> None:
    """A create that landed but reported a failure is never followed by another.

    The response is lost, so the run holds no release id, and the list lags the
    draft as well. The run must wait for the draft instead of reading the silence
    as absence.
    """
    api = FakeReleaseApi()
    api.observe_lag = 2
    api.fail_next("create_draft", after=True)
    decision = publish_release(
        fixtures.request(tmp_path), api, visibility=_visibility(attempts=6)
    )
    assert decision.action is ReleaseAction.NOOP, "the publication did not converge"
    assert api.created == 1, f"{api.created} drafts were created for one tag"
    assert api.uploads == sorted(fixtures.PAYLOADS)


def test_a_create_that_reported_a_failure_and_left_nothing_stops_the_run(
    tmp_path: pathlib.Path,
) -> None:
    """With no id and no draft in sight the run stops, naming what it cannot know."""
    api = FakeReleaseApi()
    api.fail_next("create_draft", after=False)
    with pytest.raises(ProverToolError, match=r"before reporting a release id"):
        publish_release(
            fixtures.request(tmp_path), api, visibility=_visibility(attempts=3)
        )
    assert api.created == 0, "the failed create must not have landed"
    assert not api.uploads
