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
`MemoryMax`, `MemorySwapMax`, `TasksMax`, and `IOWeight`. Permit zero swap.
Treat nice level as a separate optional process setting. Validate units,
ranges, and conflicting options before starting a proof. Repository budgets,
proof lists, and log paths remain caller choices.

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
Send an early policy stop to the owned scope. Record the first requested stop
and the manager's eventual observation independently if they race. At the
runtime limit the manager starts termination. A process that ignores the first
signal can run through the additional stop grace before escalation. Bound the
subsequent wait for evidence and settlement separately.

### Own one attempt from launch to settlement

1. Allocate a fresh unit name per attempt, including retries. Persist the
   name, attempt identity, capture destination, and start time before launch.
   Arm a cleanup guard before submitting the unit. Track whether the manager
   created this unit for this attempt. Include an independent random ownership
   token in its description and check it on an ambiguous launch reply. A name
   collision is a launch failure and gives the caller no authority to stop the
   existing unit.
2. Stream the child pipes from outside the scope. Flush live evidence as it
   arrives. Preserve the verifier or launcher status even if writing the
   capture fails. Wait for both launcher exit and unit settlement. The launcher
   can exit while the manager is still stopping descendants.
3. For routine execution request `--collect`, which allows a failed scope to
   unload. For diagnostics that require the manager's failure result, omit that
   flag so a failed unit stays loaded for inspection. A successful unit can
   still unload. Read properties only after confirming the unit is loaded, and
   capture terminal properties before resetting it.
4. On completion, interruption, or a capture exception, finish cleanup by
   exact unit name. Stop an owned active unit, poll to a bounded terminal
   state, reap the launcher, and reset a still-loaded failed unit after
   harvesting it. Confirm the unit has unloaded. Repeating cleanup for an
   already absent owned unit succeeds. A failed query or expired wait leaves
   cleanup unconfirmed and makes the run unsuccessful.
5. If the reporter itself is killed, its guard cannot run. The manager's
   runtime and stop grace still bound the workload. Use the persisted attempt
   identity for diagnosis and exact-name recovery of a retained failed unit.
   Routine execution and recovery must never reset all failed user units.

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

Keep the command's success decision distinct from these observations. A
non-zero verifier exit, failed proof, observed resource stop, or unconfirmed
teardown precludes success even when another source reports success. In routine
mode a collected unit can have an unavailable manager result. Report that
absence alongside the caller status and available evidence. In diagnostic mode,
failure to obtain evidence required for a particular claim leaves that claim
unverified. Preserve the primary verifier failure when a journal read or
cleanup also fails.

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

Exercise ownership, failure precedence, unavailable evidence, and monotonic
timeout arithmetic with a scripted manager. Include a lost launch reply and a
name collision. Any ambiguous ownership must be reported for recovery without
stopping another attempt's unit.

Require a Linux integration lane with a real delegated user manager. Missing
prerequisites fail that lane. Drive both public commands through successful and
failing proof fixtures, verify argument and solver propagation, and check the
resulting attempt artefacts. Exercise the following at the shared boundary:

- An ordinary exit of seven survives output capture and routine collection.
- A cooperative payload stops at its deadline. A resistant child that calls
  `setsid()` is killed after the additional grace. Measure the unit lifetime
  from the manager's timestamps and verify no descendant survives.
- A scoped memory limit stops the workload while the reporter can still write
  its final evidence. A job-wide OOM counter alone cannot pass this check.
- Cancellation and an injected capture failure both settle the owned unit.
  Two concurrent attempts can finish independently. After a retained failure is
  harvested, creating a new unit under its exact name confirms collection.

Document the opt-in commands, prerequisites, evidence interpretation, and
recovery before Netsuke replaces its wrapper. Keep downstream adoption
conditional on a released version and a consumer test that exercises the chosen
policy for each prover. Implementation tasks are in
[roadmap step 2.2](../roadmap.md#22-systemd-scoped-proof-execution-for-kani-and-verus).

[^1]: [Kani supervised execution](../kani-supervised-execution.md).
[^2]: [Verus single-file invocation at the design baseline](https://github.com/leynos/rust-prover-tools/blob/1f79c67e98ba0587c5c1ce9e5060f5864b6ce27e/rust_prover_tools/verus/batch.py#L185-L191).
[^3]: [Netsuke's scope controls and evidence](https://github.com/leynos/netsuke/blob/cbbb1dd94176968b792d1fbbde175afaac5b0360/docs/developers-guide.md#L8412-L8788)
    and [the merged cleanup change](https://github.com/leynos/netsuke/pull/1191).
