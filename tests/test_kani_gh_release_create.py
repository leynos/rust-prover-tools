"""The adapter's draft creation and its refusal of ambiguous releases.

A run that creates a draft keeps the identifier from the create response, and an
observation that finds two releases for one tag refuses to choose between them;
both are what stop a lagging release list from producing a second draft
(https://github.com/leynos/rust-prover-tools/issues/304).
"""

from __future__ import annotations

import json
import typing as typ

import pytest

from rust_prover_tools.errors import ProverToolError
from rust_prover_tools.kani_snapshot.gh_release.api import GhReleaseApi
from tests import kani_publish_fixtures as fixtures
from tests.test_kani_gh_release_fixtures import _ReleaseServer

if typ.TYPE_CHECKING:
    from cmd_mox import CmdMox, Invocation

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


def test_observe_refuses_a_draft_beside_a_published_release(cmd_mox: CmdMox) -> None:
    """The tag endpoint finding a release does not excuse a draft in the list."""
    listed = f"[{fixtures.release_json(draft=True, release_id=4243)}]"
    server = _ReleaseServer(
        release=fixtures.release_json(draft=False, release_id=4242), listed=listed
    )
    cmd_mox.stub("gh").runs(server.handle)
    with pytest.raises(ProverToolError, match=r"4242.*4243"):
        GhReleaseApi().observe(fixtures.TAG)


def test_observe_reads_every_page_before_accepting_one_match(
    cmd_mox: CmdMox,
) -> None:
    """A second release on a later page is found, not missed."""
    full_page = [
        json.loads(fixtures.release_json(draft=True, release_id=1000 + index))
        | {"tag_name": f"other-{index}"}
        for index in range(100)
    ]
    first = json.dumps([
        json.loads(fixtures.release_json(draft=True, release_id=4242)),
        *full_page[1:],
    ])
    second = f"[{fixtures.release_json(draft=True, release_id=4243)}]"
    pages = {1: first, 2: second}

    def handle(invocation: Invocation) -> tuple[str, str, int]:
        """Serve the two list pages and nothing else."""
        path = invocation.args[1]
        if "releases?" in path:
            page = int(path.rsplit("page=", maxsplit=1)[1])
            return (pages[page], "", 0)
        return ("", "gh: HTTP 404: Not Found", 1)

    cmd_mox.stub("gh").runs(handle)
    with pytest.raises(ProverToolError, match=r"4242.*4243"):
        GhReleaseApi().observe(fixtures.TAG)
