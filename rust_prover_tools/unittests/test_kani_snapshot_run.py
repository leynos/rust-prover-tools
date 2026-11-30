"""Contract tests for executing a proof through the active snapshot."""

from __future__ import annotations

import dataclasses as dc
import logging
import os
import shutil
import typing as typ

import pytest

from rust_prover_tools.errors import ProverToolError
from rust_prover_tools.kani_snapshot.identity import snapshot_layout
from rust_prover_tools.kani_snapshot.install import (
    InstallOptions,
    check_active_snapshot,
    install_snapshot,
)
from rust_prover_tools.kani_snapshot.install_state import write_active
from rust_prover_tools.kani_snapshot.run import (
    ProofContext,
    RunOptions,
    SnapshotOutput,
    prepare_snapshot_proof,
    run_snapshot,
)
from tests.kani_snapshot_install_fixtures import (
    events_from,
    install_hooks,
    install_options,
    make_case,
)

if typ.TYPE_CHECKING:
    from pathlib import Path

    from rust_prover_tools.kani_snapshot.identity import SnapshotRuntime
    from rust_prover_tools.kani_snapshot.install_model import InstallHooks
    from rust_prover_tools.kani_snapshot.receipt_model import SetupEvidence


@pytest.fixture
def installed(tmp_path: Path) -> tuple[RunOptions, InstallHooks]:
    """Install the fixture snapshot and return run options and hooks."""
    case = make_case(tmp_path)
    hooks = install_hooks(case)
    install_snapshot(install_options(case), hooks)
    return RunOptions(pin=case.pin, cache_home=case.cache_home), hooks


def test_run_forwards_arguments_and_exit_status(
    installed: tuple[RunOptions, InstallHooks],
) -> None:
    """The launcher receives every argument and its status is preserved."""
    options, hooks = installed
    result = run_snapshot(
        RunOptions(
            pin=options.pin,
            args=("--harness", "bounded push", "--output-format=terse"),
            cache_home=options.cache_home,
        ),
        hooks,
    )
    assert result.exit_code == 7, "launcher exit status was not preserved"
    assert result.stdout.splitlines() == [
        "--harness",
        "bounded push",
        "--output-format=terse",
    ], "launcher did not receive the forwarded arguments"


def test_run_returns_a_bounded_tail_of_proof_output(
    installed: tuple[RunOptions, InstallHooks],
) -> None:
    """A verbose proof is mirrored but its capture stays bounded.

    The fixture launcher echoes every forwarded argument and exits 7. Enough
    arguments make its output exceed the retained budget, so the result must
    hold the newest lines, not everything the launcher wrote.
    """
    options, hooks = installed
    args = tuple(f"arg{index:05d}" for index in range(12000))

    result = run_snapshot(
        RunOptions(
            pin=options.pin,
            args=args,
            cache_home=options.cache_home,
        ),
        hooks,
    )

    assert result.exit_code == 7, "launcher exit status was not preserved"
    assert len(result.stdout.encode("utf-8")) <= 64 * 1024, "capture grew unbounded"
    assert "arg11999" in result.stdout, "bounded capture dropped the newest output"
    assert "arg00000" not in result.stdout, "bounded capture retained the oldest output"


def test_run_rejects_a_setup_command(
    installed: tuple[RunOptions, InstallHooks],
) -> None:
    """Forwarded setup would replace the pinned backend."""
    options, hooks = installed
    with pytest.raises(ProverToolError, match=r"setup command"):
        run_snapshot(
            RunOptions(pin=options.pin, args=("setup",), cache_home=options.cache_home),
            hooks,
        )


def test_run_rejects_the_lean_backend(
    installed: tuple[RunOptions, InstallHooks],
) -> None:
    """The Lean backend is outside the snapshot's pinned support."""
    options, hooks = installed
    with pytest.raises(ProverToolError, match=r"Lean"):
        run_snapshot(
            RunOptions(
                pin=options.pin,
                args=("-Z", "lean"),
                cache_home=options.cache_home,
            ),
            hooks,
        )


def test_a_qualified_command_rejects_a_cargo_routing_override(
    installed: tuple[RunOptions, InstallHooks],
    tmp_path: Path,
) -> None:
    """A derived invocation cannot re-route the Cargo build early checked."""
    options, hooks = installed
    qualified = prepare_snapshot_proof(
        RunOptions(pin=options.pin, cache_home=options.cache_home),
        hooks,
        context=ProofContext(cwd=tmp_path, environment=os.environ),
    )

    with pytest.raises(ProverToolError, match=r"Cargo routing"):
        qualified.command(
            ("--manifest-path", "elsewhere/Cargo.toml"),
            SnapshotOutput(echo=False, capture=False),
        )


def test_run_requires_an_installed_snapshot(tmp_path: Path) -> None:
    """Running without a generation is a clear error, not a PATH fallback."""
    case = make_case(tmp_path)
    with pytest.raises(ProverToolError, match=r"not installed"):
        run_snapshot(
            RunOptions(pin=case.pin, cache_home=case.cache_home),
            install_hooks(case),
        )


def test_run_executes_the_generation_it_validated(
    installed: tuple[RunOptions, InstallHooks],
) -> None:
    """A pointer switch after validation cannot redirect the proof.

    `check_active_snapshot` validates one generation and reports it. Re-reading
    active pointer afterwards would let a concurrent repair swap in a
    different, unvalidated generation between the check and the launch.
    """
    options, hooks = installed
    check_options = InstallOptions(
        pin=options.pin,
        cache_home=options.cache_home,
    )
    identity = check_active_snapshot(check_options, hooks)
    layout = snapshot_layout(options.pin, cache_home=options.cache_home)
    other_name = "switched-generation"
    other = layout.identity_dir / "generations" / other_name
    shutil.copytree(identity.generation, other)
    other_launcher = (
        other / "kani-home" / f"kani-{identity.backend_version}" / "bin" / "kani"
    )
    other_launcher.write_bytes(b"#!/bin/sh\nexit 42\n")
    other_launcher.chmod(0o755)

    def switch_pointer(
        runtime: SnapshotRuntime,
        timeout_seconds: float | None,
    ) -> SetupEvidence:
        """Publish a different generation while validation is in progress."""
        write_active(layout, other_name)
        return hooks.probe(runtime, timeout_seconds)

    result = run_snapshot(options, dc.replace(hooks, probe=switch_pointer))

    assert result.exit_code == 7, "run executed the switched generation"


def test_run_refuses_unprovable_cargo_routing(
    installed: tuple[RunOptions, InstallHooks],
    tmp_path: Path,
) -> None:
    """A package backend the child cannot shadow stops the proof first."""
    options, hooks = installed
    repository = tmp_path / "repository"
    (repository / ".cargo").mkdir(parents=True)
    (repository / ".cargo" / "config.toml").write_text(
        '[profile.dev.package."*"]\ncodegen-backend = "cranelift"\n',
        encoding="utf-8",
    )

    with pytest.raises(ProverToolError, match=r"package"):
        run_snapshot(
            RunOptions(
                pin=options.pin,
                cache_home=options.cache_home,
                cwd=repository,
            ),
            hooks,
        )


def test_a_relative_wrapper_probe_runs_from_the_proof_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The identity probe and the proof resolve a relative wrapper alike.

    A relative `RUSTC_WRAPPER` is resolved by the proof against its own
    directory. If the probe ran in the process directory, it could validate a
    different file or fail on a missing one. The wrapper here exists only in
    the proof directory, while the process runs elsewhere.
    """
    case = make_case(tmp_path)
    install_snapshot(install_options(case), install_hooks(case))
    proof = tmp_path / "proof"
    (proof / "tools").mkdir(parents=True)
    wrapper = proof / "tools" / "admit"
    wrapper.write_text('#!/bin/sh\nexec "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    process = tmp_path / "process"
    process.mkdir()
    environment = {
        "HOME": str(tmp_path),
        "RUSTC_WRAPPER": "./tools/admit",
    }

    monkeypatch.chdir(process)
    qualified = prepare_snapshot_proof(
        RunOptions(pin=case.pin, cache_home=case.cache_home),
        None,
        context=ProofContext(cwd=proof, environment=environment),
        validate_arguments=False,
    )

    assert qualified.cwd == proof.resolve()
    assert qualified.environment["RUSTC_WRAPPER"] == "./tools/admit"


def test_run_reports_correlated_process_spans(
    installed: tuple[RunOptions, InstallHooks],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The overall run and the launcher each report a timed span."""
    options, hooks = installed

    with caplog.at_level(logging.DEBUG, logger="rust_prover_tools"):
        run_snapshot(options, hooks)

    events = events_from(caplog)
    launches = [
        event
        for event in events
        if str(event["event"]).startswith("kani.snapshot.launch.")
    ]
    assert [event["event"] for event in launches] == [
        "kani.snapshot.launch.start",
        "kani.snapshot.launch.complete",
    ], "the launcher process boundary did not report a correlated span"
    runs = [
        event
        for event in events
        if str(event["event"]).startswith("kani.snapshot.run.")
    ]
    assert [event["event"] for event in runs] == [
        "kani.snapshot.run.start",
        "kani.snapshot.run.complete",
    ]
    completion = runs[1]
    assert completion["outcome"] == "failure", "a nonzero proof exit read as success"
    assert completion["exit_code"] == 7, "the reported exit code was not the launcher's"
    assert typ.cast("float", completion["elapsed_seconds"]) >= 0.0
