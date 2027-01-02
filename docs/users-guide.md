# rust-prover-tools Users' Guide

## Prover tools CLI

The `prover-tools` command provides one noun/verb interface for the Kani and
Verus workflows that were previously handled by repository shell scripts.

<!-- tested-example: prover-tools-commands -->
```bash
prover-tools kani install
prover-tools kani check-version
prover-tools kani harnesses list --repo-root . --package cuprum-native-io
prover-tools kani harnesses run --repo-root . --package cuprum-native-io \
  --installation "$HOME/.kani/kani-0.67.0" --cwd .
prover-tools verus install
prover-tools z3 install
prover-tools verus run --proof-file verus/edge_harvest_proofs.rs
```

`kani install`, `kani check-version`, `verus install`, `verus run`, and
`z3 install` accept `--repo-root PATH`, which defaults to the current working
directory. `kani exec` requires `--installation` and `--cwd`. The additive
`kani analyse-log`, `verus analyse-log` and `audit trust` commands are
introduced in the
[0.3.0 migration guide](rust-prover-tools-v0-3-0-migration-guide.md).

### Kani commands

`prover-tools kani install` reads `tools/kani/VERSION` below the repository
root and validates that it uses `MAJOR.MINOR.PATCH` format. By default it
installs a qualified prebuilt release on a host whose target has a complete
registry entry: Linux and macOS on x86_64 or aarch64. The qualified versions
are Kani 0.67.0 and 0.68.0. On Linux x86_64:

1. Select the `(version, target)` release record and download its
   frontend archive and matching Kani native bundle, verifying both pinned
   SHA-256 digests. The 0.67.0 Linux x86_64 frontend comes from this
   repository's immutable `kani-frontend-0.67.0-r1` release and needs glibc
   2.39 or newer (Ubuntu 24.04); the other frontends still come from
   cargo-quickinstall. For the hosted 0.67.0 Linux x86_64 frontend only, the
   installer reads the host's glibc version before it downloads anything and
   stops with an error that names the required and detected versions when the
   host is older, uses musl, or has a C library it cannot identify. The other
   releases, including Kani 0.68.0, have no such check. The installer does not
   compile automatically; re-run with `--compile` or use a newer host.
2. Extract only the `cargo-kani` and `kani` executables into
   `$CARGO_HOME/bin` (or `~/.cargo/bin` when `CARGO_HOME` is unset).
3. Run `cargo kani setup --use-local-bundle <bundle>`.
4. Run `cargo kani --version` and require the reported version to match the
   selected release.

The prebuilt route only covers a qualified version on a qualified target. Any
other combination is rejected with a pointer to the compile fallback. Pass
`--compile` to build from source instead, which runs the older sequence:

<!-- tested-example: kani-compile-fallback -->
```bash
cargo install --locked kani-verifier --version <version>
cargo kani setup
cargo kani --version
```

Use `--version TEXT` to provide the version directly. Use `--no-setup` to skip
setup, and `--no-verify` to skip the final version probe. Without
`--no-verify`, both the prebuilt and compile routes parse the reported version
and fail unless it matches the selected release. Use `--install-dir` to place
the extracted binaries elsewhere, and `--cache-dir` to choose where verified
archives are cached (default `.cache/kani` below the repository root). The
`KANI_INSTALL_DIR` and `KANI_CACHE_DIR` environment variables, with
`INPUT_`-prefixed forms, provide the same bindings. The `INPUT_KANI_COMPILE`
environment variable turns on the compile fallback just like `--compile`; pass
`--no-compile` to force the prebuilt route when that variable is set.

A consumer moves `tools/kani/VERSION` and its `rust-prover-tools` pin together:
the pin selects the registry of qualified releases, and the version file
selects one record within it. This release qualifies 0.68.0 but does not move
any consumer pin; every consumer remains on 0.67.0 until that combined change
is made.

`prover-tools kani check-version` reads the expected version, runs the Kani
command with `--version`, and parses the first `MAJOR.MINOR.PATCH` token whose
patch component is not continued by a suffix. A suffix such as `-rc1`, `+build`
or `.1` makes the output fail with `could not parse Kani version`; a
sentence-ending period is accepted. The command fails if the parsed version
differs from the expected version. `kani install` applies the same rule to its
post-install `cargo kani --version` probe unless `--no-verify` is passed.

Useful options are:

- `--version-file PATH`: override the Kani version pin file.
- `--expected-version TEXT`: provide the expected version directly.
- `--kani-command TEXT`: override the command used to query Kani. The value is
  parsed with shell-like quoting rules but is not executed through a shell.

The legacy `KANI` environment variable is still supported for `check-version`.
For example:

<!-- tested-example: kani-check-version-environment -->
```bash
KANI='cargo kani --format=json' prover-tools kani check-version
```

### Explicit legacy Kani execution

`prover-tools kani exec` executes an already installed Kani 0.67.0 or 0.68.0
release on Linux x86_64. It does not install tooling or download assets. The
installation's own `rustc-version` and `rust-toolchain-version` files must both
match exactly one qualified profile; unmatched or mixed metadata is rejected
with the qualified release list. Kani 0.67.0 requires its `nightly-2025-11-21`
toolchain and the LLVM 21.1 runtime; Kani 0.68.0 requires `nightly-2026-08-21`
and the LLVM 23.1 runtime. Both provide the matching toolchain through
`toolchain/`, and that path may be a symlink into rustup's shared toolchain
store. The qualified releases require glibc 2.34 or newer, and the hosted
0.67.0 Linux x86_64 frontend requires glibc 2.39 or newer. Cargo and rustc come
from the selected release's matching toolchain; the command does not require
Cargo to be physically stored inside the Kani archive. Compiler wrappers are
optional: an environment without them queries the selected compilers directly.
When configured, `RUSTC_WRAPPER` and `RUSTC_WORKSPACE_WRAPPER` retain their
exact values in compiler identity queries and execution, as does `RUSTDOC`.
Empty or malformed tool selections and unproved Cargo wrapper fallbacks fail
before a compiler starts. Cargo permits empty wrapper values to disable
wrapping; this command intentionally refuses that selection rather than remove
a configured admission boundary. Absent `RUSTDOC` is supported. Other releases,
platforms, and ABI combinations require separate qualification.

<!-- tested-example: kani-exec-invocation -->
```bash
prover-tools kani exec --installation "$HOME/.kani/kani-0.67.0" \
  --cwd "$PWD" --extra-arg=list
```

Pass each verifier argument literally through a repeated `--extra-arg` option,
using `--extra-arg=--harness=name` for arguments beginning with a dash. The
command preserves the proof working directory, output streams, and child exit
status (a signal becomes shell status `128 + signal`). It retains admission
wrappers and adds the matching runtime path only to the child environment.

Effective encoded compiler flags take precedence over plain flags, including an
explicitly empty encoded value. Development frontend threads, Cranelift, and the
`mold` linker selection are removed; compatible flags remain in order and
warnings are denied. Whitespace-containing encoded atoms cannot pass through
Kani 0.67's literal-space reader and are rejected. Independent profile backends
supplied through `RUSTFLAGS`, a caller-set
`CARGO_PROFILE_<NAME>_CODEGEN_BACKEND` variable, unresolved Cargo configuration
includes, conflicting wrappers, protected routing environment overrides, and
unchecked `--config`, `--profile`, or `--manifest-path` arguments fail before
execution. Run from the proof package instead of selecting another manifest
through an argument.

A repository that selects a development backend in Cargo configuration or a
manifest profile is supported. `kani exec` accepts
`profile.<name>.codegen-backend` for the standard and custom profiles it
discovers, then sets `CARGO_PROFILE_<NAME>_CODEGEN_BACKEND=llvm` in the child
environment only. Cargo gives that variable precedence over both configuration
files and manifests, so the selected release keeps compiling with its own
backend and the caller's environment is unchanged. The boolean
`[unstable] codegen-backend` enable flag selects nothing on its own and is
accepted without an override. Profile names that contain characters other than
ASCII letters, digits, `-` and `_`, and package-scoped
`profile.<name>.package.<package>` overrides that the variable cannot shadow,
are refused before execution.

For an instrumented parent using cargo-llvm-cov's documented
`--no-rustc-wrapper` mode, the SDK child additionally removes the exact bare
`-C instrument-coverage` option and bare `coverage` and `coverage_nightly`
cfgs. Joined and paired spellings are supported. Other codegen options,
parameterized coverage options, custom cfgs and `trybuild_no_target` remain
caller policy. The parent environment is unchanged; compiler admission wrappers
remain configured. A missing paired `--cfg` value is rejected.

This boundary does not prevent a coverage wrapper from adding instrumentation
after flag normalization. Use the documented ambient-flag mode for this
integration; the default cargo-llvm-cov wrapper route is not qualified for a
nested Kani invocation. Removing these child flags does not disable parent
measurement. Coverage report scope and the local ratchet still need validation
when selecting that mode.

This legacy command is separate from the snapshot commands described in
[Kani snapshot commands](#kani-snapshot-commands).

### Kani log analysis

`prover-tools kani analyse-log` reads a captured Kani 0.67.0 verbose transcript
and decides what it proves against a harness manifest. The log supplies what
happened; the manifest supplies what was meant to happen. A printed success
line is never enough on its own: a harness can report success while proving
nothing, and a run can leave a declared harness out entirely.

Capture standard output and standard error separately, then concatenate them in
that order:

<!-- tested-example: kani-log-capture -->
```bash
if prover-tools kani exec --installation "$HOME/.kani/kani-0.67.0" --cwd "$PWD" \
  --extra-arg=--verbose >kani.out 2>kani.err; then
  kani_status=0
else
  kani_status=$?
fi
cat kani.out kani.err >kani.log
# kani_status is the verifier's own status; the analysis reports its own below.
```

Merging the streams with `2>&1` can interleave build chatter inside a report
block. The parser then refuses the log as structurally invalid rather than
guessing where the block ended.

#### Harness manifest

The manifest is a JSON object with exactly `schema_version` and `harnesses`.
Schema version `1` is the only accepted version. Each harness entry has:

- `name` — the harness name exactly as Kani reports it.
- `role` — `claim` or `control`.
- `covers` — the cover descriptions a claim declares; defaults to none.
- `expected_failure` — for a control, the check it must fail. A control has no
  default and must name one.
- `should_panic` — whether a failed claim is the panic Kani was asked to
  expect; defaults to `false`.

<!-- tested-example: kani-log-manifest -->
```json
{
  "schema_version": 1,
  "harnesses": [
    {
      "name": "harnesses::verified",
      "role": "claim",
      "covers": ["the boundary below saturation is reachable"]
    },
    {
      "name": "harnesses::expected_panic",
      "role": "claim",
      "should_panic": true
    },
    {
      "name": "harnesses::seeded_wrapping_mutant",
      "role": "control",
      "expected_failure": "assertion.1"
    }
  ]
}
```

Duplicate keys and duplicate harness names are refused, as are `NaN`,
`Infinity`, unknown keys, an unknown role, an empty harness list, a control
without `expected_failure`, a `should_panic` control, and a `should_panic`
claim that also declares covers. A control's expected failure may name a full
property identifier, the property within the harness, or a check kind. A
failure owned by a called routine must be named by its full identifier or its
kind, because its property name alone also names the control's own property.

#### Reading a log

<!-- tested-example: kani-log-analysis -->
```bash
prover-tools kani analyse-log --log kani.log --manifest harnesses.json
```

Useful options are:

- `--log PATH`: complete captured transcript.
- `--manifest PATH`: harness manifest declaring claims, controls and covers.
- `--harness NAME`: analyse only the named harnesses from the manifest. This
  option may be repeated; without it the whole manifest is analysed.
- `--require-full-profile`: exit with status `2` unless the run covered the
  whole selected manifest with unwinding checks enabled.
- `--format text|json`: output form, defaulting to text.

The analysis reports one outcome, taken from the strongest fact the log
supports. In decreasing precedence:

1. `counterexample` — a claim's own substantive check failed, a check under a
   called routine failed, or Kani reported a failed verdict with no
   attributable failure.
2. `resource-exhausted` — a harness timed out, or an unwinding assertion ran
   out of bound.
3. `unsupported` — Kani could not model a construct the harness reached, or a
   crate-wide pre-flight warning stands beside a harness that remains
   undecided. A certified expected panic explains an unreachable check, so it
   does not turn the warning into this outcome.
4. `undetermined` — a check the solver left undecided anywhere in the call
   tree, or an unreachable check — cover or assertion — this harness owns or
   CBMC printed without an owner.
5. `skipped` — a declared claim never reported a block, or the manifest
   declares no claim at all.
6. `verified` — the manifest declares at least one claim, every declared claim
   ran and nothing disproved it.

A timeout and the unwinding-failure note cannot describe the same block: the
note states that a check failed, and a timeout aborts before any check is
reported. An unwinding failure is a bound, not a counterexample. A
`should_panic` claim is excused only when Kani also reported that the panic
matched, and then only for the checks it counts as a panic: the driver prints
that note only when every failed property is an assertion, so a failure of any
other kind beside it is an independent failure and still a counterexample. A
claim declared to panic is verified only when the note is present; a successful
block without it is reported as `undetermined`, and a block carrying the note
with no failed check is refused as a report the release cannot print. A block
carrying Kani's unwinding-failure note whose failed checks describe no bound is
refused for the same reason: the note says a failure exists, and the block does
not show it. The renderer decides that note from the failed properties'
descriptions, so an assertion-shaped identifier whose description carries the
bound phrase is still refused as a counterexample, while the note stays
explicable. The same holds for the verdict: a `SUCCESSFUL` block with a failed
check and no expected-panic note is refused, and a status subtotal the renderer
would have printed must be present and agree with the checks listed. The
exemption reaches a failed assertion under a called routine, which is the same
panic seen one frame down, and an unreachable check after the panic is
explained the same way rather than reported as undetermined. The run is still
bounded: none of these outcomes proves a property over every execution.

`tool-error` covers a log that cannot be decided from at all: truncated or
otherwise structurally invalid output, two invocations concatenated so a second
banner appears, a release other than 0.67.0, `kani list` inventory output, or a
log that reports a harness the manifest does not declare. It completes the
analysis with exit status `2`; it is not an input error. A log captured with
`--fail-fast` is valid only when the manual summary counts exactly one failing
harness and no successes: the driver stops at the first failure and passes only
that result to its final-summary routine, so an earlier success is a block the
counts omit and a summary naming several failures matches no shape either mode
prints.

Each declared cover is reported as `satisfied` or `unsatisfied`. A cover that
Kani reported unreachable, or did not report at all, is `unsatisfied`. Each
control is reported as one of:

- `rejected-as-intended` — every failed check, including one owned by a called
  routine, matches the expected property.
- `rejected-otherwise` — failed, but not only for the declared reason.
- `accepted` — passed, so it did not demonstrate the claim's guard.
- `not-run` — the log reported no block for it.

The run mode is `full-profile` only when the log reports exactly the selected
manifest's harnesses and unwinding checks are enabled in every block. Kani
disables those checks with `--no-unwinding-assertions` and otherwise relies on
CBMC's default, so a block whose echoed solver command lacks that flag counts
as enabled. A block that echoed no solver command is `focused`, because the log
cannot show what it was asked for; so is a block whose echoed command cannot be
split into arguments, since an unreadable command may still carry the flag.
Anything short of that is `focused`, because something could have been left out.

A run passes only when the outcome is `verified`, every declared cover is
`satisfied`, and every control is `rejected-as-intended`. The text form prints
`outcome:`, `reason:`, `run mode:`, one `cover` line per declared cover and one
`control` line per declared control.

With `--format json` the command writes one object with these keys, in order:

- `schema_version` — the analysis schema version, currently `1`.
- `outcome`, `reason`, `run_mode`, `passed`.
- `covers` — objects with `harness`, `cover` and `status`.
- `controls` — objects with `harness` and `status`.

Exit statuses are:

- `0` — the analysis passed and any full-profile requirement holds.
- `1` — a log or manifest could not be read, is not valid UTF-8, or the
  manifest is invalid.
- `2` — the analysis completed but did not pass, including `tool-error`.

Only Kani 0.67.0 transcripts are supported today. Kani 0.68.0 snapshot logs are
not valid analysis input. `kani exec` can run 0.68.0, but a consumer that
relies on `kani analyse-log` must remain on 0.67.0 until a 0.68.0 corpus is
captured and reviewed.

A redirect of a `kani run` invocation is valid input: the command mirrors both
streams live, so redirecting them captures the whole run. The 64 KiB tail that
`kani run` retains for diagnostics is not: it is a truncated view of the run,
so it loses the banner and the start of the report. Redirect to a file when you
want to analyse a run afterwards, or capture a fresh run through `kani exec`. A
complete capture is necessary but not sufficient: the transcript must also come
from a supported release. Redirecting a 0.68.0 snapshot run still produces
input this analysis refuses, because no captured corpus qualifies its grammar.

### Kani snapshot commands

The snapshot commands install, check and run one immutable, reviewed Kani
build. They are independent of the legacy `kani check-version` and `kani exec`
commands and never fall back to a host Kani installation.

A version 1 pin is a TOML document that requires exactly `schema_version`,
`repository`, `tag`, `upstream_commit`, `builder_commit`, `target` and
`manifest_sha256`. The only supported target is `x86_64-unknown-linux-gnu`.
Unknown keys, wrong types, duplicate keys, unsupported schema versions and
malformed identities fail closed. See
[D1: Explicit selection and immutable identity](kani-snapshot-distribution-design.md#d1-explicit-selection-and-immutable-identity)
for the tag grammar and field constraints.

`prover-tools kani snapshot install` materializes the identity named by
`tools/kani/snapshot.toml`:

<!-- tested-example: kani-snapshot-install -->
```sh
prover-tools kani snapshot install
```

Add `--asset-dir dist/kani-snapshot` to copy the same files from a local
directory instead of downloading the release.

Installation requires the prebuilt GitHub CLI (`gh`) on the caller's `PATH`;
the installer runs `gh attestation verify` and bundles no verifier of its own. A
`PATH` entry under a directory another user can write can replace `gh`, so run
the command with a `PATH` whose entries you trust.

Installation downloads the release the reviewed pin names: `manifest.json` is
authenticated against the pin's digest, and every payload and evidence file is
authenticated against what that manifest records. Add `--asset-dir` to install
from a local directory instead, which is useful for offline reproduction and
for reviewing a release before it is published. The directory must contain
`manifest.json`, `manifest.sigstore.jsonl`, `SHA256SUMS` and every asset the
manifest names. The installer checks, in order, that the manifest bytes match
the reviewed pin digest, that the pin binds to the manifest, that the checksums
agree, that `gh attestation verify` accepts the bundle under the repository
policy, and that every payload matches its recorded size and digest. It then
compares the backend archive's members with `inventory.json` and runs the
packaged launcher's `setup --use-local-bundle` with generation-private
`KANI_HOME`, `RUSTUP_HOME` and `CARGO_HOME`. Only after the installed
`rustc -vV` and `kani-compiler --version` match the manifest does the command
record the active generation. The same check that `snapshot check` performs
runs first: every runtime file the launcher needs must be present and
executable, `pyroot` must be a real directory whose links resolve inside that
directory and whose members exactly match the record written after setup, and
the recorded toolchain's shared libraries must live inside the private rustup
home with no unrecorded library beside them. The rustup home itself must also
resolve inside the generation. When an existing generation is reused, the
backend archive is rehashed rather than trusted by size, so an equal-size edit
is still refused. The compiler probes load the verified toolchain's `lib`
directory first, so an inherited `LD_LIBRARY_PATH` cannot shadow it.

`prover-tools kani snapshot check` revalidates the active generation without
running setup:

<!-- tested-example: kani-snapshot-check -->
```sh
prover-tools kani snapshot check
```

The command first validates the installed bytes — the receipt, cached payloads,
installed tree and toolchain files — without starting any process, then runs
the generation's `rustc -vV` and `kani-compiler --version` through the same
admission route a proof uses and compares both with the manifest. Both steps
hold the same shared lock, so the generation whose bytes were validated is the
one whose compiler is proved. The compiler step is a process: if you configure
`RUSTC_WRAPPER`, that wrapper runs and may write to its own caches or build
directory. The byte-validation step never invokes it.

`prover-tools kani run --snapshot-pin PATH -- ARGS...` executes a proof through
the active generation:

<!-- tested-example: kani-snapshot-run -->
```sh
prover-tools kani run --snapshot-pin tools/kani/snapshot.toml -- --harness proof
```

Every argument after `--` is forwarded unchanged, stdout and stderr are
mirrored live to the corresponding streams, and the launcher's exit status
becomes the command's exit status. A long proof therefore reports progress as
it runs rather than only on completion. Because a proof log can be arbitrarily
large, the command retains only the last 64 KiB of each stream for diagnostics
instead of buffering the whole run in memory. `run` revalidates the generation
first, so a changed payload or compiler stops the proof, and then executes
exactly the generation it validated: a concurrent change to the active
activation record cannot redirect the proof to a different build. It refuses
`setup`, `--use-local-bundle`, `--use-local-toolchain` and `-Z lean` because
they would replace the pinned backend.

Install and check default the pin to `tools/kani/snapshot.toml` and the cache to
`.kani-snapshots` below the repository root. Both accept `--pin`,
`--repo-root` and `--cache-dir`; `run` accepts `--snapshot-pin`, `--repo-root`
and `--cache-dir`. `run` also uses the repository root, which defaults to the
invocation directory, as the proof working directory.

Repeating an install while a validated generation is active reuses that
generation without reading `--asset-dir` again. A failed installation leaves
the previous generation and the active activation record unchanged; a new
generation is activated only after its receipt is durable, its compiler has
been observed, and every executable, recorded library, backend inventory member
and Python-root member it needs has been flushed. A cache whose payload
publication did not finish is refused by `check` and `run` until `install`
repairs it; a publication overtaken by a later successful install is not
unfinished, so a marker left behind by an abandoned attempt does not block the
cache. Concurrent installs for one identity serialize on an advisory lock with
a bounded wait (300 seconds) inside an overall 1800-second installation
deadline; the wait is also bounded by the time the installation has left, so a
slow earlier phase cannot push the call past its deadline. Staging, hashing,
extraction, tree validation, setup and the compiler probes all run within that
budget; the probes share the remaining time and refresh it before each command,
and expiry terminates the whole process group. A stalled setup therefore cannot
outlive the deadline or keep another installer waiting. A corrupt active
generation is repaired by installing a new generation, and the old directory is
preserved.

Checking and running never repair a generation. If `check` or `run` reports a
missing, changed or drifted snapshot, run `prover-tools kani snapshot install`
again with the verified assets.

Snapshot commands intentionally ignore the generic `INPUT_*` action bindings,
so a workflow input cannot silently redirect a reviewed pin or cache. Proof
execution is not a sandbox: the selected Kani build and the proof workspace
must still be trusted.

Cargo configuration discovery requires a non-empty `CARGO_HOME` or `HOME`. The
command uses the invoking environment and fails rather than guessing a home
directory when both are absent. Treat the selected SDK and proof workspace as
trusted; keep their files and Cargo configuration unchanged until this command
and its nested Cargo children finish. Cargo still runs build scripts and
procedural macros with the caller's permissions, so this compatibility route is
not a sandbox for untrusted projects.

Before execution, `snapshot run` validates the proof's Cargo configuration
discovered from the proof working directory and its ancestors, plus the
generation's private Cargo home. A malformed tool selection, an unresolved
include, an ambiguous configuration pair, a conflicting wrapper, a protected
routing override, or an unreadable configuration fails before execution.
Correct or remove the offending `.cargo/config.toml` or manifest profile and
run from the proof package. The
[Explicit legacy Kani execution](#explicit-legacy-kani-execution) section gives
the detailed rules.

### Snapshot maintenance workflow

`.github/workflows/kani-monthly.yml` builds, attests, validates and publishes
one immutable Kani snapshot. Scheduled runs are disabled unless the repository
variable `KANI_SNAPSHOTS_ENABLED` is set to `true`; any other value, including
an unset variable, makes the run report that it is disabled and finish without
building anything.

A manual dispatch takes three inputs:

| Input             | Meaning                                                                                                                      |
| ----------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `upstream_commit` | Full 40-hex upstream commit to build. It must be the commit the pinned recipe names; another commit is refused at plan time. |
| `publication_id`  | The immutable tag to publish, in the form `kani-snapshot-YYYY-MM-<12 hex>-rN`.                                               |
| `publish`         | Whether to create the release after validation. Defaults to `false`.                                                         |

A dispatch always creates a build attestation with OpenID Connect, even when
`publish` is `false` and no release is created. A non-publishing dispatch
therefore still exercises signing and validation without making anything
public. Published snapshot assets are immutable: correcting a published
snapshot means choosing a new publication identity, never replacing or moving
existing bytes. An interrupted draft is resumed only by the same run and
attempt. Identity allocation reads the published tags alone, because GitHub
lists drafts only to a token that may push, so a draft left by an earlier
attempt is not counted when the next run numbers its identity. Publication
re-reads the tag with the write token and refuses a draft that records another
run or attempt, naming that disagreement instead of adopting it; remove the
stale draft, or choose a new publication identity, before retrying. A record
left by a failed upload that holds no bytes is removed and the file is uploaded
again, but only after any asset already in the draft whose digest GitHub did
not report has been downloaded and checked, so a draft that turns out to hold
conflicting bytes is never edited. Publication re-reads the draft once that
download finishes, uploads again anything that disappeared while it ran, and
refuses a draft that was meanwhile retargeted or rewritten to record another
attempt, so a release is not made public from a reading that went out of date
while it was being checked. The same confirming read follows every download
that authorizes a step, including the verification of an already published
release, and a verdict reached across a change is discarded rather than reused.

This guarantee covers changes the confirming read observes. A change made after
that read but before the update that makes the draft public can still become
public, because GitHub's release update has no conditional form that would
reject it. The read taken after the write reports such a divergence, but only
after it has happened. Changed inputs, conflicting bytes, or a release that
moved under the check require a new identity.

To dispatch a non-publishing run from a checkout:

<!-- tested-example: kani-snapshot-smoke -->
```sh
make kani-snapshot-smoke \
  KANI_SNAPSHOT_UPSTREAM_COMMIT=<full upstream commit> \
  KANI_SNAPSHOT_PUBLICATION_ID=kani-snapshot-2026-12-<12 hex>-r1
```

The target is opt-in and never part of `all`, because it builds on a hosted
runner and creates an attestation. The tag's 12-hex field is the first 12
characters of the upstream commit, not a free label. The target refuses a tag
that carries another prefix before it reaches `gh`, because the producer can
only refuse it after a hosted run has started.

A produced release is verified through the same public commands a consumer
uses. Download the release artefact from the run, build a wheel, and run the
opt-in verification target:

<!-- tested-example: kani-snapshot-verify -->
```sh
rustup toolchain install 1.93.0
KANI_SNAPSHOT_ASSET_DIR="$HOME/kani-validation/release" \
KANI_SNAPSHOT_WHEEL="$HOME/kani-validation/dist/rust_prover_tools-0.1.0-py3-none-any.whl" \
KANI_SNAPSHOT_RUSTC_1_93="$(rustup which --toolchain 1.93.0 rustc)" \
make kani-snapshot-verify
```

The target installs the wheel into a throwaway virtual environment and runs
only the opt-in integration module. Verification requires a cold install that
names the pinned tag and the effective compiler, the compiler at or above Rust
1.94, the named positive harnesses verifying, a deliberately false harness
failing verification rather than compilation, the compiler-floor harness
verifying, the Rust 1.93 control rejecting `array_windows` with `E0658`, a warm
repeat reusing the generation, and a corrupted payload and a changed identity
refused before execution. When `strace` is available it also requires a clean
setup trace with no `cargo`, code-generating `rustc`, compiler, linker or build
driver. See the [operations runbook](kani-snapshot-operations.md) for the full
procedure, prerequisites and troubleshooting.

Ordinary Python releases are unaffected by the snapshot schedule. Pushing a
`v*.*.*` tag creates a draft release, uploads the wheel, verifies that the
release serves exactly the expected bytes, and publishes the release only
afterwards. A rerun resumes an existing draft. A rerun against a published
release is a no-op when the served assets match the expected wheel set and
bytes. A published release whose assets differ is refused as a collision
because its assets can no longer be changed.

### Supervised Kani harness execution

`prover-tools kani harnesses list` prints the resolved inventory as strict
version-1 JSON: every discovered harness, package-qualified, with its target,
source path, line, conditional flag, and registered attributes. `--package` is
repeatable; `--inventory PATH` loads an authoritative inventory and bypasses
discovery; and `--output PATH` writes the JSON to a file instead of standard
output.

`prover-tools kani harnesses run` executes one exact invocation per selected
harness. Select exactly one route: `--installation PATH` with the required
`--cwd PATH`, for a qualified Kani release root, or `--snapshot-pin PATH` with
an optional `--cache-dir PATH`, for a reviewed snapshot. The snapshot route
accepts only a snapshot that reports Kani 0.67.0, the single registered
grammar; the current snapshot recipe builds 0.68.0, whose banner the supervised
run refuses until a 0.68.0 grammar is registered. Every harness runs as its own
`--package PACKAGE --harness NAME --exact` invocation in an owned process
group. A failed, timed-out, or watchdog-stopped harness does not prevent later
harnesses from running. The command exits zero only for a complete passing run,
one for any other completed run or expected error, and `128 + signal` when a
signal interrupted the run. An execution-phase interruption still finalizes the
report; preparation ends immediately because no supervised child exists yet.

The defaults below are policy, and every one is configurable:

| Option                        | Default                               |
| ----------------------------- | ------------------------------------- |
| `--timeout-seconds N`         | 1,200 seconds per harness             |
| `--sample-interval-seconds N` | 5-second resource sampling            |
| `--heartbeat-seconds N`       | 15-second heartbeat                   |
| `--watchdog-mib N`            | 1,024 MiB host available-memory floor |
| `--no-watchdog`               | Disable the memory watchdog           |
| `--human PATH`                | Standard output                       |
| `--jsonl PATH`                | No JSONL evidence                     |
| `--report PATH`               | No final report                       |

_Table 1: Supervised harness defaults._

Live human records are flushed per line to standard output, or to
`--human PATH`. Versioned JSONL evidence is written to `--jsonl PATH`, and the
final JSON report is written atomically to `--report PATH`. When JSONL evidence
is enabled, each harness result carries a diagnostic reference to the byte
offset where its records begin; with the default disabled JSONL sink, the
reference is absent.

Every harness result has one status: `passed`, `failed`, `no-match`,
`multiple-match`, `timed-out`, `memory-exhausted`, `interrupted`,
`exit-nonzero`, `error`, or `not-run`. A watchdog stop is a policy
intervention, not evidence that the kernel killed the process for memory.

The measurements are sampled, with deliberate limits: a peak is the largest
periodic sample, so a spike between samples can be missed; summed resident set
size (RSS) counts a shared page once per process, so it is an upper bound on
unique resident memory; samples bracket the whole invocation and therefore
include compilation; and cgroup values belong to the supervisor's cgroup, which
is normally shared with the rest of the job, so they are not exclusive
per-harness peaks.

The CLI installs SIGINT and SIGTERM handlers only for the duration of the
execution phase and restores the previous handlers afterwards. Discovery and
route qualification run before those handlers exist, so a signal during
preparation ends the run immediately instead of being recorded for a phase that
has not started. The library installs no handlers, so an embedding application
keeps its own signal policy; `qualify_harnesses` (also exported as
`prepare_harnesses`) and `execute_harnesses` expose the same phase boundary to
that application.

`--extra-arg` is repeatable and passes proof-affecting verifier arguments
verbatim, such as `--unwind` or `-Z`. An argument that would override selection
or output is refused, including `--harness`, `--exact`, `--tests`, `--package`,
`--output-format`, `--output-into-files`, `--quiet`, `--workspace`, `--jobs`,
and their short spellings `-q`, `-j`, and `-p`, whether written as a separate
value, a joined value, or a short option, on either side of `--`.

A harness that lives in an integration-test target is run only when its package
declares exactly one such target. Kani 0.67.0 has no flag that selects a single
test target: its `--tests` option also builds the library and every binary, so
a harness name alone cannot attribute a record to one test target. With two or
more test targets the run refuses the selection rather than risk crediting a
same-named proof to the wrong one. Lib and bin harnesses are unaffected.

See [Kani supervised harness execution](kani-supervised-execution.md) for the
inventory, JSONL, and report schemas, the adapter contract, and the discovery
rules.

### Verus commands

`prover-tools verus install` reads `tools/verus/VERSION` and
`tools/verus/SHA256SUMS`, downloads the matching Verus release archive,
verifies its SHA-256 checksum, extracts it, and normalizes the installation
directory to `<install-dir>/verus`.

Useful options are:

- `--version-file PATH`: override the Verus version pin file.
- `--checksum-file PATH`: override the Verus checksum file.
- `--target TEXT`: select the release target. The default is `x86-linux`.
- `--install-dir PATH`: select the installation directory. The default is
  `.verus/<version>` below the repository root.
- `--base-url URL`: override the Verus release download base URL.

The installer downloads the archive through the shared bounded HTTPS
downloader. It accepts only `https` URLs, applies a redirect cap, a 15-second
connect timeout, a 300-second total transfer deadline, and the 2 GiB archive
ceiling described under [download safeguards](#download-safeguards). The
archive is stored under a fixed local name, so a version or target pin cannot
select a path outside the temporary download directory, and the version and
target are restricted to a single safe path component.

`prover-tools verus run` resolves a Verus binary, checks the toolchain reported
by `verus --version`, optionally installs that Rust toolchain with `rustup`,
and then runs Verus against each requested proof file. Verus output is streamed
to standard output.

Streaming continues when the reader goes away. Piping into `head`, quitting a
pager, or an interrupted CI log collector closes the receiving end; the run
then stops displaying output, still captures everything Verus wrote, and the
command result carries Verus's own exit status rather than a broken-pipe
failure.

The process exit status survives that reader going away too. Python normally
replaces the requested status with 120 when it cannot flush its own standard
output at shutdown. That 120 is still a failure, but it is the same failure for
every run, so anyone reading the status through a pipe cannot tell a passing
proof from a failing one. `prover-tools` guards that flush, so the
`prover-tools` process itself still exits with Verus's status: `0` when the
proof passed, and the prover's own non-zero status when it failed. The guard
covers standard error as well, so redirecting both streams into one closed pipe
(`2>&1 | head -n 5`) reports the prover's status too.

A shell pipeline normally reports the status of its last command, not the
prover's, so `prover-tools verus run ... | head -n 5` succeeds even when the
proof fails. With `set -o pipefail`, the pipeline reports the rightmost failing
stage instead, which is the prover's status only when no later stage fails. To
read the prover's status from a pipeline that closes early, inspect the first
stage explicitly:

<!-- tested-example: verus-pipefail-status -->
```bash
# Read PIPESTATUS in each branch so `set -e` cannot skip the capture.
if prover-tools verus run --proof-file proofs/example.rs \
  | tee verus.log | head -n 5; then
  prover_status=${PIPESTATUS[0]}
else
  prover_status=${PIPESTATUS[0]}
fi
```

`PIPESTATUS[0]` is the prover's status because the prover is still the first
stage, even though the pipeline ends at `head`. `tee`'s log may stop when
`head` does; the run itself continues and keeps its own capture.

`PIPESTATUS` must be read before running any other command, because it is
overwritten by each one. Reading it inside both branches keeps the capture
reachable under `set -e`: commands in an `if` condition are exempt from
`errexit`. It is a Bash feature; `zsh` spells the same array `pipestatus`, and
its arrays start at index 1, so use the same `prover_status` variable with
`${pipestatus[1]}` there. Avoid the name `status` in `zsh`: it is a read-only
special parameter that aliases `$?`.

Official Verus releases may indent the `Toolchain:` line and append an
`RUSTUP_TOOLCHAIN` override message. `prover-tools verus run` accepts that
output and continues to install or use the reported Rust toolchain.

Useful options are:

- `--proof-file PATH`: proof entry point to verify. This option may be
  repeated, and every named file is verified. When omitted, the command uses
  the compatibility example path `verus/edge_harvest_proofs.rs`.
- `--verus-bin TEXT`: executable, directory, or command name used to locate
  Verus.
- `--install-dir PATH`: installation directory used for the default binary.
- `--target TEXT`: release target used if the command needs to install a
  missing default Verus binary. The default is `x86-linux`.
- `--no-ensure-toolchain`: skip automatic `rustup` toolchain installation.
- `--no-install-missing`: do not run the installer when the default binary is
  missing.
- `--extra-arg TEXT`: append an additional argument to each Verus invocation.
  This option may be repeated.
- `--z3 TEXT`: bind a solver for the run. `pinned` selects the release
  `prover-tools z3 install` writes; any other value is a path or command name.
  The variable is also read from `VERUS_Z3_PATH`, the name the installer asks
  callers to export.

#### Verifying several proof files

Verus accepts only one input filename per invocation, so `prover-tools` runs
the verifier once per `--proof-file` value instead of passing several names at
once. Files are verified in the order given:

<!-- tested-example: verus-multiple-proof-files -->
```bash
prover-tools verus run --repo-root . \
  --proof-file verus/edge_harvest_proofs.rs \
  --proof-file verus/session_core_distance.rs
```

The command stops at the first failing file. The error message names that file
on its `Proof file:` line and lists any files already proved on a separate
`Proved before the failure:` line, so a partial run cannot be mistaken for a
total one. The process exits with the failing file's Verus exit status. Every
named file must exist before the first verifier invocation starts; a missing
path fails the run without proving anything.

The environment binding remains a single-file form: `VERUS_PROOF_FILE` and
`INPUT_PROOF_FILE` each supply one proof file. Repeating `--proof-file` on the
command line overrides the environment value.

Callers upgrading from the single-file release should read the
[0.2.0 migration guide](v0-2-0-migration-guide.md), which also covers the
`VerusRunOptions` API change.

The run command recognizes Verus binaries in these directory layouts:

- `verus`
- `verus/verus`
- `bin/verus`

If an explicit `--verus-bin` value is invalid, the command reports the invalid
override and falls back to the default installed binary. If the default binary
is missing and `--install-missing` is enabled, the command runs the internal
installer before retrying resolution.

The legacy Verus environment variables are still supported:

- `VERUS_TARGET`
- `VERUS_INSTALL_DIR`
- `VERUS_BIN`
- `VERUS_PROOF_FILE`

#### Binding the solver

Two runs that differ only in their Z3 build can disagree, so
`prover-tools verus run` can pin the solver for every invocation:

<!-- tested-example: verus-solver-selection -->
```bash
prover-tools verus run --z3 pinned --proof-file verus/edge_harvest_proofs.rs
```

The selected executable is run once as `<solver> --version`, and the run is
refused unless it reports exactly `Z3 version 4.16.0 - 64 bit`, which is the
release this package pins and the solver the corpus under
`tests/fixtures/verus_logs` was captured with. The command then prints a
`Solver (<source>): <path>` line and exports the path as `VERUS_Z3_PATH` for
each Verus invocation. A `pinned` selection needs `prover-tools z3 install` to
have run first; a different release is reported by name rather than used. When
`--z3` is omitted and `VERUS_Z3_PATH` is unset, Verus finds its own solver as
before.

### Verus log analysis

`prover-tools verus analyse-log` reads one captured Verus transcript and
reports what the run proved, without needing a Verus installation or a proof
directory. A captured run is analysed from the facts Verus printed, so a log
that never reached a verification result is never mistaken for a passing proof.

<!-- tested-example: verus-log-analysis -->
```bash
if prover-tools verus run --proof-file proofs/example.rs >verus.out 2>verus.err; then
  verus_status=0
else
  verus_status=$?
fi
cat verus.out verus.err >verus.log
# verus_status is the verifier's own status; the analysis reports its own below.
prover-tools verus analyse-log --log verus.log
```

Verus writes its `verification results::` summary to standard output and its
diagnostics to standard error, so a capture may show either first. The analysis
reads the same facts from any merge order; keep both streams when capturing,
because a log missing standard error loses every diagnostic and one missing
standard output loses the summary.

The grammar is qualified against named Verus releases, and a transcript does
not state which release printed it. Name the release with `--verus-release`, or
run in a repository whose `tools/verus/VERSION` pin records it. A release
outside the supported set is refused with status `1` before the log is read. If
neither the flag nor a pin supplies one, the log is analysed with the release
unnamed: analysing a transcript needs no Verus installation, so a log copied to
a machine that never installed Verus still reads. The supported releases are
`0.2026.11.02.8bf68ee` and `0.2026.09.06.8dea4a2`; the corpus README under
`tests/fixtures/verus_logs/` records what each capture proves.

The analysis reports one of three outcomes:

- `verified`: the run printed a summary counting no errors.
- `errors`: the run printed a summary counting at least one failing function,
  and each diagnostic is reported with its source position.
- `tool-error`: the run never printed a summary, and the first diagnostic, if
  any, explains why.

Beside the outcome it reports the run mode. `full` means Verus verified the
whole crate. `partial` means the run selected part of it with `--verify-*`,
which the summary itself marks; a partial run can pass while proving less than
the crate.

A log that contradicts itself is refused as a structural error and reported as a
`tool-error`: two summaries, or a clean summary beside a diagnostic that the
summary would have had to count.

Useful options are:

- `--log PATH`: the captured transcript to analyse.
- `--verus-release RELEASE`: the Verus release the log was captured from,
  checked against the supported set. Defaults to the `tools/verus/VERSION` pin
  when one exists.
- `--repo-root PATH`: the directory holding `tools/verus/VERSION`. Defaults to
  the working directory.
- `--expect-failure REGION`: declare a negative control. `REGION` is
  `path`, `path:line` or `path:start-end`, and the analysis passes only when
  the summary counts exactly one failing function and one diagnostic lands
  inside that region. A second failure, located or not, or a second count in
  the summary, means the run broke more than the seeded fault, and a control
  that never failed has not shown that the fault would be caught. Paths are
  compared without touching the filesystem: `.` components match, and on
  Windows either separator matches, but on POSIX a backslash is part of the
  filename. The same host rule decides a `#[path]` value: on Windows a
  backslash separates components, and on POSIX it is part of the name. A `..`
  step is kept as written, so only the same spelling matches; through a
  symbolic link it can name a different file from the path a `..` would
  collapse to.
- `--require-full`: fail unless the run verified the whole crate rather than a
  selection.
- `--format text|json`: choose the readable report or a stable JSON object for
  automation. The JSON form carries `schema_version: 1`.

The command exits `0` when the analysis passed and any full-run requirement
holds, `2` when it completed but did not pass, and `1` when the log could not
be read, the expectation could not be parsed, or the named release is not one
the parser is qualified against.

In the JSON form, `passed` reports the analysis alone. `--require-full` is
applied to the exit status after the payload is written, so a consumer that
requires a full run must also read `run_mode` (or the exit status).

### Trust audit

`prover-tools audit trust` lists the places where a proof asked Kani or Verus
to accept something without proof, so a reviewer can read each one against a
justification. It reads source files, so it needs neither verifier installed.

<!-- tested-example: trust-audit -->
```bash
prover-tools audit trust --repo-root . verus/lib.rs kani/src/lib.rs
```

`PATHS` may name Rust files or crate directories. A directory expands to the
targets Cargo compiles for every crate beneath it: `src/lib.rs`, `src/main.rs`,
the `*.rs` files and `*/main.rs` entries directly under `src/bin`, `tests/`,
`benches/` and `examples/`, and every target the crate's `Cargo.toml` names
explicitly. A file deeper in one of those directories is a module of a target,
not a target itself, so it is read when the target's `mod` declaration reaches
it. The manifest's `autolib`, `autobins`, `autotests`, `autobenches` and
`autoexamples` flags are honoured. A target the manifest names but no file
supplies, and a directory that contributes no target, are refused: an audit
that read nothing, or that silently skipped a target Cargo builds, must not
look clean. Each item is reported as `path:line:column: word`, and the report
ends with the number of files read and the number of trusted items found. A
file that contains no trusted item is still reported in the count: "audited and
clean" is different from "never read".

The audit follows `mod` declarations from the files it is given rather than
listing directories, so dead files nobody compiles are not reported and every
file the crate compiles through the declarations the scan can follow is read. A
file that a macro invocation in another file declares is the documented
exception, stated below. A declaration may use `#[path]`, inline modules, or
nested module directories; each target is resolved as Rust resolves it. A
declaration that resolves to no file, to more than one candidate (`x.rs` beside
`x/mod.rs`), to a file outside the repository root, or to whichever file a
`cfg_attr` selects, is refused: a configuration decides the last of those, so
no single answer describes what the crate compiles, and Rust rejects the
ambiguous pair rather than choosing one. A `#[path]` whose value is not a
literal — a metavariable, for example — is refused as well, because only the
expansion's arguments decide which file it names. A `mod` written as a
`macro_rules!` pattern names no file, because it is a template for source the
macro is given rather than source the crate compiles; a declaration an
expansion emits is followed from the invocation's module directory, which is
where rustc resolves it. A macro invoked from another macro's expansion is
followed through the outer invocation's directory, and an invocation through a
`use` alias (`use crate::make as build; build!();`) is the definition's macro;
an alias may itself be renamed before it is invoked. A module declaration
passed as an argument is refused when the expansion splices its arguments,
because the macro may place it inside an inline module and the scan does not
evaluate the substitution. A `mod` written inside the standard `stringify!` is
text, not a declaration, and names no file; a locally defined, imported or
non-`std`/`core`-qualified macro of that name is not exempt, because it may
compile its argument. A macro no invocation in the file names compiles nothing
there, so its declaration demands no file. An invocation in another file is
outside the audit's per-file scan, and the audit does not claim to follow it. A
macro name defined more than once is refused: Rust permits a later definition
to shadow an earlier one, and the scan cannot tell which one an invocation
expands. The same refusal covers a name that is both a definition and a `use`
alias, because Rust resolves a bare invocation by textual scope first and the
per-file scan does not model where that scope ends. A declaration whose name
comes from a metavariable is refused, because only the invocation's arguments
decide that name, and an expansion that invokes a macro through a metavariable
is refused for the same reason, as is one that reaches a trust item through a
metavariable path such as `$p::assume` or `kani::$f`, binds an import's item or
local name (`use std::$name as load;` or `use std::include as $name;`),
glob-imports through one (`use $p::*;`), or opens an import group through one
(`use $p::{assume as a};`). A repetition-wrapped form such as `$($p)+::assume`
or `kani::$($f)*` is refused too, with every enclosing repetition walked before
the decision. A target reached through a symbolic link is reported as the
physical file it reaches, so a cyclic `#[path]` is scanned once; a `#[path]`
inside that module still resolves from the pathname the compiler loaded. Two
arrivals at one physical file are accepted only when they agree on both the
owner directory and the declaring directory, because a file-scope `#[path]`
resolves against the latter. When a plain crate and a proc-macro crate both
reach one file through `#[path]`, the file and its children are rescanned with
the stronger literal-reading policy. A `macro_rules!` definition spelled inside
a matcher is input, not a second definition.

A `#[path]` is resolved from the directory rustc uses at that position. At file
scope that is the declaring file's own directory; the first inline `#[path]`
inside `src/a.rs` is applied before the deferred `a` component exists, so it
names `src/parts`, not `src/a/parts`. A `#[path]` that leaves the repository is
refused. The proc-macro flag is read from the nearest `Cargo.toml` with
`tomllib`: `[lib] proc-macro = true`, its deprecated `proc_macro` spelling, and
`crate-type = ["proc-macro"]` all make the crate a proc-macro crate. A driver a
manifest names through `[lib] path` takes that manifest's crate kind even when
it sits outside the manifest's directory; when no manifest above the driver
declares the proc-macro kind, every manifest in the repository is asked whether
its `[lib] path` owns the file. A manifest that resolves outside the
repository, cannot be parsed, or renames `kani`, `vstd` or `verus_builtin` as a
dependency (`proof = { package = "kani", … }`) is refused rather than guessed
at: the rename binds the crate without any import the scan can see. That
refusal covers the plain, development, build and platform-specific dependency
tables, and a workspace table a member inherits through
`proof.workspace = true`.

A word counts as trust only in a context that gives it meaning:

- an item reached through a path rooted at the prover's crate — `kani` for
  Kani, `vstd` or `verus_builtin` for Verus — including one the file renamed
  with `use kani as k;` or `extern crate kani as k;`;
- a Verus word inside a `verus!` body — including one reached through a local
  alias such as `use vstd::prelude::{verus as v, *};` — inside a `verifier`,
  `verus_verify` or `verus_spec` attribute, or inside a `cfg_attr` that carries
  one of those;
- any unqualified vocabulary word in a file that imports from `kani`, `vstd` or
  `verus_builtin`;
- a vocabulary word ending a path with two or more qualifier segments, such as
  `exports::k::assume(..)`, because a module the file imports may re-export a
  trust crate under an alias the file never binds; when the word is a name the
  file binds, the item it names is reported instead.

The unqualified-word rule is deliberately wide. A named import such as
`use kani::assume;` makes a later bare `assume(..)` ambiguous, so it is
reported with every other unqualified vocabulary word in that file. An audit
that reports a word wrongly leaves something for the reviewer to dismiss; one
that stays silent hides a request for proof by assumption. A renamed import is
reported under the item it names when the use is bare, is reached through
`self::`, `crate::` or `super::`, or is qualified by a module the same file
declares — `mod m { pub use kani::assume as a; } m::a(..)` reaches the binding
the file shows. A module declared elsewhere is not shown, so its names are left
alone, except that a name imported from the crate root or a parent —
`use crate::k;`, `use crate::{k as kk};`, `use crate::prelude::k as kk;` or
`use super::k;` — is treated as a possible crate alias because the declaration
it names is outside the file; a member imported from a module the file declares
(`use exports::k;`) is treated the same way, since that module may re-export a
trust crate. A module the file declares may itself be renamed (`use m as n;`),
the rename may chain (`use n as q;`), and its alias qualifies a renamed member
just as its name does. A module the file declares may re-export a trust root's
whole surface (`mod m { pub use kani::*; }`); the glob cannot be enumerated, so
a vocabulary word qualified by that module (`m::assume(..)`) is reported. A
wildcard import from the crate root, the current module or a parent
(`use crate::*;`, `use crate::prelude::*;` or `use crate::{prelude::{k, *}};`)
is refused instead: its bindings are not shown, and one of them may be a crate
alias. Every member of a nested crate-root group is read, including a renamed
one (`use crate::prelude::{k as kk, j};`). A member re-exported by a module the
file declares is followed (`use m::a as b;` after the module binds `a`), as is
a crate alias (`use m::k as kk;`). A member a trust-root glob supplies is bound
too, so `use kani::*; use self::assume as a;` reports `a(false)` as `assume`. A
`use<…>` precise-capture bound is not an import. A turbofish call such as
`a::<u32, _>(..)` is a call on the renamed item, not a path through it.

The lexical rules follow the compiler where they decide what is code. An
identifier may carry any Unicode XID continuation, so `mod a·b;` is one name; a
leading shebang is discarded after a leading BOM; a literal's suffix belongs to
the literal, so `"text"include` is not an `include` call, a numeric literal's
suffix is equally opaque, so `1assume` is not an `assume` call, and `b'x'` is
one byte literal rather than an identifier `b`; and a `\u{…}` escape must begin
with a hexadecimal digit, so `\u{_63}` is refused rather than read as `c`.

Source the audit cannot read is refused rather than skipped: comments and
literals that never terminate, and the macros `include!`, `paste!` and
`concat_idents!`, whose expansion it never sees. For a proc-macro crate, whose
literals are read as code, `include_str!`, `include_bytes!` and `concat!` join
them: the crate can decode or join a template and parse it into a token stream
the audit never sees. A macro named inside a `macro_rules!` matcher is input
rather than an invocation, so it is not refused on that account; an import
written in a matcher binds nothing either.

Useful options are:

- `--repo-root PATH` (also `--root`): the directory every reported location is
  relative to, and which bounds the audit. Defaults to the working directory.
- `--prover PROVER`: apply one prover's vocabulary, named `kani` or `verus`.
  This option may be repeated; without it both vocabularies are applied, which
  is the fail-closed default.
- `--procedural-macro` / `--no-procedural-macro`: state whether string
  literals are code. By default the audit reads the nearest `Cargo.toml` above
  each source and scans literals only for a crate that declares
  `[lib] proc-macro = true`, because such a crate can turn a literal into code.
  Either flag overrides the manifest for every source.
- `--format text|json`: choose the readable report or a stable JSON object for
  automation. The JSON form carries `schema_version: 1` and names the selected
  provers.

A relative path is read as repository-relative; an absolute one must already be
beneath the root. An outside spelling that reaches an in-root file only through
a symbolic link is refused, because its child modules would resolve from the
outside directory. The command exits `0` when every source was audited — a
non-empty report is not by itself a failure, because the audit keeps no record
of which requests were justified — and `1` when a source was missing,
unreadable or outside the root.

### Z3 solver commands

Verus uses a Z3 solver that it does not ship in its own archive.
`prover-tools z3 install` downloads the pinned official Z3 release for Linux
x86_64, verifies its SHA-256 digest, extracts only `bin/z3`, and records the
installed version and the extracted binary's SHA-256 in a marker beside the
binary. Every run rehashes `z3` before reusing it, so a modified or replaced
solver is reinstalled rather than trusted. A missing or invalid marker, and a
marker written by an earlier release, also cause one reinstall. A reinstall
uses the digest-verified archive already in the cache when it is present.

<!-- tested-example: z3-install -->
```bash
prover-tools z3 install
export VERUS_Z3_PATH=".cache/z3/4.16.0/z3"
```

Useful options are:

- `--install-dir PATH`: select the directory for the `z3` binary. The default
  is `.cache/z3/<version>` below the repository root.
- `--cache-dir PATH`: select the verified archive cache. The default is
  `.cache/z3` below the repository root.

The `Z3_INSTALL_DIR` and `Z3_CACHE_DIR` environment variables, with
`INPUT_`-prefixed forms, provide the same install and cache bindings.

### Download safeguards

Kani, Z3, and Verus downloads are bounded so a bad or hostile response cannot
exhaust disk space or hang a CI job:

- only `https` URLs are accepted, redirects are re-validated, and the redirect
  count is capped;
- each pinned asset declares a byte ceiling, and a `Content-Length` above that
  ceiling is rejected before the body is read;
- streamed bytes are counted, so a response without a length header is still
  cut off at the ceiling;
- one monotonic deadline covers the request that opens each hop, the header
  parse and every body read. A hop connects explicitly, then re-arms its socket
  with the time connecting left, so the send is not bounded by a budget the
  connection setup has already spent;
- a watchdog shuts the hop's socket down at the deadline, so a blocked send,
  a stalled header parse and a stalled body read all fail at the deadline
  rather than waiting out a socket timeout. A read or end of stream at or after
  the deadline is reported as the deadline, not as a retryable transport fault;
- bytes are written to a pending file that is removed on any failure, and the
  final path appears only after the pinned digest matches.
- downloads connect directly over HTTPS; proxy environment variables such as
  `HTTPS_PROXY` are not read;
- opt-in structured events are available through Python logging at debug level
  for download start, completion, cache hits, verification, and bounded failure
  categories, and for each installer's start, reuse, extraction, setup,
  verification, marker, and completion boundaries. A refused Z3 reuse also
  reports `z3.install.cache_miss` with one bounded reason (`binary_missing`,
  `not_executable`, `marker_missing`, `marker_unusable`, or `digest_mismatch`),
  so the usual reinstall causes are visible. A first install and a reinstall
  whose binary was deleted both report `binary_missing`. The library installs
  no handlers, so output is unchanged unless the application lowers the
  `rust_prover_tools` logger level.

The deadline is not a hard wall-clock bound on everything a download does. A
socket timeout bounds one blocking call rather than a sequence of them, so
these stay outside it:

- DNS resolution, which has no socket timeout at all;
- the per-address connection attempts the standard library makes inside one
  connect call, and the initial TLS handshake, which reuses the same budget, so
  a multi-address host can overrun the deadline by one hop timeout per address;
- local file I/O while the body is written, which the watchdog does not
  supervise;
- digest verification, which follows the transfer and is bounded only by the
  byte ceiling; publication, which has no time bound; and a retry, which is
  bounded by its attempt count and backoff.

### GitHub Actions inputs

Every CLI option can also be provided through an `INPUT_` environment variable
where the command declares a binding. This keeps the command usable from GitHub
Actions-style wrappers. For example:

<!-- tested-example: github-actions-inputs -->
```bash
INPUT_REPO_ROOT="$PWD" INPUT_PROOF_FILE=proof.rs prover-tools verus run
```

Legacy environment variables continue to work for compatibility with existing
automation. Explicit command-line options take precedence over environment
configuration.

## Scoped proof library

The `rust_prover_tools.scopes` library runs one explicit invocation in a
temporary Linux systemd user scope. The caller must select it directly. The
existing Kani and Verus commands still use their current execution path.

<!-- tested-example: scope-run -->
```python
import asyncio
from pathlib import Path
from uuid import uuid4

from rust_prover_tools.scopes import Request, ScopeAttempt, ScopePolicy, run_scoped
from rust_prover_tools.supervision.launch_command import LaunchCommand

Path("target").mkdir(exist_ok=True)
attempt = ScopeAttempt(
    run="verification-2026-12-21",
    ordinal=1,
    command=LaunchCommand(("/usr/bin/verus", "--version")),
    directory=Path("target") / f"scope-{uuid4().hex}",
)
print(attempt.directory / "scope.json", flush=True)
evidence = asyncio.run(
    run_scoped(attempt, ScopePolicy(runtime_us=60_000_000, grace_us=5_000_000))
)
print(evidence.status, evidence.manager, evidence.outcome.primary)
if evidence.stops.request is Request.EVIDENCE:
    print("Evidence collection failed", evidence.errors)
elif evidence.stops.request is Request.CANCEL:
    print("Caller cancelled the attempt")
```

`runtime_us` and `grace_us` are positive microseconds. Optional policy fields
set CPU quota in percent, memory and swap in bytes, task count, I/O weight, and
payload nice level. Omit `nice` to inherit priority. An increase outside the
current priority limit requires `CAP_SYS_NICE`. If preflight or the helper
refuses it, the receipt includes `execution: PriorityDeniedError`. Omit the
setting or choose an allowed priority. The helper must still be able to apply
it before consent. The library refuses unsupported or rejected settings before
it releases the waiting helper. A request never falls back to an uncontained
invocation.

Enable DEBUG on `rust_prover_tools.scopes` to trace launch, consent and
cleanup. The
[event reference](developers-guide.md#shared-systemd-scope-backend) explains
the structured fields.

The attempt directory is private and must not already exist. Its `scope.json`
receipt records the generated unit, ownership token, caller status, manager
result, timing and cleanup. `output.log` contains bounded live lines. The
observer and classifier are optional callbacks. A classifier returns
`Verifier.PASS`, `Verifier.FAIL`, or `None`. The structured `ScopeEvidence`
remains available when setup or settlement fails. Use its `outcome` property
for the decision and `journal_state` to check completeness. A truncated extract
prioritizes recent messages and can include an earlier runtime notice.

Check `evidence.stops.request` to distinguish a reporter stop from caller
cancellation. An output capture or observer failure that triggers a stop records
`Request.EVIDENCE` (`"evidence"` in the receipt). Inspect `evidence.errors`
and the capture destination before retrying. Caller cancellation records
`Request.CANCEL` (`"cancel"`). A close error after the process has already
finished can add a diagnostic without requesting a stop. The first attributed
cause and any verifier failure remain available. The example has no verifier
classifier, so a zero exit status alone cannot produce a passing proof verdict.

If the reporter exits unexpectedly, first confirm that no other process is
writing the receipt. In the launch directory, run
`export SCOPE_RECEIPT='target/scope-EXAMPLE/scope.json'` in the shell,
substituting the path printed before launch. Then run the recovery example from
that shell.

<!-- tested-example: scope-recover -->
```python
import asyncio
import os
from pathlib import Path

from rust_prover_tools.scopes import recover_scope

recovered = asyncio.run(recover_scope(Path(os.environ["SCOPE_RECEIPT"])))
print(recovered.cleaned, recovered.errors)
```

Calling `recover_scope` on a live attempt explicitly cancels the remaining
work. The receipt records `Request.CANCEL` unless an earlier request already
exists. If the original reporter loses evidence before consent, it records
`Request.EVIDENCE` when stopping the waiting helper.

Concurrent recovery calls for one attempt wait up to 30 seconds for an
exclusive directory lock before reading the receipt. If a call raises
`TimeoutError` while waiting, leave the directory intact and retry after the
other recovery finishes. A later journal read that misses an observed kill
keeps the earlier bounded sample. Check `journal_state` for gaps.

Recovery checks the same unit token and invocation before stopping or resetting
a loaded unit. Unknown manager ownership leaves the receipt unresolved. Keep
the entire attempt directory in place. The exclusive `stop.requested` and
`reset.requested` files reserve each dispatch before sending it. Recovery
observes an uncertain request without repeating it, even if a crash happened
between reservation and dispatch. A unit that remains loaded may need manual
investigation.

The backend requires Linux, systemd 254 or later, a reachable user manager and
delegation for requested controllers. The isolated acceptance target
`make test-scope-library` runs real library smoke cases inside the project's
disposable rootless Podman systemd fixture. `make test-scope-retention` checks
reference retention and safe unit reuse in the same boundary. These targets do
not configure the host.

See the [scope backend design](systemd-scope-backend.md) for the receipt and
recovery contract.

## Quality Gates

Generated projects use `make all` as the standard local quality gate. It runs
these targets in order:

- `build`: create the local virtual environment and install development
  dependencies with `uv sync --group dev`.
- `check-fmt`: check Ruff formatting for Python sources and, when Rust is
  enabled, `cargo fmt` for the Rust extension.
- `lint`: run `lint-python` and, when Rust is enabled, `lint-rust`.
- `typecheck`: run `ty check`.
- `test`: run pytest and, when Rust is enabled, Rust tests.

The `lint-python` target runs Ruff followed by a pinned Pylint
(`PYLINT_VERSION`) on uv-managed PyPy 3.12 (`PYLINT_PYTHON`), installed through
`uv tool run`. `syntax-error` stays enabled, so a module that PyPy cannot parse
fails the lint rather than being skipped.

When the Rust extension is enabled, `lint-rust` runs:

- `cargo doc` with warnings denied;
- `cargo clippy` with the generated Clippy configuration; and
- Whitaker with `whitaker --all`.

The generated Makefile installs Whitaker on demand before local Rust linting
when it is not already available.

## Rust Test Behaviour

Rust-enabled projects use `cargo nextest run` when `cargo-nextest` is
available. If `cargo-nextest` is not installed, the generated `test` target
falls back to `cargo test`. Rust documentation tests still run through
`cargo test --doc`.

If cargo is missing from the local environment, generated Rust test targets
fail early with a clear error instead of falling through to an unusable `cargo`
invocation.

## Cleaning Local State

Run `make clean` to remove local build and cache outputs, including `.venv`,
`.uv-cache`, `.uv-tools`, Python cache directories, coverage outputs, and Rust
`target` output when the Rust extension is enabled.
