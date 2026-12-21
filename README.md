# 🦀 rust-prover-tools

[![Ask DeepWiki](https://deepwiki.com/badge.svg)](
https://deepwiki.com/leynos/rust-prover-tools)

*One tidy command-line interface for installing and running the Kani and Verus
Rust provers.*

Pinning a prover is fiddly work: an exact release, a verified archive, a
matching helper toolchain, and the same setup on every machine. This package
collects that work into commands that behave the same on a laptop and in
Continuous Integration (CI).

______________________________________________________________________

## Why rust-prover-tools?

- **Pinned, not guessed**: prover versions come from files in the consuming
  repository (`tools/kani/VERSION`, `tools/verus/VERSION`), so every machine
  and every CI run installs the same build.
- **Verified downloads**: every installer checks its release archive against a
  pinned SHA-256 digest before extracting it. Every archive also carries a byte
  ceiling, an early `Content-Length` check, and a total transfer deadline.
- **Repository-local installs**: Verus lands under `.verus/<version>` rather
  than a shared global toolchain, so projects can pin different releases.
- **One place to change**: workflows that used to live in shell scripts now
  live in a typed Python package with unit, behavioural, and end-to-end tests.

______________________________________________________________________

## Quick start

### Installation

`rust-prover-tools` requires Python 3.14 or later. Install it as an isolated
tool with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install git+https://github.com/leynos/rust-prover-tools
```

Check that the command is on the path:

```bash
prover-tools --help
```

Each [GitHub release](https://github.com/leynos/rust-prover-tools/releases)
carries the project's own wheel, which suits pinned builds. That wheel does not
bundle the `cuprum` and `cyclopts` dependencies, so an offline install also
needs those wheels available from a local index or wheelhouse.

### Basic usage

Run these commands from the root of a repository that pins its prover versions
under `tools/`. Install the pinned Kani release, then confirm that the
installed binary agrees with the pin:

```bash
mkdir -p tools/kani && echo 0.67.0 > tools/kani/VERSION

prover-tools kani install
prover-tools kani check-version
```

`kani install` selects a qualified prebuilt Kani release for the host target,
verifies both publisher-pinned archives, extracts `cargo-kani` and `kani` into
Cargo's binary directory (`$CARGO_HOME/bin`, or `~/.cargo/bin`), runs
`cargo kani setup --use-local-bundle`, and checks the reported version. Kani
0.67.0 and 0.68.0 are qualified on Linux and macOS for x86_64 and aarch64. Use
`--compile` only when a prebuilt release is unsuitable; it builds Kani from
source with `cargo install`.

The example above keeps 0.67.0. A consumer moves `tools/kani/VERSION` and its
`rust-prover-tools` pin together when it adopts 0.68.0.

To execute an already installed, qualified Kani 0.67.0 or 0.68.0 release on
Linux x86_64:

```bash
prover-tools kani exec --installation "$HOME/.kani/kani-0.67.0" \
  --cwd "$PWD" --extra-arg=list
```

The [users' guide](docs/users-guide.md#explicit-legacy-kani-execution)
describes the compatibility and trust constraints for this command.

To install and run an immutable, reviewed Kani snapshot instead of the legacy
release, use the opt-in snapshot commands:

```bash
prover-tools kani snapshot install --asset-dir dist/kani-snapshot
prover-tools kani snapshot check
prover-tools kani run --snapshot-pin tools/kani/snapshot.toml -- --harness bounded_push
```

The [users' guide](docs/users-guide.md#kani-snapshot-commands) describes the
reviewed pin, manifest and attestation checks these commands perform.

### Supervised harness execution

List the resolved per-harness inventory as JSON, then run every selected proof
in its own invocation under supervision. Replace `<your-package>` with a
package name from the repository under test:

```bash
prover-tools kani harnesses list --repo-root . --package <your-package>
prover-tools kani harnesses run --repo-root . --package <your-package> \
  --installation "$HOME/.kani/kani-0.67.0" --cwd .
```

Each harness runs sequentially in its own process group. The defaults are a
1,200-second budget per harness, 5-second resource sampling, a 15-second
heartbeat, and a 1,024 MiB host available-memory watchdog floor, which
`--no-watchdog` disables. A run continues past individual failures: it exits
zero only when every selected harness passes, one for any other completed run,
and `128 + signal` after finalizing its report when a signal interrupts it.
Live human records go to standard output, and `--human`, `--jsonl`, and
`--report` select file destinations.

The [supervised execution reference](docs/kani-supervised-execution.md)
documents the inventory and evidence schemas, the adapter contract, and the
discovery rules.

### Verus proofs

Verus reads two pins: `tools/verus/VERSION`, and `tools/verus/SHA256SUMS`,
which records the digest of the matching release archive beside its file name in
`sha256sum` format. Verus publishes archives without checksums, so after
downloading the archive for the pinned version from the
[Verus releases](https://github.com/verus-lang/verus/releases) page, record its
digest:

```bash
mkdir -p tools/verus && echo 0.2026.09.06.8dea4a2 > tools/verus/VERSION

# Download verus-<version>-x86-linux.zip from the Verus releases page, then
# record its digest under the archive name the installer expects.
sha256sum verus-0.2026.09.06.8dea4a2-x86-linux.zip > tools/verus/SHA256SUMS
```

With both pins in place, install Verus, then verify a proof file from your
repository:

```bash
prover-tools verus install
prover-tools verus run --proof-file verus/my_proof.rs
```

Verus needs a Z3 solver of its own. Install the pinned release and point
`VERUS_Z3_PATH` at it:

```bash
prover-tools z3 install
export VERUS_Z3_PATH=".cache/z3/4.16.0/z3"
```

`--proof-file` may be repeated when a repository holds several proof files.
Each file is verified in the order given, in its own Verus invocation, because
the verifier rejects more than one input filename at a time. A run stops at the
first failure and reports that file together with the files already proved.

The `--proof-file` flag is optional and defaults to
`verus/edge_harvest_proofs.rs`, a compatibility path inherited from the
original shell scripts. When the default Verus binary is missing, `verus run`
installs it first, and it installs the required Rust toolchain with `rustup` if
`verus --version` reports that one is needed. Verifier output is streamed to
standard output, and a failed proof exits with the verifier's own status.

______________________________________________________________________

## Features

- A small noun/verb surface: `kani install`, `kani check-version`, `kani exec`,
  `verus install`, `verus run`, and `z3 install`.
- `--repo-root PATH` on commands that resolve repository pins, defaulting to
  the current directory. `kani exec` instead requires explicit `--installation`
  and `--cwd` paths.
- Supervised Kani harness runs with an inspectable per-harness inventory, live
  human and JSONL evidence, and a host-memory watchdog.
- `INPUT_`-prefixed environment variables for GitHub Actions-style wrappers.
- Legacy `KANI`, `VERUS_TARGET`, `VERUS_INSTALL_DIR`, `VERUS_BIN`, and
  `VERUS_PROOF_FILE` variables honoured for compatibility.
- Bounded downloads: a transfer deadline, redirect cap, per-asset byte ceiling,
  and streamed byte counting stop a stalled or oversized response.
- No shell strings: user-supplied command text is parsed into an argument
  vector and executed directly.

______________________________________________________________________

## Learn more

- [Users' guide](docs/users-guide.md) — every command, option, and environment
  variable.
- [0.2.0 migration guide](docs/rust-prover-tools-v0-2-0-migration-guide.md) —
  upgrading `kani exec` callers to overridable Cargo profile backends.
- [0.3.0 migration guide](docs/rust-prover-tools-v0-3-0-migration-guide.md) —
  the additive `kani analyse-log`, `verus analyse-log` and `audit trust`
  commands and the opt-in Python systemd scope library.
- [CLI design](docs/prover-tools-cli-design.md) — architecture, command
  construction, and test strategy.
- [Systemd scopes RFC](docs/rfcs/rfc-0001-systemd-scopes-for-kani-and-verus.md)
  — proposed execution controls, lifecycle evidence, and cleanup for Kani and
  Verus proof runs.
- [Developers' guide](docs/developers-guide.md) — adding prover workflows and
  writing command tests.
- [Repository layout](docs/repository-layout.md) — where source, tests,
  fixtures, and plans live, and which module owns each boundary.
- [0.2.0 migration guide](docs/v0-2-0-migration-guide.md) — repeatable
  `--proof-file`, the single-file environment bindings, partial-run reporting,
  and the `VerusRunOptions.proof_files` API change.
- [Cuprum users' guide](docs/cuprum-users-guide.md) and
  [Cuprum 0.2.0 migration guide](docs/cuprum-v0-2-0-migration-guide.md) —
  vendored copies of the command-execution library's documentation at the
  pinned release.

______________________________________________________________________

## Licence

ISC — see [LICENSE](LICENSE) for details.

______________________________________________________________________

## Contributing

Contributions are welcome. Read [AGENTS.md](AGENTS.md) for the coding, testing,
and documentation conventions, then run `make all` before opening a pull
request.
