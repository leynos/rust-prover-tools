# RFC 0002: Named proof mutation controls

## Preamble

- **RFC number:** 0002
- **Status:** Proposed
- **Created:** 2026-12-08

## Summary

Add an opt-in `prover-tools mutation run` command for repository-authored,
must-fail proof controls. Run the unchanged proof, apply one named patch in an
isolated tree, then check whether the selected prover rejects the declared
obligation. A patch that applies or compiles does not count as a kill.

## Problem and current state

[Netsuke #585] found stale or missing Kani mutation evidence. [Netsuke #756]
found patches that applied but failed to compile under the proof lane's warning
policy. [Netsuke #1038] shows the opposite problem: ordinary cargo-mutants
lists Kani-only changes that its Cargo/Nextest runner cannot judge. [the
mdtablefix fence control] demonstrates an actual Verus postcondition failure
with a compiled mutant. [Mapsplice #157] calls for the same clean-baseline and
attributable-failure contract. A syntactically invalid mutant or a false-proof
smoke test answers a different question.

## Proposed design

### 1. Scope and input contract

A versioned TOML manifest lists named controls. Each control declares a
repository-relative patch, a prover target and expected diagnostic, and a claim
scope: `model`, `production-body`, or `production-wiring`. Claim scope is
author-supplied, not verified by the runner. The manifest does not select a
tool binary or execute arbitrary shell text. Toolchain pins and target
selection are defined in [RFC 0003].

The following manifest illustrates a Kani case; names and paths are examples.

```toml
schema = 1

[[control]]
id = "graph-alias-guard"
scope = "production-body"
patch = "docs/verification/mutations/graph-alias-guard.patch"
prover = "kani"
package = "example"
harness = "graph::verification::rejects_alias_change"
expected_check = "replacement preserves output aliases"
expected_path = "src/graph/verification.rs"
expected_line = 42
```

The CLI takes `--repo-root`, `--manifest`, optional repeatable `--control`, and
`--report` pointing outside the scratch trees. An empty selection, unknown or
duplicate control ID, unknown schema or field, malformed target, or missing pin
fails before launching a proof. Read the manifest and patches from the same
committed revision as the source. Refuse uncommitted edits to tracked files
rather than quietly testing something other than the checkout.

### 2. Matched, isolated executions

For each selected control, prepare baseline and mutant trees from the same
resolved commit, without copying ignored or untracked files. Qualify the same
pinned verifier, compiler, and solver as applicable. Both invocations use
equivalent package/features, flags, environment policy, and limits. Only the
source patch and scratch paths may differ. Validate and apply the patch without
three-way fallback. Mutate tracked source files only; refuse additions,
deletions, renames, symlink changes, and edits to the manifest, tool pins, or
build configuration. The repository author is responsible for keeping the
claimed oracle unchanged, including when executable code and the contract share
a file. Direct edits of the selected harness or contract are out of scope; the
runner does not claim to prove that the patch leaves the oracle unchanged.

Start with serial controls and finite per-attempt and suite limits. Use the
existing execution boundary for argument vectors, captured output, bounded
teardown, and interruption. Never apply a patch to the caller's checkout. Do
not share a target directory between baseline and mutant; reuse verified tool
installations and immutable dependency inputs where safe. Reject unsupported
staging layouts explicitly. A temporary tree protects the checkout from
accidental patching; it does not sandbox untrusted code. Reuse the optional
containment backend from [RFC 0001] if available and requested; its delivery is
not a prerequisite.

### 3. Verdicts and evidence

A control is eligible only after an attributable baseline pass with the
selected proof actually executed. A completed mutant that verifies is a
`survived` result, not proof that the change is equivalent. A mutation is
`killed` only when the selected prover executes the target and rejects the
declared obligation, with no unexpected failure. Each selected control receives
exactly one verdict.

Evaluate each control in a fixed stage order, and stop at the first stage that
produces a verdict: baseline attempt, then mutant preparation, then mutant
attempt. A control whose baseline attempts exhausted their limits without a
pass is `baseline-failed` or `inconclusive` and its mutant is never prepared,
so an unapplied patch cannot also be reported for it. A control that passes its
baseline and whose patch then cannot apply or build is `invalid-mutant` without
a mutant proof attempt. Only a control that reaches the mutant attempt can be
`killed`, `wrong-failure`, or `survived`. Keep the following distinctions in
the report:

- `baseline-failed`: a completed clean attempt executed the selected proof and
  did not establish the target.
- `invalid-mutant`: the patch cannot apply or the changed tree cannot build.
- `wrong-failure`: a completed proof rejects a different or extra obligation.
- `inconclusive`: setup, unsupported tools or output, no proof execution,
  incomplete capture, interruption, or resource limits prevent a verdict,
  including an incomplete baseline. Beyond those, a completed baseline with no
  proof execution, such as zero verified items and zero errors, is
  inconclusive. A mutant that cannot build stays `invalid-mutant` even though
  no proof ran on it. `inconclusive` takes precedence over the other categories
  when a verdict cannot be trusted: an attempt with incomplete capture is
  inconclusive even if its proof also failed. Within the mutant attempt,
  `invalid-mutant` takes precedence over `wrong-failure`, because an
  unattributable failure cannot establish which obligation was rejected.

Interruption and resource-limit precedence applies only to controls that have
not already been decided. A verdict already recorded for an earlier control
survives when a later control is interrupted or exhausts the suite budget; only
the undecided controls become `inconclusive` or `not started`.

Record a reason and attempt stage independently of the verdict. An admission
wait diagnosed by the supervisor is not solver time or a kill; an unattributed
timeout stays a timeout. Do not require a compile-admission integration for the
pilots. [Netsuke #1225] supplies the motivating example.

The versioned JSON report records the revision, control and scope, patch path,
effective target and flags, observed tool identities, both attempt outcomes and
durations, and the observed and expected failure locations. Reference retained
bounded logs outside the scratch trees. Report every selected control,
explicitly recording those not started if the suite budget expires. Reserve
exit status zero for all selected controls killed; use one for invalid inputs
or setup before a run, and two for a completed report with any non-kill.
Preserve signal exit semantics after reporting where possible. Do not emit a
success report when evidence cannot be saved.

The classifier is a small total function over attempt records, so a
property-based test over generated records should assert that every selected
control receives exactly one verdict when the suite finishes, that
`inconclusive` wins for any undecided control whenever capture is incomplete,
the run is interrupted, or a resource limit applies, that a verdict already
recorded for another control is preserved, and that the stage order above is
respected. A passing baseline and any other intermediate stage produce no
verdict of their own; only the first stage that decides a control reports one.
If the classifier is implemented in Rust, a bounded model check with Kani or a
Verus proof may state the single-verdict and precedence rules as obligations
rather than restating them. Keep the example-based fixtures for the named
outcome cases.

## Alternatives considered

A compile-only gate is useful patch maintenance, but cannot establish
sensitivity. A repo-local script can do the full check but duplicates staging,
cleanup and classification. General mutation engines solve a broader problem;
[kani-mutants] is useful prior art for candidate generation and harness
mapping, while [verus-spec-check] can probe weak executable contracts. Neither
is needed to execute two reviewed negative controls. Generation, scores,
coverage-derived selection, and automated model-to-production correspondence
are outside this proposal.

## Recommendation

Keep patches and their assertions in the consumer repository. Put staging,
execution accounting, and attributable verdicts in `rust-prover-tools`. Qualify
the shared contract on the two real controls in [RFC 0003] before adding a
CI-wide policy.

[RFC 0001]: rfc-0001-systemd-scopes-for-kani-and-verus.md
[RFC 0003]: rfc-0003-qualifying-kani-and-verus-mutation-controls.md
[Netsuke #585]: https://github.com/leynos/netsuke/issues/585
[Netsuke #756]: https://github.com/leynos/netsuke/issues/756
[Netsuke #1038]: https://github.com/leynos/netsuke/issues/1038
[Netsuke #1225]: https://github.com/leynos/netsuke/issues/1225
[the mdtablefix fence control]: https://github.com/leynos/mdtablefix/pull/588
[Mapsplice #157]: https://github.com/leynos/mapsplice/issues/157
[kani-mutants]: https://github.com/dcccrypto/kani-mutants
[verus-spec-check]: https://github.com/verus-lang/verus-spec-check/blob/main/USAGE.md
