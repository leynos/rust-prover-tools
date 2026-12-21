# rust-prover-tools 0.3.0 migration guide

This guide describes the additive changes an existing user needs to know about
in the next minor release after rust-prover-tools 0.2.0. The package version in
`pyproject.toml` is updated when that release is cut; the commands below are
already present on the main branch. No existing command is removed or renamed.
A caller that keeps the Kani 0.67.0 pin and does not adopt the new analysis
commands needs no Kani edit. Readers new to the tool should start with the
[users' guide](users-guide.md).

## Scoped proof library

Python callers can opt into `rust_prover_tools.scopes` on Linux with systemd
254 or later. This additive API leaves the default process-group route, CLI,
and existing Kani and Verus commands unchanged. No migration is required. See
the [scoped proof library](users-guide.md#scoped-proof-library) for the
invocation and recovery examples.

## What changed

`prover-tools kani install` now selects a qualified prebuilt Kani release for
the host target. Kani 0.67.0 and 0.68.0 are qualified on Linux and macOS for
x86_64 and aarch64. See [Kani commands](users-guide.md#kani-commands).

Three commands report what a captured verifier run proved, without needing the
verifier installed at analysis time:

- `prover-tools kani analyse-log` reads a captured `cargo kani --verbose`
  transcript and reports one neutral outcome per manifest claim. See
  [Kani log analysis](users-guide.md#kani-log-analysis).
- `prover-tools verus analyse-log` reads a captured Verus transcript and reports
  what the run proved, including a declared negative-control region. See
  [Verus log analysis](users-guide.md#verus-log-analysis).
- `prover-tools audit trust` lists the places a proof asked Kani or Verus to
  accept something without proof. See [Trust audit](users-guide.md#trust-audit).

The Verus parser is a new design rather than a port. The Kani parser and trust
audit are adopted from combobulate and record their grammar decisions in
[the CLI design](prover-tools-cli-design.md#log-analysis-and-trust-audit-adoption).

## What a caller needs to do

A caller that keeps the Kani 0.67.0 pin needs no Kani action on a host with
glibc 2.39 or newer (Ubuntu 24.04 or newer); on an older Linux x86_64 host the
installer stops before downloading, names the required and detected glibc
versions, and the caller must move to a newer runner or install with
`--compile`. A caller that adopts Kani 0.68.0 must move `tools/kani/VERSION`
and its `rust-prover-tools` pin together. The analysis commands are additive:
they read files and print a report, and they do not change the exit status of
`kani exec` or `verus run`. A caller that already captures verifier output can
pass that file to the matching `analyse-log` command.

`verus run` qualifies the selected solver on every run, whether the selection
comes from `--z3` or from `VERUS_Z3_PATH`. A caller that exports
`VERUS_Z3_PATH` must point it at the solver installed by
`prover-tools z3 install`, or at another solver whose banner reports the
calibrated Z3 release; a different release is refused before the first proof
file runs.

A captured log is qualified against a pinned release when one is named or found.
`kani analyse-log` accepts Kani 0.67.0, and `verus analyse-log` accepts the
releases named by `verus analyse-log --help` and the corpus under
`tests/fixtures/verus_logs/`. Name the release with `--verus-release`, or run
in a repository whose `tools/verus/VERSION` pin records it. When neither names
a release, Verus analysis proceeds with an unnamed release and says so rather
than guessing one.

## Compatibility

- The Kani 0.67.0 Linux x86_64 frontend now comes from this repository's
  immutable `kani-frontend-0.67.0-r1` release, pinned by digest, with no
  cargo-quickinstall fallback. Its binaries need glibc 2.39 where the
  cargo-quickinstall ones needed 2.16.
- `kani install` parses the reported `cargo kani --version` on both the
  prebuilt and `--compile` routes and fails on a mismatch unless `--no-verify`
  is passed.
- `kani check-version` fails on suffixed or prerelease version output such as
  `0.68.0-rc1`, `0.68.0+build` or `0.68.0.1`. A consumer whose wrapper prints a
  suffixed version must report a clean release version instead.
- `kani exec` accepts Kani 0.67.0 or 0.68.0 on Linux x86_64 only. It rejects
  mixed or unmatched `rustc-version` and `rust-toolchain-version` metadata.
- `kani analyse-log` remains 0.67.0-only; see
  [Kani log analysis](users-guide.md#kani-log-analysis). The supervised
  snapshot route reads the same shared 0.67.0 grammar, so a reviewed snapshot
  must be Kani 0.67.0; 0.68.0 snapshots are unsupported there until that
  grammar is registered.
- The existing `kani exec`, `verus run` and `z3` commands keep their options
  and exit codes.
- A selected solver continues to be exported as `VERUS_Z3_PATH` for each
  invocation; `verus run --z3` now also reports the qualified solver before the
  first proof file runs.
- A manifest, transcript or source the analysis cannot read is refused rather
  than reported as a clean result. The exit status is `1` for unreadable input
  and `2` for a completed analysis that did not pass.
