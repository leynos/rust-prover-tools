# rust-prover-tools 0.2.0 migration guide

This guide describes the change an existing `kani exec` user needs to know
about in rust-prover-tools 0.2.0. The change is additive for most callers:
repositories whose Cargo configuration selects a development codegen backend
now run instead of being refused. Callers that never selected one need no edit.
Readers new to the tool should start with the
[users' guide](users-guide.md#explicit-legacy-kani-execution) instead.

## What changed

Before 0.2.0, `kani exec` refused a repository whenever it found a
`codegen-backend` key in Cargo configuration or an ancestor workspace manifest.
The refusal was cautious but too broad: a repository that selects Cranelift for
its own development builds has no effect on the selected Kani release, because
Cargo lets an environment variable shadow the profile table.

In 0.2.0, `kani exec` classifies the key by its position. A string
`profile.<name>.codegen-backend` selection is accepted, then pinned to LLVM in
the child environment only:

<!-- tested-example: migration-codegen-backend-override -->
```plaintext
CARGO_PROFILE_<NAME>_CODEGEN_BACKEND=llvm
```

Cargo gives that variable precedence over both configuration files and manifest
profiles, so the selected release keeps compiling with its own backend. The
caller's environment is unchanged, and the override does not outlive the
command.

The boolean `[unstable] codegen-backend = true` flag is also accepted. It
unlocks the profile option and selects no profile, so it needs no override.

## Accepted configuration

A repository that selects a development backend in `.cargo/config.toml` is
accepted as written:

<!-- tested-example: migration-accepted-cargo-config -->
```toml
[unstable]
codegen-backend = true

[profile.dev]
codegen-backend = "cranelift"
```

The same selection in an ancestor workspace `Cargo.toml` profile is accepted.
Profile names may contain only ASCII letters, digits, `-`, and `_`. Cargo
uppercases a name and maps `-` to `_`, so `release-lto` and `release_lto` share
`CARGO_PROFILE_RELEASE_LTO_CODEGEN_BACKEND`; both are pinned to LLVM.

## Configurations that remain refused

Two positions stay refused because the child environment cannot prove it
shadows them:

- A package-scoped `profile.<name>.package.<package>` override. Cargo resolves
  it above the profile variable, so the repository would still choose the
  backend.
- A name outside `[A-Za-z0-9_-]+`, whose environment spelling is not defined.

An unresolved `include` in Cargo configuration is still refused because it
hides inputs from validation. These refusals are unchanged from 0.1.0 and fail
before execution with a message naming the file and the key.

## Verifying the upgrade

Run the repository's proof once through the public command, from the proof
package rather than through `--manifest-path`:

<!-- tested-example: migration-verify-kani-exec -->
```bash
prover-tools kani exec --installation "$HOME/.kani/kani-0.67.0" \
  --cwd "$PWD" --extra-arg=list
```

A successful run means the selected release compiled with its own backend. The
opt-in measurement module explains how to confirm that mechanism directly
against the bundled Cargo; see the
[developers' guide](developers-guide.md#legacy-kani-release-boundary).

## Binary installer changes

`kani install` now installs the pinned prebuilt release by default. It runs on
Linux x86_64, verifies both archives against their pinned SHA-256 digests, and
extracts only `cargo-kani` and `kani` before running `cargo kani setup`. Use
`--compile` to keep the previous source build, or set `INPUT_KANI_COMPILE` for
the same effect; `--no-compile` forces the prebuilt route when the variable is
set. A version without a pinned prebuilt manifest is refused with a message
that names `--compile`.

The new `prover-tools z3 install` command downloads the pinned Z3 release used
by Verus, verifies its digest, extracts only `bin/z3`, and records a marker
binding the version to the extracted binary's SHA-256 so later runs rehash the
solver before reusing it. `--install-dir` and `--cache-dir` select the binary
and archive locations; `Z3_INSTALL_DIR`, `Z3_CACHE_DIR`, and their
`INPUT_`-prefixed forms provide the same bindings.

Every archive now goes through the shared bounded HTTPS downloader. It accepts
only `https`, follows a capped number of re-validated redirects, rejects an
oversized `Content-Length` before reading, counts streamed bytes against a
per-asset ceiling, and applies one monotonic deadline. It connects directly and
does not read proxy environment variables such as `HTTPS_PROXY`, which differs
from the external `curl` command the Verus installer used previously.

## Snapshot installation and execution (opt-in)

0.2.0 also adds an opt-in snapshot consumer path. It does not change the
defaults of any existing command, so existing Kani users need not migrate.
Adopt it only when a repository wants a reviewed, immutable Kani build rather
than the pinned legacy release:

<!-- tested-example: migration-snapshot-consumer -->
```bash
prover-tools kani snapshot install
prover-tools kani snapshot check
prover-tools kani run --snapshot-pin tools/kani/snapshot.toml -- --harness bounded_push
```

`snapshot install` downloads the release the reviewed pin names, verifies the
reviewed pin, the manifest bytes, the attestation bundle and every payload
digest, and only then runs the packaged launcher's `setup`. Add
`--asset-dir dist/kani-snapshot` to install from a local directory instead,
which suits offline reproduction. `snapshot check` revalidates the active
generation without running setup, and `kani run` executes the validated
identity. The commands never fall back to the legacy release installer or a
source build. The [users' guide](users-guide.md#kani-snapshot-commands)
documents the pin, manifest and attestation requirements.

No action is needed for existing `kani exec` callers. Repositories that relied
on the old `cargo install` route only for `kani install` should either accept
the pinned prebuilt release or add `--compile` to keep building from source.

## Supervised harness execution (opt-in)

0.2.0 adds a supervised route that runs one exact Kani invocation per harness
and records per-harness identity, progress, resource and termination evidence.
Like the snapshot commands it is additive: no existing `kani exec` or
`kani snapshot` invocation changes behaviour, and no existing caller needs an
edit.

<!-- tested-example: migration-supervised-harnesses -->
```bash
prover-tools kani harnesses list --repo-root . --package example-package
prover-tools kani harnesses run --repo-root . --package example-package \
  --installation "$HOME/.kani/kani-0.67.0" --cwd .
```

`example-package` in both commands is a placeholder. Replace it with a package
the target workspace declares: a workspace without that package fails during
discovery, so neither command can succeed as written.

`kani harnesses list` prints the resolved, package-qualified inventory as
strict version-1 JSON. `kani harnesses run` executes one exact invocation per
selected harness in an owned process group, with live human evidence on
standard output, resource sampling, a per-harness timeout, an optional
host-memory watchdog, and a versioned report. JSONL evidence and the report
file are disabled by default: pass `--jsonl PATH` and `--report PATH` to write
them. The route accepts a qualified 0.67.0 release or a reviewed snapshot that
is also Kani 0.67.0; 0.68.0 snapshots are unsupported because their grammar is
not registered. The
[users' guide](users-guide.md#supervised-kani-harness-execution) documents the
options, defaults, outcome vocabulary and exit statuses, and
[Kani supervised harness execution](kani-supervised-execution.md) gives the
schemas and measurement limits.

No existing command changes: `kani install`, `kani check-version`, `kani exec`,
`kani snapshot`, `kani run`, and the Verus and Z3 commands keep their defaults
and their environment bindings.
