# Rust prover tools roadmap

This roadmap covers monthly Kani snapshots, supervised Kani harness execution,
systemd-scoped proof execution for Kani and Verus, and downstream adoption of
these capabilities. The snapshot execution plan was approved on 9 November
2026. All entries remain open until their acceptance evidence exists; plan
approval and merging code do not complete them on their own.

The named proof mutation work in phases 3-5 extends the
[CLI design](prover-tools-cli-design.md) with the proposals in [RFC 0002] and
[RFC 0003]. These phases follow GIST: phases carry testable ideas, steps
validate them, and tasks define observable deliverables. They do not promise
dates.

## Status, 19 November 2026

- **Merged:** the EP-M2 and EP-M3 implementations, in #131 (14 November): pin
  and manifest contracts, and isolated snapshot installation, identity checking
  and execution. The installer downloads the release its pin names, with a local
  `--asset-dir` retained as an offline override.
- **Completed (15 November):** EP-M1, the upstream recipe and the demonstrated
  Rust 1.94 compiler floor. The released `kani-0.68.0` tag is pinned, the
  producer recipe and its evidence tests are in place, and the prototype bundle
  built, installed through local setup and verified the floor harness.
- **In review:** EP-M4 (build and publication), in #258. The schedule stays
  disabled, so no snapshot has been published.
- **Not started:** EP-M5 (smoke build and handoff) and the first live
  publication. This project has not published a snapshot.

## 1. Immutable Kani snapshot distribution

Provide opt-in prebuilt Kani snapshots for `x86_64-unknown-linux-gnu`,
preserving the legacy release path. See the
[snapshot design](kani-snapshot-distribution-design.md) and
[execution plan](execplans/kani-monthly-snapshot-distribution.md).

### 1.1. Implement and verify distribution capability

- [x] 1.1.1. Establish the upstream bundle and compatibility recipe. Complete
  EP-M1 with pinned upstream evidence, local-bundle setup, matching launchers,
  runtime/licence inventory, and a demonstrated compiler floor of Rust 1.94.
  Completed 15 November. EP-M1 is recorded in
  [the execution plan](execplans/kani-monthly-snapshot-distribution.md).
- [x] 1.1.2. Define validated pins and authenticated manifests. Requires 1.1.1.
  Complete EP-M2 with schema, selector, digest, and attestation-policy tests.
  Implementation and tests merged in #131; the hold on 1.1.1 was released on 15
  November.
- [x] 1.1.3. Deliver isolated binary installation and execution. Requires 1.1.2.
  Complete EP-M3 with deterministic CLI, HTTP, archive, concurrency, cache,
  identity, and same-semantic-version regression evidence. Implementation
  merged in #131, including the same-reported-version regression test
  (`test_same_reported_version_installs_into_disjoint_generations`); 1.1.1 and
  1.1.2 were completed on 15 November.
- [x] 1.1.4. Deliver guarded build and publication orchestration. Requires
  1.1.3. Complete EP-M4 with tested Python helpers, monthly/manual workflow,
  publication recovery tests, and the necessary Python release lifecycle fix.
  Implementation and tests are in #258. The schedule stays disabled until EP-M5
  records real smoke evidence and EP-O1 grants operational bootstrap.
- [x] 1.1.5. Validate clean proofs and document operational handoff. Requires
  1.1.4. Complete EP-M5 with a non-publishing smoke build, public consumer-path
  installation, named positive/negative harnesses, compiler-floor evidence,
  warm-cache repeat, integrity failures, and passing gates. Mark only completed
  implementation entries done after explicit approval and implementation.
  Implementation is in #267. EP-M5-D's corrected hosted evidence is run
  `45954080278` attempt 1 from `main@85421417`
  (<https://github.com/leynos/rust-prover-tools/actions/runs/45954080278>):
  snapshot identity `kani-snapshot-2026-11-0d2328a93f0e-r2` for upstream
  `0d2328a93f0e0ff66132d6bfa1a7d884877cf862`, manifest
  `c5e2fa595232f0a25e92f4f5ff9ab11f72a374600d713201c3a9e8a41b1b8a8f`, and all
  14 consumer-smoke tests passed through `make kani-snapshot-verify` on 27
  November. Publication stayed off, so that identity names no published tag or
  release; the scheduled run and the first publication remain 1.2.1's work.

### 1.2. Bootstrap live operation separately

- [ ] 1.2.1. Publish and independently verify the first immutable snapshot.
  Requires 1.1.5 and separate operational authorization. Record actual
  settings, run/attempt, immutable pre-release URL, verified provenance, and a
  successful cold install/proof from public assets; enable the schedule only
  afterwards. Assign monitoring and manual missed-run recovery. This entry
  stays open when implementation merges: code completion is not the first
  publication.

## 2. Supervised proof execution

Provide inspectable execution for individual Kani harnesses and Verus proof
files, with live evidence that survives runner loss. For Kani, see the
[supervised execution reference](kani-supervised-execution.md) and
[issue #260](https://github.com/leynos/rust-prover-tools/issues/260).

### 2.1. Upstream per-harness observability and inspectability

- [x] 2.1.1. Deliver inventory, supervision, evidence, and reporting. Complete
  a strict package-qualified inventory with `#[path]` and inline-module
  discovery, one exact invocation per harness in an owned process group, live
  human and JSONL evidence, process-group RSS and host-memory sampling, a
  timeout and host-memory watchdog, typed outcomes and multiset accounting, and
  versioned JSONL and report schemas. Exposed through a typed Python API and
  `kani harnesses list`/`run`. Delivered; the full gate reports 3,745 passed
  and 27 skipped at code head `ac546f7`.
- [ ] 2.1.2. Adopt the capability in Cuprum. Requires 2.1.1. Wire the
  package-specific Make targets, CI matrix split, fault-check dependencies, the
  19-harness inventory, and any proof repairs in
  [cuprum#723](https://github.com/leynos/cuprum/issues/723); do not encode
  Cuprum's layout or inventory here.

### 2.2. Systemd-scoped proof execution for Kani and Verus

Implement the proposed systemd scope capability described in the
[systemd scopes RFC](rfcs/rfc-0001-systemd-scopes-for-kani-and-verus.md). Keep
resource policy caller-configurable and opt-in, with lifecycle evidence and
exact-unit cleanup shared by both prover integrations.

- [ ] 2.2.1. Deliver the shared systemd scope library backend. Requires 2.1.1.
  Provide an opt-in library API for resource controls, unique unit ownership,
  bounded stop and cleanup, routine collection, deferred failure inspection,
  interruption handling, and durable caller, prover, scope, and journal
  evidence. Preserve distinct meanings for verifier verdict, caller status, and
  systemd result. Keep command-line wiring in 2.2.2.
- [ ] 2.2.2. Expose and integrate systemd controls in Kani and Verus commands.
  Requires 2.2.1. Scope each Kani harness and Verus proof-file invocation
  independently. Preserve existing prover selection, per-invocation evidence,
  and result accounting. Document Linux host prerequisites and command
  configuration. Leave hosted acceptance to 2.2.3.
- [ ] 2.2.3. Verify Linux lifecycle behaviour and document downstream adoption.
  Requires 2.2.2. Provide a strict Linux user-manager acceptance lane for
  success, verifier failure, timeout escalation, interruption, OOM or
  resource-limit failure, and concurrent exact-unit cleanup. Demonstrate both
  command routes and document the Netsuke integration boundary. Netsuke's
  production migration and project-specific policy values remain downstream.

## 3. Run a named Kani control from checkout to verdict

Idea: if a single committed Netsuke fault can be rejected for the intended
assertion under the real proof configuration, a shared runner can replace hand
replay without treating build errors as proof evidence.

Start with Kani because its supervised harness execution already exposes
per-target evidence. Preserve the existing fast compile guard while qualifying
the stronger check.

### 3.1. Prove the runner works for a Netsuke harness

Can an end-to-end command distinguish an actual kill from a bad patch, a wrong
assertion, or an incomplete run? The result determines whether Verus can reuse
the same staging and verdict contract. See [RFC 0002] and [RFC 0003].

- [ ] 3.1.1. Deliver the opt-in command for one named Kani control with
  committed inputs, separate temporary trees, and bounded execution.
  - Requires 2.1.1.
  - See [RFC 0002] §§1-3 and [RFC 0003] §§1-2.
  - Success: a clean baseline and exact assertion rejection report a kill;
    invalid input, failed baseline, no harness, timeout, and unexpected
    counterexamples cannot. Test interruption and checkout integrity.
- [ ] 3.1.2. Qualify and document one existing Netsuke patch and harness.
  - Requires 3.1.1.
  - See [RFC 0003] §§1-2 and §4.
  - Success: the actual pinned verifier produces both receipts under the
    consumer warning policy, unwind bounds, and covers. Where needed, add
    transcript fixtures for the exact pin before interpreting its output.

## 4. Run a named Verus control through the same contract

Idea: if mdtablefix's known fence defect fails the declared postcondition
through the same command and report, the abstraction can cover both provers
without pretending their diagnostics mean the same thing.

Use the existing Verus pin, solver selection, and region-aware analyser. Keep
the false-proof self-test independent of the behavioural control.

### 4.1. Confirm the Verus pilot preserves attribution

Can the same command reject an invalid Verus attempt while accepting the
specific contract diagnostic? This determines which logic belongs in the
adapter and which can remain common. See [RFC 0002] and [RFC 0003].

- [ ] 4.1.1. Extend the runner to execute one selected Verus proof file with
  matched verification arguments and solver identity.
  - Requires 3.1.1.
  - See [RFC 0002] §§2-3 and [RFC 0003] §§1 and 3.
  - Success: the adapter rejects zero proofs, missing or ambiguous
    diagnostics, an unrelated error, and a compiler error at the expected
    file. It accepts the declared postcondition at its own source region.
- [ ] 4.1.2. Qualify the mdtablefix fence control and document reuse.
  - Requires 3.1.2 and 4.1.1.
  - See [RFC 0003] §§3-4.
  - Success: real positive and negative receipts for both pilots share the
    report contract. Document opt-in use and its limits in the users' guide,
    using Mapsplice's requirements to check the handoff to Shared Actions.

## 5. Evaluate wider proof mutation after the pilots

Idea: if maintaining hand-authored controls turns out to miss important proof
gaps or impose substantial upkeep, generation may add more value than it costs
in runtime and triage. Otherwise, retain curated controls.

This phase does not block delivery of the named-control runner.

### 5.1. Decide whether generated controls merit separate work

What does automatic generation find that the two pilots do not, and can
reviewers interpret the extra results within existing CI budgets? The decision
informs any future proposal for generation or scores.

- [ ] 5.1.1. Compare generation and candidate selection against the pilot
  corpus before proposing an extension.
  - Requires 4.1.2.
  - See [RFC 0002], Alternatives considered, and [RFC 0003] §4.
  - Success: a decision backed by actionable distinct findings, cost, and
    maintenance evidence. Do not introduce a score gate in this work.

[RFC 0002]: rfcs/rfc-0002-named-proof-mutation-controls.md
[RFC 0003]: rfcs/rfc-0003-qualifying-kani-and-verus-mutation-controls.md
