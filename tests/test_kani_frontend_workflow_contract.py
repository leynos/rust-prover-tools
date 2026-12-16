"""Contract tests for the Kani frontend build workflow.

The workflow produces an archive whose digest the installer will pin, so the
properties that make that digest trustworthy are asserted here: a manual
trigger only, no write token outside the attestation job, actions pinned by
commit SHA, a toolchain read from a repository file, a double build that fails
on disagreement, and no step that creates a tag or a release.
"""

from __future__ import annotations

import re
import typing as typ
from pathlib import Path

import pytest
import yaml

from tests.conftest import IS_MUTMUT_SANDBOX

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "build-kani-frontend.yml"
TOOLCHAIN = REPO_ROOT / "tools" / "kani-frontend" / "rust-toolchain.toml"
SHA_PIN = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")

pytestmark = pytest.mark.skipif(
    IS_MUTMUT_SANDBOX,
    reason="mutmut's mutants/ sandbox does not copy .github/",
)


@pytest.fixture(scope="module")
def workflow() -> dict[str, typ.Any]:
    """Return the parsed workflow document."""
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers(workflow: dict[str, typ.Any]) -> dict[str, typ.Any]:
    """Return the `on` mapping, which YAML 1.1 parses under the key `True`."""
    return workflow.get("on", workflow.get(True))


def _steps(workflow: dict[str, typ.Any]) -> list[dict[str, typ.Any]]:
    """Return every step of every job."""
    return [step for job in workflow["jobs"].values() for step in job["steps"]]


def test_trigger_is_manual_only(workflow: dict[str, typ.Any]) -> None:
    """Only `workflow_dispatch` starts the workflow."""
    assert set(_triggers(workflow)) == {"workflow_dispatch"}


def test_default_permissions_are_empty(workflow: dict[str, typ.Any]) -> None:
    """Nothing is granted unless a job asks for it."""
    assert workflow["permissions"] == {}


def test_only_the_attest_job_can_write_attestations(
    workflow: dict[str, typ.Any],
) -> None:
    """The source-building job holds no write or OIDC token."""
    assert workflow["jobs"]["build"]["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["attest"]["permissions"] == {
        "attestations": "write",
        "contents": "read",
        "id-token": "write",
    }


def test_build_is_limited_to_the_canonical_main_ref(
    workflow: dict[str, typ.Any],
) -> None:
    """An attestation is only produced from the canonical repository's main."""
    condition = workflow["jobs"]["build"]["if"]
    assert "github.repository == 'leynos/rust-prover-tools'" in condition
    assert "github.ref == 'refs/heads/main'" in condition


def test_every_action_is_pinned_by_commit_sha(workflow: dict[str, typ.Any]) -> None:
    """No action reference floats on a tag or branch."""
    references = [step["uses"] for step in _steps(workflow) if "uses" in step]
    assert references
    assert [ref for ref in references if not SHA_PIN.match(ref)] == []


def test_toolchain_is_an_exact_release_read_from_a_file(
    workflow: dict[str, typ.Any],
) -> None:
    """The channel comes from the repository file and must be exact."""
    channel = re.search(r'^channel = "([^"]+)"$', TOOLCHAIN.read_text(), re.MULTILINE)
    assert channel is not None
    assert re.fullmatch(r"\d+\.\d+\.\d+", channel.group(1))
    script = "\n".join(step.get("run", "") for step in _steps(workflow))
    assert "tools/kani-frontend/rust-toolchain.toml" in script
    assert "dtolnay" not in script


def test_build_installs_locked_twice_and_hands_checks_to_the_script(
    workflow: dict[str, typ.Any],
) -> None:
    """Both rounds install with `--locked`; the checks run from the script."""
    build = {step.get("name"): step for step in workflow["jobs"]["build"]["steps"]}
    script = build["Build and pack twice"]["run"]
    assert "for round in one two" in script
    assert re.search(r"^\s*cargo install --locked kani-verifier ", script, re.MULTILINE)
    assert "target-$round" in script
    # Hosted runners export neither variable, and the script runs under `set -u`.
    assert 'cargo_home="${CARGO_HOME:-$HOME/.cargo}"' in script
    assert 'rustup_home="${RUSTUP_HOME:-$HOME/.rustup}"' in script
    assert "--remap-path-prefix=$cargo_home=/cargo" in script
    assert "--remap-path-prefix=$rustup_home=/rustup" in script
    assert "$CARGO_HOME" not in script
    compare = build["Compare the builds and check what was packed"]
    assert "tools/kani-frontend/verify.sh build" in compare["run"]
    attest = {step.get("name"): step for step in workflow["jobs"]["attest"]["steps"]}
    check = attest["Check the archive still has the built digest"]
    assert "tools/kani-frontend/verify.sh archive" in check["run"]


def test_attestation_follows_the_build_and_the_digest_check(
    workflow: dict[str, typ.Any],
) -> None:
    """The attestation needs the build and runs only after the digest check."""
    attest = workflow["jobs"]["attest"]
    assert attest["needs"] == "build"
    names = [step.get("name") for step in attest["steps"]]
    assert names.index("Check the archive still has the built digest") < names.index(
        "Attest the archive"
    )


def test_workflow_publishes_nothing(workflow: dict[str, typ.Any]) -> None:
    """No step creates a tag or release, and none falls back to quickinstall."""
    script = "\n".join(step.get("run", "") for step in _steps(workflow)).lower()
    for forbidden in ("gh release", "git tag", "git push", "quickinstall"):
        assert forbidden not in script
