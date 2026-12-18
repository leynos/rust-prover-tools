# RFC 0003: Qualifying Kani and Verus mutation controls

## Preamble

- **RFC number:** 0003
- **Status:** Proposed
- **Created:** 2026-12-08

## Summary

Qualify [RFC 0002]'s shared runner on one Kani control in Netsuke and one Verus
control in mdtablefix. Keep the prove-or-reject criteria specific to each
verifier and use the same attempt and report contract for both.

## Proposed design

### 1. Qualify the analyser against the executed tool

Resolve tools via the existing pin, installation, and execution interfaces. The
runner records the observed release or snapshot identity and rejects
combinations the corresponding analyser has not qualified. The [log analysis
migration guide] documents a real mismatch: the Kani execution route accepts
0.68.0 but the analyser described there accepts 0.67.0. A snapshot reporting
the same semantic version is likewise not evidence that its output is
compatible. Check the pilot pins; add real transcript fixtures and support only
where the chosen pilot requires it.

Use typed parser results, not a grep of CLI output. Preserve exit status,
diagnostic spans, and stream capture needed by the analyser. Keep install,
ordinary verification, and offline log analysis behaviour unchanged.

### 2. Kani: prove that a named check detects a defect

Run one package-qualified harness per attempt through the existing supervised
route. Pin the warning policy, feature set, enabled checks, unwind bounds, and
required covers for both attempts. The clean attempt must verify the named
harness, satisfy the declared covers, and complete the unwinding checks. The
mutant must execute the same harness and report a counterexample at the
declared assertion. Match the check description and the expected source site,
and refuse ambiguous matches. An unexpected panic, another failed property, a
failed unwind assertion, or a missing harness must not count. A required cover
that cannot be established on the clean attempt invalidates the baseline even
if the assertions pass.

Pilot a committed Netsuke patch for a bounded harness whose verified body or
its model correspondence is documented. Prefer a shared production body with
one clear assertion; record the exact fixture and pin. First prove the
unchanged code verifies and then show the real patch causes the declared check
to fail. The [Netsuke compile guard] remains a faster maintenance check, not
the oracle for the pilot. If an existing patch cannot meet the contract, repair
the fixture downstream or report the blocker rather than weakening attribution.
[Netsuke #1096] is a later consumer, not a prerequisite.

### 3. Verus: reject the declared postcondition

Run the same selected proof file, solver, and verification arguments in both
trees. Require a positive verified count for the baseline, a selection that
actually includes the intended claim, and no errors. A partial run is valid
only if explicitly selected for both attempts and its target is evidenced; zero
verified with zero errors never passes the baseline. A zero-verified,
zero-error baseline is `inconclusive` under [RFC 0002], not `baseline-failed`,
because no selected proof executed.

For the mutant require a complete summary, one failing function, and an
attributable proof diagnostic at the declared contract region, with no
unrelated or unlocated error. Require the declared diagnostic kind and
obligation identifier where the release emits one; otherwise qualify a specific
contract region and diagnostic kind together. The region can be above the hunk:
Verus reports the failed postcondition, not necessarily the edit site. Resolve
emitted file spellings against the attempt tree before comparison. Refuse a
compiler diagnostic or unexplained exit, even when it mentions the expected
file. Extend the existing region matcher only where the pilot requires stricter
attribution; never relax offline analysis.

Pilot the [mdtablefix fence mutation], which drops the closing rule's marker
comparison and expects the named postcondition failure. First reproduce its
verifier invocation at a known revision. Preserve its separate false-proof
self-test and do not claim that the negative control establishes whole-pipeline
preservation. Use [Mapsplice #157] as the second-consumer requirements check,
without changing that repo in the pilot.

### 4. Pilot acceptance and adoption

Record both pilot revisions, actual tool identities, targets, effective limits,
result classes, and evidence locations. Demonstrate a real baseline pass and
expected failure for each prover. Unit and behavioural fixtures must reject a
surviving mutant, wrong failure, an empty proof selection, an invalid build,
truncated output, and an interrupted or resource-limited run; use test doubles
for costly error paths. Verify unchanged source and cleanup after unsuccessful
attempts. Publish the invocation and interpretation in the users' guide. A
pilot blocked by tool qualification stays open and reports why.

Because both pilots share one verdict classifier, test that classifier beyond
the named cases. A property-based test over generated attempt records should
assert the single-verdict-per-control rule, the `inconclusive` precedence, and
the stage order from [RFC 0002] §3. Where the classifier is implemented in
Rust, a Kani bounded model check or a Verus proof can carry the same rules as
obligations. Keep the per-case fixtures in both lanes as the readable
specification.

Keep the first lanes opt-in and bounded using the consumers' existing tool and
runner policy. Compare against the current local commands before replacing
them. [Shared Actions #592] owns reusable CI policy and reporting across heavy
lanes; the runner supplies proof-specific evidence, not a replacement for that
work. Per-repo maintainers own the seeded defect, precondition witnesses, and
any test or refinement tying the model to production. [Chutoro #394] is why a
kill labelled `model` cannot be promoted to a production claim by tooling.

## Alternatives considered

Treating every unsuccessful prover exit as a kill is simpler, but would accept
the compile failures in [Netsuke #756]. Running every harness for every mutant
would increase cost and make attribution harder. The pilots run named targets
under existing bounds. Broad automatic mutation and scores remain deferred
under [RFC 0002].

[RFC 0002]: rfc-0002-named-proof-mutation-controls.md
[log analysis migration guide]: ../rust-prover-tools-v0-3-0-migration-guide.md
[Netsuke compile guard]: https://github.com/leynos/netsuke/blob/main/tests/kani_mutation_evidence_tests/compile_guard.rs
[Netsuke #1096]: https://github.com/leynos/netsuke/issues/1096
[Netsuke #756]: https://github.com/leynos/netsuke/issues/756
[mdtablefix fence mutation]: https://github.com/leynos/mdtablefix/pull/588
[Mapsplice #157]: https://github.com/leynos/mapsplice/issues/157
[Shared Actions #592]: https://github.com/leynos/shared-actions/issues/592
[Chutoro #394]: https://github.com/leynos/chutoro/issues/394
