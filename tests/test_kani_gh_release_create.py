"""The adapter's draft creation and its refusal of ambiguous releases.

A run that creates a draft keeps the identifier from the create response, and an
observation that finds two releases for one tag refuses to choose between them;
both are what stop a lagging release list from producing a second draft
(https://github.com/leynos/rust-prover-tools/issues/304).
"""

from __future__ import annotations

import typing as typ

import pytest

from rust_prover_tools.errors import ProverToolError
from rust_prover_tools.kani_snapshot.gh_release.api import GhReleaseApi
from tests import kani_publish_fixtures as fixtures
from tests.test_kani_gh_release_fixtures import _ReleaseServer

if typ.TYPE_CHECKING:
    from cmd_mox import CmdMox

pytest_plugins = ("cmd_mox.pytest_plugin",)


def test_create_draft_refuses_a_response_without_an_identifier(
    cmd_mox: CmdMox,
) -> None:
    """Later steps address the draft by id, so a response without one is an error."""
    cmd_mox.stub("gh").returns(stdout="{}")
    with pytest.raises(ProverToolError, match="release identifier"):
        GhReleaseApi().create_draft(fixtures.expected())


def test_observe_refuses_two_drafts_for_one_tag(cmd_mox: CmdMox) -> None:
    """Two releases for a tag are never resolved by picking one of them."""
    listed = (
        f"[{fixtures.release_json(draft=True, release_id=4242)},"
        f"{fixtures.release_json(draft=True, release_id=4243)}]"
    )
    cmd_mox.stub("gh").runs(_ReleaseServer(release=None, listed=listed).handle)
    with pytest.raises(ProverToolError, match=r"4242.*4243"):
        GhReleaseApi().observe(fixtures.TAG)
