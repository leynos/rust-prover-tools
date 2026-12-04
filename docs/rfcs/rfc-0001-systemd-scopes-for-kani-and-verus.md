# RFC 0001: systemd scopes for Kani and Verus

## Preamble

- **RFC number:** 0001
- **Status:** Proposed
- **Created:** 2026-12-02

## Summary

Offer an opt-in Linux execution backend for `kani harnesses run` and
`verus run`. Give each Kani harness attempt or Verus proof file its own
transient systemd user scope. The scope owns the verifier and its descendants.
The calling process stays outside it, streams the proof output, records how the
attempt ended, and releases the unit. Projects such as Netsuke choose the
proofs and limits. Both provers share the mechanics of enforcing those limits
and accounting for the result.

## Problem and current state

At revision `1f79c67`, Kani launches an owned process group through
`CuprumHarnessLauncher`. Its monitor enforces a deadline and a host
available-memory floor. A solver that creates a new session can escape a
process-group stop. The existing cgroup reader samples the supervisor's own
group, which may contain the entire job. A change to its out-of-memory (OOM)
kill count alone cannot identify the affected harness.[^1]

Verus runs an ordered batch. The invocation in `verus/batch.py` already knows
the selected binary, proof file, extra arguments, and solver environment. It
runs each file separately and reports which earlier files passed when a later
one fails. This gives containment a natural boundary without changing how
proofs or solvers are selected.[^2]

Netsuke's Kani wrapper demonstrates the resource controls. Its cleanup work
also shows why capture and teardown belong in the same design. A verifier
exiting seven can leave a successfully collected scope. Conversely, a deadline
can fire during pipeline teardown after the caller sees zero. By the time the
manager has unloaded a unit, its properties can no longer establish its result.
The merged tests cover Kani. Applying the same lifecycle to Verus is part of
this proposal.[^3]

## Proposed design

### Select and enforce limits

Both commands accept the same explicit backend selection (proposed spelling
`--execution-backend systemd`) and typed scope policy. Omitting the selection
preserves the current execution path. The policy supplies a finite runtime and
stop grace and can request CPU quota, maximum memory and swap, task count, and
I/O weight. Map these to `RuntimeMaxSec`, `TimeoutStopSec`, `CPUQuota`,
`MemoryMax`, `MemorySwapMax`, `TasksMax`, and `IOWeight`. Permit zero swap. Set
`OOMPolicy=kill` explicitly so an OOM kill of a solver child terminates the
scope even when the user manager defaults to `continue`. Treat nice level as a
separate optional process setting. Validate units, ranges, and conflicting
options before starting a proof. Repository budgets, proof lists, and log paths
remain caller choices.

Launch through `systemd-run --user --scope` with an argument vector. Preserve
argument boundaries, working directory, output streams, and the adapter's
environment, including `VERUS_Z3_PATH` when selected. Disable systemd argument
expansion. This invocation requires systemd 254 or later on Linux, a reachable
user manager and delegation for the requested controllers.[^3] Report a missing
prerequisite or rejected property as a setup failure. A request for a scoped
run must never silently launch an uncontained verifier.

For Kani, use the existing per-harness runtime budget as the scope deadline.
Give systemd responsibility for enforcing that deadline. Keep the outside
monitor for sampling, heartbeats, interrupts, and the host-memory watchdog.
Send an early policy stop to the owned scope. Record the first local stop
request and the manager outcome independently. For Kani, keep the first
attributable stop the reporter records. A confirmed manager runtime-limit stop
maps to `timed-out` if recorded first. A watchdog request recorded first maps to
`memory-exhausted`, even if the manager later reports a timeout. When both are
available in the same monitor turn, process the confirmed runtime-limit stop
first. Keep the existing mapping for local cancellation. A generic scope
timeout can also come from stop escalation. Classify it as a runtime-limit stop
only with evidence of that cause. Without an attributable stop, a failed or
unavailable scope result is an infrastructure error. Preserve the manager
result and any uncertainty in the scope evidence.

Systemd starts the stop grace when it handles a stop, whether prompted by the
runtime timer, the watchdog, or cancellation. For a live descendant that ignores
`SIGTERM`, the escalation timer expires at the actual start of stopping plus
the grace. A late runtime timer can shift that deadline past the nominal
runtime plus grace. Bound the outside reporter's evidence and settlement wait
separately.[^4]

### Own one attempt from launch to settlement

1. Allocate a fresh unit name and independent ownership token per attempt,
   including retries. Persist both with the attempt identity, capture
   destination, and start time before launch. Arm a cleanup guard before
   submitting the unit. Put the token in the transient unit description. Start
   the launcher behind a barrier. Acquire a manager reference on the reporting
   process's persistent connection and verify the loaded scope's token before
   releasing the verifier. On a lost launch reply, use the same identity check
   to find any scope the manager created. A collision or unverified identity is
   a launch failure.
2. Stream the child pipes from outside the scope. Flush live evidence as it
   arrives. Preserve the verifier or launcher status even if writing the
   capture fails. Wait for both launcher exit and unit settlement. The launcher
   can exit while the manager is still stopping descendants. The reference
   holds the unit through settlement and evidence capture, including for a
   short-lived proof.
3. For routine execution request `--collect`. Releasing the reference after
   evidence capture allows the manager to unload the terminal unit. For
   diagnostics requiring failed-unit inspection after reporter loss, omit that
   flag so a failed unit stays loaded for recovery. Confirm the referenced
   unit's identity and read terminal properties before releasing the reference
   or resetting the unit.
4. On completion, interruption, or a capture exception, finish cleanup by
   exact unit name while holding the reference. Verify the persisted ownership
   token before each stop or reset. Stop an owned active unit, poll to a
   bounded terminal state, reap the launcher, and reset a still-loaded failed
   unit in diagnostic mode after harvesting it. Release the reference and
   confirm the owned unit has unloaded. Repeating cleanup for an already absent
   owned unit succeeds. A token mismatch, failed query, or expired wait leaves
   cleanup unconfirmed and makes the run unsuccessful.
5. If the reporter itself is killed, its connection closes and releases
   the reference. The manager's runtime and stop grace still bound the
   workload. For recovery of a retained unit, reacquire a reference and match
   its token against the persisted attempt identity before performing the same
   bounded cleanup.

### Record what each source can establish

Write a versioned per-attempt scope evidence file for either prover. Keep
Kani's existing strict version-one report and event formats readable. Link the
separate evidence by run and attempt identity. For Verus include the batch
identity and proof-file ordinal so repeated paths remain distinct.

Record the requested policy, unit name, caller exit or signal, observed proof
outcome, capture location, first requested stop, and cleanup outcome. Include
the manager result and monotonic active and inactive timestamps when available.
Collect a journal extract restricted to this unit and this attempt's time
window, with bounded bytes and read time. Mark absent, truncated, or unreadable
evidence explicitly. A missing journal line proves neither success nor
escalation. Correlate a deadline with positive runtime-limit evidence. Claim
escalation only on evidence of the kill. Sample workload memory from the unit's
own control group while it exists. Label host readings and the existing
job-level cgroup readings separately.

A scoped proof attempt passes only when the verifier passes, the manager
reports a successful terminal scope result, and cleanup is confirmed. An
observed or requested resource stop precludes success even if the caller exits
zero. An unavailable terminal scope result is an infrastructure failure. Record
the caller status and available evidence in that case. Preserve the primary
verifier failure when a journal read or cleanup also fails.

### Integrate the prover adapters

For Kani, extend the start, stop, wait, and settle operations used by
`HarnessLauncher`. Feed the existing line observer, classifier, and inventory
accounting through the normal attempt path. The adapter supplies a qualified
invocation per harness. The backend owns the unit and settles every attempt,
including cancellation before the first output line.

For Verus, use the same backend at the single-file invocation in
`verus/batch.py`. Keep installer, version and solver probes outside the proof
scope. Preserve file order, live output, the verifier exit on ordinary proof
failure, and the partial list of proved files. An infrastructure failure ends
the batch at that file with its own diagnostic. Neither adapter needs to
construct a shell pipeline or interpret systemd properties itself.

## Alternatives considered

A downstream shell wrapper can adopt a policy quickly, but wrapping the whole
command puts the reporter under the same memory and deadline limits as the
solver. It also makes individual failures in a batch hard to attribute. A
process-group backend remains appropriate on hosts without a user manager. On
Linux a scope adds control over descendants that change process group and can
enforce resource ceilings between samples.

## Verification and adoption

Exercise the backend against a scripted manager:

- Use a Hypothesis rule-based state machine to generate launches, collisions,
  lost replies, stops, resets, collection, and name reuse. Interrupt the
  sequence or inject evidence failures between transitions. Assert that every
  stop or reset has the matching token and that repeated cleanup of an absent
  unit succeeds. Keep targeted regressions for a lost reply and a reused name.
- Generate runtime and stop-grace budgets, actual stop initiation times, and
  observations around grace expiry. Cover a runtime timer handled after its
  nominal deadline and a watchdog stop handled before it. For a live,
  non-cooperative workload undergoing a graceful stop, compute the escalation
  deadline from the actual monotonic stop time plus the stop grace. Increasing
  either input cannot bring that deadline forward. A resistant descendant can
  be escalated after grace expiry for either stop cause. Reject invalid or
  unrepresentable budgets.
- Exercise both observation orders for a Kani watchdog request and a confirmed
  runtime-limit stop. Check that the selected status stays fixed. Include a
  confirmed runtime-limit stop with no watchdog request, both observations in
  the same monitor turn, and a watchdog stop whose escalation yields a generic
  scope timeout.
- Check every combination of verifier pass, failure or absence, manager
  success, timeout, OOM, other failure or absence, confirmed or unconfirmed
  cleanup, and a requested or observed resource stop. Only a verifier pass,
  manager success, confirmed cleanup, and absence of a resource stop permit
  success. Inject a secondary evidence or teardown error after a verifier
  failure and check that the verifier failure remains primary.

Require a Linux integration lane with a real delegated user manager. Missing
prerequisites fail that lane. Drive both public commands through successful and
failing proof fixtures, verify argument and solver propagation, and check the
resulting attempt artefacts. The lane must first demonstrate that an owned
reference survives launcher exit and retains terminal properties with
`--collect` for both a short-lived success and a deadline stop. Exercise the
following at the shared boundary:

- An ordinary exit of seven survives output capture and routine collection.
- A cooperative payload stops at its deadline. A resistant child that calls
  `setsid()` is killed after the additional grace. Measure the unit lifetime
  from the manager's timestamps and verify no descendant survives.
- With manager default `OOMPolicy=continue`, a scoped memory limit kills an
  allocating solver child and the rest of the workload. The reporter records
  the scope's OOM result and writes its final evidence. A job-wide OOM counter
  alone cannot pass this check.
- Cancellation and an injected capture failure both settle the owned unit.
  Two concurrent attempts can finish independently. Recreating a harvested unit
  under its exact name confirms collection. Replaying the previous attempt's
  cleanup while that name is reused leaves the new unit running.
- A zero caller exit with a timeout or missing manager result never passes
  the attempt.

Document the opt-in commands, prerequisites, evidence interpretation, and
recovery before Netsuke replaces its wrapper. Keep downstream adoption
conditional on a released version and a consumer test that exercises the chosen
policy for each prover. Implementation tasks are in
[roadmap step 2.2](../roadmap.md#22-systemd-scoped-proof-execution-for-kani-and-verus).

## Recommendation

Adopt the shared systemd backend for scoped runs of both provers. The scope
enforces limits on the full workload, and the external reporter can still
record the result and finish cleanup after a resource stop.

[^1]: [Kani supervised execution](../kani-supervised-execution.md).
[^2]: [Verus single-file invocation at the design baseline][verus-batch].
[^3]: [Netsuke's scope controls and evidence][netsuke-controls] and
    [the merged cleanup change][netsuke-cleanup].
[^4]: [systemd 254 scope timer and signal handling][systemd-scope].

[verus-batch]: https://github.com/leynos/rust-prover-tools/blob/1f79c67e98ba0587c5c1ce9e5060f5864b6ce27e/rust_prover_tools/verus/batch.py#L185-L191
[netsuke-controls]: https://github.com/leynos/netsuke/blob/cbbb1dd94176968b792d1fbbde175afaac5b0360/docs/developers-guide.md#L8412-L8788
[netsuke-cleanup]: https://github.com/leynos/netsuke/pull/1191
[systemd-scope]: https://github.com/systemd/systemd/blob/v254/src/core/scope.c
