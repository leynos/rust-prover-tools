# Deliver the shared systemd scope library backend (2.2.1)

Status: APPROVED. EP-M0 through EP-M3 implemented. Final review in progress.

## Purpose / big picture

A Python caller should be able to run one selected proof inside a temporary
Linux user scope, a group of processes managed together by systemd. The
reporter stays outside so it can explain what happened even if the manager
kills every solver. An operator can inspect or recover one interrupted attempt
without disturbing another run. Approval is required before any implementation,
including the feasibility probe.

## Constraints

The approved deliverable is one explicitly selected library backend. Preserve
the default process-group route, installation, selection, and existing wire
formats. Never fall back to an uncontained proof. Install no library signal
handlers.

Exclude command flags, actual harness and batch wiring, and changes to their
accounting (2.2.2). Reserve the strict Linux command lane, destructive resource
tests, and adoption guide for 2.2.3. Exclude consumer migrations, Cuprum
adoption (2.1.2), mutation controls, snapshot builds, releases, and host
reconfiguration. No project budgets, paths, or proof lists belong in the
backend.

## Context and orientation

At `5debb372afff8a7696cec4e2aa433d354cb48049` on main, 2.1.1 is checked. Reuse
its delivered inventory, observation, supervision, and reporting. Its
historical test count is no evidence for this change. The
[scope proposal](../rfcs/rfc-0001-systemd-scopes-for-kani-and-verus.md) still
says Proposed and describes an older tree. Netsuke's Kani precedent does not
establish Verus behaviour.

CodeGraph and the Wyvern survey locate `AttemptSupervisor` in
`rust_prover_tools/supervision/attempt.py`, the run orchestrator in
`supervision/run_orchestrator.py` under that package, and the Kani composition
root in `kani_harness_run.py`. The [supervision contract][supervision] splits
line observation from classification and documents bounded Cuprum pipes. In
`rust_prover_tools/verus/batch.py`, `verify_proof_files` and `_ProofBatch`
already order files and retain partial results. The future adapter boundary is
one invocation, including its solver environment. Keep probes outside.

The Makefile and Python manifest cover package units, behavioural tests, and
documentation. The [snapshot plan][snapshot] budgets expensive builds and
dependency changes separately. No comparable repeated scope-backend line-budget
increases were established. Its build allowance does not apply.

## Conformance basis

Use [roadmap 2.2](../roadmap.md) and RFC 0001 at the revision above. The RFC
headings map to the milestones below. No separate task terms of reference are
supplied. Follow [documentation style](../documentation-style-guide.md), the
[developers' guide][dev] on external commands and testing, and the
[users' guide][users] on execution. Apply [snapshot design D6][d6] for receipt
discipline only. These requested references are absent under `docs/` at this
revision and supply no requirements here.

- `agentic-systems-with-langgraph-and-celery.md`
- `async-sqlalchemy-with-pg-and-falcon.md`
- `episodic-podcast-generation-system-design.md`
- `testing-async-falcon-endpoints.md`
- `testing-sqlalchemy-with-pytest-and-py-pglite.md`

Use `execplans` to maintain this document, `codegraph-mcp` for exploration,
`hexagonal-architecture` for ports, `python-router` for tests and typing, and
`kani` and `verus` for proof boundaries. All five requested specialist skills
were available. Firecrawl confirmed the [manager interface][bus] exposes
`RefUnit` and `UnrefUnit`. Their presence alone cannot establish retention.

## Verification plan

### Abstract model

Before choosing transport, model a history of attempts and a manager map from a
name to an incarnation, owner token, phase, references, and result. Each
attempt owns an immutable run key, fresh name and independent random token,
optional launcher status, separate verifier observation, first local request,
first attributable cause, and capture and cleanup states. An absent reply
leaves knowledge unknown. It never removes an entry from the map.

Require valid finite budgets, a writable private receipt destination, and an
explicit invocation. Progress from prepared through submitted, held, released
to execute, settling, harvested, and closed or unresolved. An interrupt at any
prefix enters settlement. Represent an incarnation by the referenced loaded
unit with its exact description token and invocation identity when available.
Model losing the connection as losing the hold. A closed attempt retains its
observations and cleanup confirmation. A failed attempt can still need recovery.

### Invariants and lemmas

1. Initially no operation is authorized. Only acquiring a reference and
   reading the matching identity on that connection grants authority. Recheck
   before each stop or failed-state reset. Loss revokes authority. By
   induction, a stale receipt cannot target a replacement while the hold
   prevents reuse. Explicitly test the premise on a manager. Confirmed absence
   after submission is resolved makes repeated cleanup a no-op. Unknown
   submission or an unreadable query cannot certify absence.
2. Append observations without overwriting an earlier cause. Within one
   turn order confirmed runtime expiry before the watchdog. Across turns take
   the first attributable event, including cancellation. Thus a prior watchdog
   remains primary even after a generic timeout. Keep the local request
   separately. For 2.2.2 this permits Kani's `timed-out` and `memory-exhausted`
   mapping without guessing from a timeout alone.
3. For a live resistant workload, let S be actual monotonic stop initiation
   and G the positive grace. Checked addition gives escalation eligibility at
   `S + G`. Increasing either term cannot decrease the sum on its valid domain.
   Reject overflow. A late timer and an early watchdog both refute using
   nominal runtime as S. A deadline alone proves no kill.
4. Partition complete observations into verifier pass, fail, or absent,
   manager success, timeout, out-of-memory (OOM), other failure, or absent,
   confirmed cleanup or otherwise, and resource stop present or absent. Of 60
   rows only pass with success, confirmed cleanup, and no stop is eligible.
   Additionally veto interruption, setup failure, and mandatory evidence
   failure. Caller zero cannot manufacture a pass. Preserve a verifier failure
   as primary with secondary diagnostics. Missing terminal results always
   record infrastructure failure. Missing optional journal data limits
   attribution.

### Axioms and formal verification decision

Introduce no proof axioms. The manager's reference semantics, trusted same-user
environment, monotonic clock, entropy, and filesystem durability are external
premises. A token prevents accidental collisions, with no protection against a
malicious manager or same-user forgery. Test the pure production transition
against an independent history oracle. Enumerate the finite decision table and
sample longer histories with Hypothesis. Neither establishes universal liveness
or operating-system behaviour.

No standalone backend proof is planned. The decision table is exhaustible in
Python and the remaining uncertainty lies in process and bus effects. A Rust
copy would need a production Python binding, native wheels beyond the current
Hatchling package, and a refinement argument for conversions. Neither Kani nor
Verus would verify these effects. Revisit only if a stable kernel needs
stronger reasoning. Defer solver plumbing until then. Reject assumptions of the
conclusion, admissions, trusted bodies, or weakened contracts.

## Interfaces and dependencies

Propose `rust_prover_tools.scopes` with immutable `ScopePolicy`,
`ScopeAttempt`, and `ScopeEvidence`. Expose asynchronous
`run_scoped(attempt, policy, observer, classify, cancellation)` and
`recover_scope(receipt)`. The observer receives bounded live lines. The
classifier consumes its finished observation and termination evidence. The
invocation carries argv, working directory, environment, attempt key, and
destinations. Return structured evidence even for incomplete settlement where
possible. Report preflight or persistence errors explicitly with any available
observations. No implicit success from an exception path.

The pure transition emits actions. The coordinator drives narrow Python
protocols for a referenced manager session, launcher, clocks, journal and
receipt storage. Only the manager adapter translates systemd properties. The
reporter controls release via a private, bounded handshake with a minimal
in-scope helper that executes the exact payload only on consent. Use Cuprum for
streaming and the existing `CommandSpec` and `run_command` path for bounded
probes. Avoid shell pipelines and direct subprocess calls.

No Python D-Bus client is declared. Evaluate a Linux-only `dbus-next`
dependency for a persistent asynchronous user-bus connection in EP-M0. Require
owner agreement on the dependency, licence, Python 3.14 support, and lock
change before adding it. One-shot command calls cannot own the reference across
observations. Keep imports lazy on unsupported hosts. Pytest, pytest-bdd,
Hypothesis, and Syrupy are declared. CrossHair is absent and unnecessary for
the finite table and scripted process tests.

## Plan of work

### EP-M0 feasibility probe

Test the RFC's ownership premise before committing to the transport. Add a
removable test driver under `tests/scopes/host_probe.py` and a scripted manager
fixture. Use a private socket, check peer credentials and scope membership of
the waiting helper, and allow exactly one release. EOF, cancellation, wrong
identity, or deadline must leave a payload marker absent. Pin calls to the
manager's unique bus owner. A manager restart or owner change invalidates the
hold even on a live bus. Never automatically replay a destructive request.

```bash
python3 scripts/uv_gate.py run -- pytest -q tests/scopes/test_barrier.py
```

Use only the disposable rootless Podman fixture with its own systemd 254+ user
manager, bus, journal and delegated controllers. Never exercise the production
manager or change host configuration.

```bash
make test-scope-retention
```

Require two executed retention cases. Run a short success and a deadline stop
with `--collect`. Hold a reference across launcher exit, read terminal
properties before release, confirm unload, then demonstrate safe name reuse.
Check that a concurrent replacement cannot displace the held unit. Record
manager and client versions, properties, timing, and exits. Missing
prerequisites must fail explicit selection. Keep the driver outside default
test discovery. If the premise fails, remove the prototype and dependency
change, retain logs, and seek a revised design before proceeding.

### EP-M1 policy and outcome decisions

Implement the RFC's limit selection and evidence decision rules as pure values
and transitions. Use checked integer durations with explicit units. Require
finite positive runtime and stop grace. Model optional CPU quota, memory, swap,
task limit, and input/output weight with explicit units and supported ranges.
Map respectively to `CPUQuota`, `MemoryMax`, `MemorySwapMax`, `TasksMax`, and
`IOWeight`. Preserve zero swap. Render `RuntimeMaxSec`, `TimeoutStopSec`, and
explicit `OOMPolicy=kill`. Apply nice separately to the payload. Reject
conflicts, overflow, invalid ranges, or unsupported controls before consent.
Verify requested effective settings and controller availability. Refuse setup
on rejection or missing support.

```bash
python3 scripts/uv_gate.py run -- pytest -q rust_prover_tools/unittests/test_scope_policy.py
python3 scripts/uv_gate.py run -- pytest -q tests/scopes/test_decisions.py
```

Use a fake monotonic clock, policy builders, and independent expected rows. Run
all 60 combinations with zero, seven, signal, and unavailable caller status.
Independently test each additional veto on the eligible row, both requested and
observed stops, and a success-looking line followed by exit seven, signal, or
missing status. Preserve contradictory raw facts and reject overall success on
abnormal or unknown caller termination. Include both stop orders, a tie,
runtime alone, generic escalation, and cancellation. Generate early and late
stops and times one tick before, at, and after eligibility. Challenge the suite
by swapping in nominal runtime or accepting zero plus timeout. Require a
specific assertion failure for each temporary change, restore it, and rerun.
Roll back the isolated policy commit if these decisions cannot be justified.

### EP-M2 ownership and settlement

Implement the RFC's attempt lifecycle over the ports. Exclusively create a
private attempt directory. Persist run key, attempt ordinal, fresh unit and
token, policy, capture path, and start time before launch. Arm cleanup before
submission. Use `systemd-run --user --scope --expand-environment=no` with
explicit unit, token description, and separate argv elements. Preserve cwd,
streams, literal dollar signs, and `VERUS_Z3_PATH` without logging environment
values. Use `--collect` routinely. Omit it for deferred failure inspection.

On lost acknowledgement reconcile the original identity, including late
creation. Until submission settles, an early absent lookup is inconclusive.
Never release an unverified payload. Drain both pipes outside the scope. On
interruption, capture failure, or observer error, keep draining safely, request
an exact owned stop if active, and settle even before first output. Wait for
both terminal state and launcher reap. Bound individual calls, reaping, drain,
harvesting, and unload within an independent monotonic reporter deadline with
cleanup time reserved. Never renew it on retries. Shield a single bounded
settlement task from repeated cancellation, persist partial evidence, then
propagate cancellation. Inject it before submission, during the handshake, and
during final publication.

Harvest terminal properties while held. Reset only a still-loaded owned failed
diagnostic unit after durable capture. Release the reference in all paths and
confirm unload. Treat mismatches, failed queries, and expired waits as
unconfirmed. On reporter death the connection drops and manager limits remain.
Recovery reacquires and validates before following the same steps. Retain the
original receipt on ambiguity.

```bash
python3 scripts/uv_gate.py run -- pytest -q tests/scopes/test_lifecycle.py
python3 scripts/uv_gate.py run -- pytest -q tests/scopes/model_history.py
```

The first suite checks the manager transcript and real helper pipes with pytest
fixtures for collision, lost reply, late creation, disconnect, owner change,
failed reset, duplicate cancellation, and repeated recovery. The second is an
explicitly selected Hypothesis rule-based state machine. Run 100 examples of up
to 40 steps over two reusable names with fresh tokens, concurrent attempts,
collection, stops, faults, and interrupted prefixes. Compare every destructive
action to the independent manager map. Require named regressions for reuse and
lost reply. Removing the token check must fail on a foreign stop. Preserve
shrunk traces. Revert the coordinator and adapter together after reconciling
live receipts.

### EP-M3 durable evidence and library delivery

Publish a versioned per-attempt sidecar without changing strict Kani version
one events or reports. Link by run and harness attempt or batch and file
ordinal, including repeated paths. Flush bounded live output. Write private
temporary records, sync, atomically replace, and sync the directory. Test
restart at each boundary. Preserve the last readable receipt on write error.
Record the policy and identity, capture location, caller exit or signal,
verifier verdict, first request and attributed cause, raw manager result,
monotonic active and inactive times, cleanup, and secondary errors. Label unit
control-group memory separately from job and host samples.

Restrict journal reads to the exact user unit, boot, and attempt time window,
checking invocation identity where available. Bound bytes and elapsed time.
Mark absent, truncated, or unreadable data. Require positive evidence for
runtime attribution and a kill record for escalation. Never infer either from a
job OOM counter or silence.

```bash
python3 scripts/uv_gate.py run -- pytest -q tests/scopes/test_evidence.py tests/scopes/test_library.py
python3 scripts/uv_gate.py run -- pytest -q rust_prover_tools/unittests/test_supervision_runner_publication.py
python3 scripts/uv_gate.py run -- pytest -q rust_prover_tools/unittests/test_verus_verify.py
```

Use pytest-bdd in `test_library.py` with `tests/scopes/library.feature`. Drive
the public library with Kani-shaped and Verus-shaped invocations, a real
temporary directory, tiny executable fixtures, scripted bus and journal, and a
controlled clock. Verify a passing attempt, exit seven with manager success,
zero with missing result, repeated files, literal arguments, lost reporter
recovery, and a failed verifier followed by disk and cleanup errors. Reopen
persisted evidence in a fresh process. Inject unrelated journal lines. Use
Syrupy for normalized complete, partial, and recovered records. Mask only
volatile fields and check their relationships separately. Keep existing
default-route tests green without a user manager.

The owner repeats EP-M0 against production and runs the library smoke test.

```bash
make test-scope-library
```

Require real short success, exit seven with retained caller status, and
cancellation with no surviving owned workload. Verify fresh-process readback,
unload, and stale recovery leaving a replacement untouched. Keep OOM, resistant
descendants, both public commands, and hosted acceptance in 2.2.3. No audio or
special hardware is involved.

Document policy, example library calls, failure interpretation, and recovery in
the [users' guide][users]. Record ownership, proof limits, and the reuse
contract in `docs/systemd-scope-backend.md`, cross-linked from the
[supervision design][supervision]. Record the transport decision in a linked
architectural decision record following project style. Update
`docs/repository-layout.md` and the [developers' guide][dev] with port
ownership, fixture reuse, commands, and handoff. Both future adapters supply
invocations and observations to the same coordinator.

## Concrete steps and milestone gates

From the repository root, implement each named fixture and failing test first.
Record the expected behavioural failure before production changes. The proposed
test files above are future targets. At every plateau run its focused checks,
then the following sequentially on the same candidate.

```bash
set -eo pipefail
: "${milestone:?set the milestone identifier}"
logdir=$(mktemp -d "/tmp/221-$milestone.XXXXXX")
for gate in fmt check-fmt typecheck lint test markdownlint nixie
do
  result=0
  make "$gate" 2>&1 | tee "$logdir/$gate.log" || result=$?
  echo "$gate $result" >> "$logdir/exits"
  if [ "$result" -ne 0 ]; then exit "$result"; fi
done
git diff --check
```

Set `milestone` to the current EP identifier. Retain each exit and log,
including failed attempts, under a fresh run identifier. Recheck the diff after
formatting. The current Makefile runs Ruff and table checks in
`make check-fmt`, ty in `make typecheck`, Ruff, Pylint, and interrogate in
`make lint`, and pytest with xdist in `make test`. `make markdownlint` includes
`make spelling`. `make nixie` checks Mermaid. Require zero exits, expected test
counts, and review of skips. A skipped obligation remains open. Model, host,
and consumer runs are separate. Do not silently install tools or accept
unrelated generated changes.

## Validation and acceptance

At each milestone compare the candidate against the cited RFC section, review
dependency and schema drift, and retain revision, test identifiers, logs,
exits, and negative controls. Gate each atomic commit and push it. Use the
repository checkpoint convention between milestones. Require the complete local
sequence before milestone publication. Only close 2.2.1 after the approved
library, documentation, model, and real library receipts are complete and
reviewed. Keep later acceptance independently open.

### Operator and proof handoff

The owner alone approves the plan, dependency, host, resource policy,
publication channel, and consumer selection. No publication or consumer
execution is authorized by planning. For release and adoption retain a separate
receipt chain. Candidate real consumer references observed during planning are
Netsuke `31c5b199b065810c69a2ced82ee32d8365726b8f` and Cuprum
`6cb5e0b47ee63c75ae8ee7d7241b9c0a6470496e`. Verify the selected targets and
pins on a fresh checkout before use. Neither reference implies adoption. Record
any replacement immutable revision and why.

For each applicable consumer the owner supplies an approved published wheel URL
and digest, fresh environment path, clean checkout, exact commit, and reviewed
nonempty proof inventory. Record publication run, source revision, index,
filename, and digest. Run outside the producer checkout.

```bash
set -eu
cd "$consumer"
test "$(git rev-parse HEAD)" = "$revision"
test -z "$(git status --porcelain)"
uv venv --python 3.14 "$venv"
uv pip install --python "$venv/bin/python" "$wheel_url#sha256=$digest"
uv pip show --python "$venv/bin/python" rust-prover-tools
export PATH="$venv/bin:$PATH"
prover-tools --help
```

Require the released version and installed location, rejecting a local checkout
or digest mismatch. In fresh, isolated consumer build directories with approved
tooling, run the applicable groups below. Supply the actual package and
installation root and each reviewed Verus file and pinned binary. Record
resolved binary paths, versions, checksum receipts, Rust toolchain, solver,
environment choices, and raw logs.

```bash
prover-tools kani check-version --repo-root .
prover-tools kani harnesses run --repo-root . --package "$package" --installation "$kani_root" --cwd .
```

```bash
"$verus_bin" --version
prover-tools verus run --repo-root . --verus-bin "$verus_bin" --proof-file "$proof" --extra-arg=--no-cheating
```

Require matching pins, full selected harness and file counts, expected covers
and unwinding checks, and clean verified summaries with zero errors. Audit
trust annotations transitively. Unsupported no-cheating mode leaves that
evidence open. Repeat with a disposable deliberately false assertion for each
prover and require rejection at the intended assertion. Restore clean inputs
and rerun. Build errors, setup failures, empty selections, timeouts, and
manager success cannot establish proof. Archive operational handoff with owner,
limits, recovery contacts, residual units, and rollback version. These commands
exercise existing routes. Repeat through the scoped commands once 2.2.2 defines
them for 2.2.3 acceptance. Do not credit these receipts as verification of the
Python backend.

## Idempotence and recovery

Use a fresh key on retries and retain prior receipts. Stop new submissions on
uncertainty. The owner inspects the exact recorded name with
`systemctl --user show "$unit"` and invokes the library's
`recover_scope(receipt)` through the documented asynchronous example. Require
confirmed absence or matching held identity before cleanup. Never reset a
pattern or all failures. Escalate unresolved ownership with the receipt intact.
Revert dependent commits newest first after draining owned attempts. Preserve a
matching reader for archived sidecars and restore the previous package pin if
distributed. Planning alone rolls back by reverting the single plan commit.

## Tolerances (exception triggers)

Approved cumulative review limits from the approved implementation base,
measured by additions plus deletions using `git diff --numstat BASE`, exclude
all ExecPlans. Count executable hunks including tests as code, manifest and
lock data as configuration, and prose as documentation. Include generated
changes. No transfers between categories.

- Code allows 8,000 lines in total. The original 3,600 lines for implementation,
  fixtures and tests plus 900 for fault and recovery cases remain the baseline.
  The owner authorized 600 more lines at `99c1209` and a further 900 at
  `02d2add` for review repairs. On 2027-01-02 the owner authorized another
  2,000 lines at `aae2827`, superseding the proposed 6,400-line ceiling.
- Configuration allows 100 lines for dependency and test settings plus 200
  for lock resolution.
- Documentation allows 500 lines for design and guides plus 150 for the
  decision record and examples.

At any limit, new dependency beyond the approved choice, change of public
scope, failed retention premise, or conflict with an invariant, stop, mark
BLOCKED, record affected links, options, and trade-offs, and obtain explicit
owner approval. Reconcile upstream design and evidence before resuming.

## Risks

Fast collection can hide failures. EP-M0 tests retention first. Pipe
backpressure and cancellation can strand work. EP-M2 bounds settlement
independently. Journal permissions and disk exhaustion can erase context. EP-M3
retains partial facts and tests recovery. A host without delegation blocks the
host receipt and cannot qualify by simulation.

## Progress

- [x] 2026-12-19 UTC. Confirmed branch, upstream task state, and design seams.
- [x] 2026-12-19 UTC. Drafted and reviewed the library contract.
- [x] 2026-12-21 UTC. Owner approved implementation.
- [x] 2026-12-21 UTC. EP-M0 demonstrate reference retention.
- [x] 2026-12-21 UTC. EP-M1 validate policy and decisions.
- [x] 2026-12-21 UTC. EP-M2 establish ownership and bounded settlement.
- [x] 2026-12-21 UTC. EP-M3 deliver evidence, documentation, and library smoke
      receipts.
- [x] 2026-12-23 UTC. Completed review repairs through `6ad16fc` and validated
      the full suite, rootless fixture and hosted CI. See Outcomes.
- [x] 2026-12-23 UTC. Applied the subsequent private injection and test
      documentation repairs. Verified all 394 focused cases.
- [x] 2026-12-23 UTC. Replayed onto the Ruff update and aligned rule names.
- [x] 2026-12-23 UTC. Separated receipt and manager authority at `4634fba`.
- [x] 2027-01-02 UTC. Owner approved an 8,000-line cumulative code ceiling.
- [x] 2027-01-02 UTC. Serialized recovery, preserved live escalation, guarded
      Linux tests and corrected ADR layout in `116a266`. Full gates passed.
- [x] 2027-01-02 UTC. Separated file and runtime dependencies, extracted
      capture and event reporting, and checked query effects.
- [x] 2027-01-02 UTC. Narrowed Linux guards after review of `a5a0984`.
      A simulated Darwin collection exposed both missing and excessive skips.
      With a shared per-test marker, eight portable cases passed and 25 skipped
      across the three affected modules. This checks selection on Linux and
      does not establish native Darwin support. All 397 focused cases passed
      on Linux.
- [x] 2027-01-02 UTC. Withheld `os.O_DIRECTORY` and `resource` during the
      non-Linux simulation. Both affected tests failed before the repair.
      Capability checks left six passing and 27 skipped after it. Native
      Windows remains unverified. All 397 focused Linux cases still passed.

## Surprises & discoveries

The EP-M1 suite under automatic xdist parallelism timed out in the existing
Kani degradation test on a loaded host. With four workers and unchanged
timeouts all 4102 tests passed with 27 skips. Use the repository worker
override for remaining gates.

Early container exec could leave the root subtree without controllers. Allow
PID 1 to settle and require effective limits on the reporter. The manager
exposes ControlGroup on Scope. Rocky reports a collision as already loaded. The
first probe checked the wrong interface and the next expected different
wording. Neither disproved retention. Use GetNameOwner directly because
credential inspection raced bus registration. Stock PAM worked unchanged.

CodeGraph semantic queries succeeded, but the workspace reindex timed out after
300 seconds. Reconfirm symbols against the implementation revision before
editing. No alternative code explorer was used.

The RFC baseline predates the surveyed batch code. The current batch already
records invocation timing. Preserve it separately from scope timestamps. Five
requested documents are absent as recorded above.

## Decision log

EP-M2 review confirmed that cancellation could interrupt recovery. Shield
recovery and launch through one settlement path. Bound the synchronous
dbus-next 0.2.3 socket hook with an asynchronous connection on the same loop.
Retest this private hook before any dependency upgrade. The revised production
adapter passed in the container (`/tmp/319ad2`). Collect the history model by
default as well as explicitly. Reject ambiguous receipt flags. A generic
timeout still cannot prove runtime expiry. Require positive journal evidence in
EP-M3.

On 21 December 2026 the owner approved Linux-only dbus-next 0.2.3 (MIT) and the
lock update. Use lazy imports. Replace the disposable host with an isolated
Rocky 10 rootless Podman boot for EP-M0 and EP-M3. Follow guildmaster-rpm at
`d0751f680044d7dd25641df17878b12cde40ea25` for lifecycle and df12-ansible at
`ae9f0b2847d33c96713b28cfe7338335e89a0825` for user manager bootstrap. Run the
reporter in a sibling user service. Missing delegation fails the fixture. A
failed retention premise still stops work. Keep all budgets and later
acceptance boundaries unchanged.

On 19 December 2026 the lifecycle review identified a stale manager and an
unverified helper as separate risks. Require both owner continuity and
membership checks. The verification review separated classification from line
observation and added explicit cancellation and contradictory-status tests. The
owner approved these decisions on 21 December 2026.

## Outcomes & retrospective

EP-M2 added the referenced manager, helper, coordinator, durable identity and
recovery. Seventeen focused launcher, lifecycle and model checks passed. The
model ran 100 histories of up to 40 steps. Removing token validation caused the
foreign stop assertion to fail. The guard was restored. A separate container
check of production code confirmed a five-second runtime, one-second grace, OOM
kill policy, 50 percent CPU, 128 MiB memory and 20 tasks. The launcher returned
zero, the manager reported success and cleanup completed (see `/tmp/319ad1`).
The EP-M3 receipt below supersedes this preliminary probe.

EP-M1 review added typed enums for closed vocabularies. Keep the manager result
open to preserve unknown wire values. Independent infrastructure assertions
brought the focused total to 287 and the suite to 4107 passes.

EP-M1 added checked microsecond budgets, property readback checks, stop
ordering and independent verdicts. Both suites initially lacked the package.
After implementation, 35 policy tests and 247 decision tests passed. Using
nominal runtime broke the stop-clock property at offset and grace one.
Accepting a zero exit with manager timeout broke the otherwise eligible pass
row. Both mutations were reverted before the green run. Real property readback
remains an integration obligation.

EP-M0 began on 21 December 2026. The barrier test first failed to import the
missing prototype. All eight scripted cases then passed. An isolated Python
3.14 client using dbus-next 0.2.3 (MIT) observed both reference methods on
systemd 257. This does not demonstrate retention. The locked environment
installed on Python 3.14.7. The explicit Podman target passed both cases on
Rocky systemd 257-33, Python 3.14.8 and dbus-next 0.2.3. Fixture image ID was
`sha256:01df0504be4d4335d71a3d56ee3785c240212a266902c08904e58e022943b3e4`. The
reporter ran under `user@1000.service` in app.slice with CPU quota
100000/100000, memory 1073741824 bytes and 128 tasks. Manager `:1.1` retained
invocation `d5879a87c07e44a79b0da65b67be7626` for success (launcher 0, active
6324922094357 to inactive 6324922210097 microseconds) and
`e7ba2bf1a9a444ea92cd974f2e9107bc` for timeout (launcher -15, 6324922434271 to
6324925574461). Both rejected collisions with exit 1, preserved identity,
unloaded after unref and allowed fresh unreferenced replacements that also
unloaded. The run log is `/tmp/319real8`. No production manager was used for
these tests.

### EP-M3 acceptance

Review exposed a distinction between an ambiguous recovery and a failed fresh
launch. Preserve the old receipt in the former case and persist the setup error
in the latter. Both regression checks pass. The guide examples now use fresh
paths and independent interpreter namespaces.

The first container deadline case lacked runtime attribution. Bounded journal
collection supplied the exact manager event and the case passed. The first
production collision comparison included a volatile MemoryAvailable counter.
The manager refused the creation and the held invocation survived. Verify
identity, state, result and timestamps separately from live counters. Stale
recovery initially rewrote the receipt. The regression now checks the original
bytes after a refused recovery.

The final explicit targets ran on image
`sha256:d5f8035a8727ae8a8e8a54930a6e208c1852852910cfc498dfacd04da6eb3081` with
systemd 257-33 and Python 3.14.8. Retention passed twice in isolation and again
in the six-case library run. Production held `bb962e0be7e349fd87cef75e6ceb2e32`
through success and `5d1f5432dbe0487a913b0f8d9b4bf926` through timeout. Both
confirmed absence, rejected stale recovery and unloaded the unreferenced
replacement. The four library checks confirmed success, exit seven,
cancellation and deadline expiry with fresh interpreter readback and no
remaining payload. See `/tmp/319final-test-scope-retention` and
`/tmp/319final-test-scope-library`.

All 308 scope tests and three snapshots passed. The publication suite lives
under rust_prover_tools/unittests, correcting the original command. Its 11
tests and nine Verus tests passed. The decision record and design are linked
from the guides. No formal proof changed. Hosted command acceptance and
resource destruction remain outside 2.2.1.

CodeScene flagged branching in launch, settlement, manager decoding, journal
matching and policy readback. Separate those decisions and group the three
optional callback keywords in a typed dictionary. The existing named calls
remain valid. All 349 focused policy and scope checks and six container cases
passed after the change.

The
[first assessment](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7901369943)
identified four coordinator gaps. Six regression cases failed at 22e8784.
Recovery now respects exclusive, directory-synced stop and reset reservations
across a crash at dispatch. A synchronous failure before task creation clears
submission intent. Once scheduled, an ambiguous launch still reconciles. Live
attribution samples a deactivating unit and the watchdog turn before dispatch.
The new histories compare observed calls and causes with the one-dispatch and
first-cause rules through restart, settlement and both stop orders including a
tie. All 322 focused scope tests and three snapshots passed.

The
[second assessment](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7901954341)
confirmed the three runtime fixes. EP-M2 still needed a generated check of the
production transition. The coordinator and the two-name state machine now share
the pure `Progress` decisions for launch, acquisition, absence, active stop and
diagnostic reset. The independent map checks the invocation token, hold and
manager phase on each destructive request. Generated interruptions include
reacquisition after either lost reply. The explicitly selected model and
targeted restart and ordering cases passed together (12 tests including a lost
launch reply).

### Formal review at 686f209

The
[whole-plan assessment](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7902395346)
cleared the four assessment findings at `686f209`. The full local suite passed
4,171 tests with 27 skips. All 26 snapshots passed. The six isolated manager
cases passed again.
[Hosted CI](https://github.com/leynos/rust-prover-tools/actions/runs/50732894610)
and the committed CodeScene comparison passed.

The
[formal review](https://github.com/leynos/rust-prover-tools/pull/319#pullrequestreview-6435311594)
requested changes. At that head the diff from `5debb372` counts 4,461 code
lines including the executable fixture and generated snapshots, 14
configuration lines and 253 documentation lines outside this plan. The
[pre-merge checks](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7858560224)
request a coordinator split, explicit dependencies, manager-owned property
translation, event logging and documentation. These changes and their fault
tests exceed the remaining 39 lines as scoped. The
[capture close failure](https://github.com/leynos/rust-prover-tools/pull/319#discussion_r4997260887)
reproduced with a second flush error. A local prototype passed 11 lifecycle
tests. It remains outside the published candidate pending review repairs.

The
[stop evidence finding](https://github.com/leynos/rust-prover-tools/pull/319#discussion_r4997335784)
requires a decision on the exported request and cause vocabulary. A distinct
evidence reason would let readers distinguish an infrastructure stop from
caller cancellation. Keeping the current enums would require readers to
interpret receipt diagnostics. Prefer the explicit reason, internal dependency
ports and a 5,100-line code ceiling for review repairs. The alternative keeps
the current ceiling and requires agreement on narrower repairs. No increase or
public change has been applied. Retain all other boundaries. Resume only after
the owner decision, then validate, reassess and reconcile all threads.

### Owner decision at 99c1209

The owner approved a 5,100-line code ceiling for review repairs and a distinct
evidence stop reason. Keep injection internal and all other limits unchanged.
Start at 4,461 code lines. Split receipt and cancellation responsibilities,
verify capture close failures and stop attribution, move property translation
to the manager adapter and exercise only disposable rootless Podman managers.

The repair isolates receipt publication and capture closure from cancellation
polling. It preserves the caller's cancellation through a repeated flush
failure. The manager adapter owns property names and controller checks. Bounded
debug fields exclude payloads and private identifiers. The minimal container
tree now includes the existing observability module. No dependency or host
configuration change is needed.

The repair at `bbcda24` used 5,091 of 5,100 code lines, 630 above the
pre-review count. Configuration remains at 14 lines. Guide and design changes
use 336 of 650 documentation lines. Counts include the executable fixture, all
generated snapshots and both sides of edits against `5debb372`. The storage
tests share a receipt fixture to avoid duplicating its schema. Keep the three
existing snapshots and the public callback boundary intact.

The two isolated retention cases and six production library cases passed in
5.53 and 11.35 seconds respectively on the same Rocky image. The 12 selected
history and restart checks passed. The stop tests distinguish cancellation from
evidence loss, round-trip the new reason, retain a prior runtime cause and
preserve a verifier failure. The capture regression now includes an error on
close. The log test rejects private payloads, unit names, paths and tokens.

The
[follow-up assessment](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7909775535)
identified three gaps. Four regressions failed before repair. Calling recovery
to stop an active attempt expresses caller cancellation. Failure to establish
consent while gathering identity or settings evidence uses the evidence reason.
Both preserve prior requests and causes. No new public reason is needed.
Priority preflight now recognizes effective and ambient `CAP_SYS_NICE` and
reports `execution: PriorityDeniedError` without serializing exception
messages. The helper still applies the setting before consent. The
[Linux priority](https://man7.org/linux/man-pages/man2/getpriority.2.html) and
[capabilities](https://man7.org/linux/man-pages/man7/capabilities.7.html)
manuals explain why a limit alone is insufficient.

To retain complete records within the ceiling, the three normalized JSON
snapshots now print one top-level field per line. A parsed comparison verified
all three records before updating the recovery expectation. Only the recovered
interruption flag, stop request and cause changed. Code now uses 5,096 of 5,100
lines, including fixtures and snapshots. No budget transfer was made. All 334
focused tests passed with warnings treated as errors, including the three
snapshots. The isolated retention and library targets passed all two and six
cases respectively.

The
[next assessment](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7910347112)
confirmed the three repairs and identified capability loss during exec. A
public-API regression observed `ConnectionError` when the scripted helper lost
permission. The authenticated channel now carries a distinct priority denial
before consent. The helper waits for channel closure under its existing timeout
to avoid racing launcher exit. The tests share the library wire fixture and
model effective-only loss, retained ambient capability, preflight refusal and
finite and unlimited soft limits. They exercise the real helper protocol with a
scripted priority syscall and verify whether the payload ran. Cumulative code
expenditure is 5,098 of 5,100 lines.

### Further review boundary at 0ee26b1

The
[whole-plan assessment](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7910756583)
confirmed the priority fix.
[CI](https://github.com/leynos/rust-prover-tools/actions/runs/50790719749)
passed. The local suite passed 4,186 tests with 27 skips and 26 passing
snapshots. Both real retention cases and six library cases passed again under
rootless Podman. CodeScene found no new issues and local CodeRabbit reported
zero findings. Capability transfer itself was simulated in the public API
tests. No host manager or host configuration was used.

The
[review index](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7902749643)
records 14 resolved and five outstanding threads. The
[pre-merge reconciliation](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7910850002)
withdrew the replay objection and confirmed user and developer documentation
and observability. Retain the raw result and command contracts. Keep one
connection-bound coordinator so cancellation cannot transfer authority.

The remaining requests require scripted bus sender and error cases, isolated
controller reads, internal launch, storage and environment seams, a closed
action type, adapter classification, test grouping and structured docstrings.
The earlier 5,100-line ceiling left two lines. The proposed 5,500-line ceiling
was never adopted.

### Authorized budget exception at 02d2add

The owner raised the cumulative code ceiling from 5,100 to **6,000 lines** for
PR #319. This clears the budget block and leaves **902 lines available** for
the outstanding review work. Spend only what the repairs require. Configuration
and documentation limits, internal dependency injection, the rootless Podman
boundary and all other stop conditions remain unchanged.

#### Expenditure at approval

Reproduce the count with `git diff --numstat 5debb372 02d2add`. Add both
columns for each path and exclude ExecPlans. Count Python docstrings with their
modules. The following rows are disjoint.

| Code area                                          | Lines     | What the change covers                                                          |
| -------------------------------------------------- | --------: | ------------------------------------------------------------------------------- |
| `rust_prover_tools/scopes/`                        | 2,112     | Policy, consent, manager ownership, execution, recovery and evidence            |
| `tests/scopes/` excluding snapshots                | 2,521     | Scripted faults, generated histories, public API scenarios and isolated probes  |
| `rust_prover_tools/unittests/test_scope_policy.py` | 133       | Limit validation, readback and escalation timing                                |
| `tests/scopes/__snapshots__/`                      | 97        | Three complete normalized receipt comparisons                                   |
| `scripts/scopes/` and `Makefile`                   | 208       | Disposable image, fixture lifecycle, offline failure tests and explicit targets |
| `tests/test_kani_snapshot_publish_machine.py`      | 27        | Separate test-only correction to the draft-publication oracle                   |
| **Total code**                                     | **5,098** | **902 remaining**                                                               |

The manifest used 3 of 100 lines and the lockfile used 11 of 200. Guides,
design, examples and the decision record used 351 of 650 documentation lines.
No costs moved between categories.

Code grew from 4,461 lines at `99c1209` to 5,091 at `bbcda24`. The 630-line
increase covered the evidence stop distinction, capture closure, adapter
boundaries, diagnostics and regression coverage. Recovery intent and priority
checks brought the total to 5,096 at `36d25b3`. Helper-side priority denial
brought it to 5,098 at `0ee26b1`. These are changes in the cumulative diff
against the same base. Summing individual commit sizes would count rewritten
lines repeatedly. The new 900-line extension was unspent at approval.

#### Reuse and scope control

- Both prover shapes use one coordinator and one recovery path. The generated
  histories exercise the production `Progress` decisions while keeping the
  manager oracle independent so that it can detect incorrect decisions.
- The launcher reuses Cuprum, `LaunchCommand`, `PidRecorder` and `PipeDrain`.
  Journal reads use `CommandSpec` and `run_command`. Diagnostics use the
  existing `log_event` and `operation_span` helpers. The pinned, lazily loaded
  dbus-next client handles the wire protocol. Custom code keeps the manager
  owner and live reference bound to one connection.
- Retention and library checks share the same rootless fixture and existing
  Make, uv and pytest tooling. The fixture adapts the guildmaster-rpm lifecycle
  and only the df12-ansible user-manager bootstrap. No extra test framework,
  host provisioning or second systemd environment was introduced.
- Storage tests share a receipt fixture. Priority cases reuse the library
  manager fixture and real consent channel. Compact snapshot formatting
  preserved every field, verified by comparing parsed JSON before changing the
  recovery expectation.
- Keep the remaining changes focused on the reconciled findings. Preserve
  one owner for consent and settlement. Leave CLI integration and hosted
  consumer acceptance to 2.2.2 and 2.2.3. Recount against the same base after
  each repair and record changes in expenditure here.

### Review repairs after 1f78e37

The owner resumed delivery under the 6,000-line ceiling. The five remaining
inline requests cover module and API documentation and test grouping. The
pre-merge review also requires direct bus error and sender tests, isolated
controller reads and private seams for launch, receipt and environment inputs.
Keep a single coordinator responsible for the reference across cancellation.
Use closed actions and classify manager observations at the adapter while
retaining the raw result in receipts.

Two controller tests failed without the private cgroup root. With the new
inputs, 344 scope tests passed including three snapshots. Scripted replies
exercise sender, method, error and owner checks. Temporary directories cover
delegation and present or unavailable memory samples without host reads. The
shared script installs the same private ports for launch and recovery. Grouping
the existing tests preserves their helpers and avoids duplicating the
coordinator. The new action enum also replaces string comparisons at dispatch.

The comparison against `5debb372` now counts 5,491 code lines, leaving 509. The
increase of 393 lines comprises 268 production lines including docstrings and
124 test lines. Documentation uses 358 lines and configuration uses 14.

The first full run passed 4,195 tests and 26 snapshots. All 27 skips were in
Kani suites. The rootless retention and library targets passed two and six
cases respectively. Local review caught a misleading description of priority
handling. The helper applies priority before requesting consent. Clarified that
order and which peer verifies membership without changing the protocol.

The
[assessment of ef93f31](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7913422984)
confirmed the new tests and internal boundaries. The remaining review
corrections describe the waiting module arguments, recovery of cleaned and
malformed records, constructor defaults and the five action return types. These
docstrings add 37 code lines, bringing expenditure to 5,528 of 6,000 with 472
available. The other categories are unchanged. The
[CI run for ef93f31](https://github.com/leynos/rust-prover-tools/actions/runs/50808248448)
passed. The corrected candidate requires fresh validation and assessment.

The
[pre-merge follow-up](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7913488360)
also required a lookup mismatch test and deterministic launcher time. The
first test confirms that a changed owner permanently revokes dispatch even if
the old name returns. The three handshake cases initially rejected the clock
argument. They now reuse the supervision `Clock` protocol and `SystemClock`
implementation through the internal launcher. Observed lines carry the injected
UTC time and three seconds of elapsed time. All 15 focused bus and launcher
tests passed. CodeScene flagged five launcher arguments and a complex handshake
test. Pairing the line receiver with its clock keeps four arguments. A separate
assertion checks both timestamps on each observed line. All 345 focused tests
passed including three snapshots. Relative to `d907b86`, the changes add nine
production lines and 38 test lines. Cumulative expenditure is 5,575 code lines
with 425 remaining, 358 documentation lines and 14 configuration lines.

### Formal review of 49f0b90

The
[resumed review](https://github.com/leynos/rust-prover-tools/pull/319#pullrequestreview-6451765229)
identified two additional faults. A runtime message followed by 40 kills lost
its cause. An observer failure during collection vanished when the older record
replaced the newer one. Both failed before repair. The supplemental lookup is
exact, bounded and identity checked. The returned journal fields merge into the
live record. A failed supplemental command also lost the first read's kill
evidence in a negative control. The truncated tail now survives that failure.
Foreign invocation messages cannot establish expiry.

Launch and settlement now operate on the same coordinator in separate modules.
Cancellation uses a recovery flag independent of the capture stream. Preserve
the public receipt and project decisions through `Outcome`. Removing public
fields would break recovery callers. Keep constructor checks for finite budgets
and combined deadlines, with CPU conversion for readback only in manager
settings. Existing policy tests require pre-launch rejection.

The 392 focused scope and policy cases passed, including three snapshots. Tests
now cover manager OOM attribution without resource exhaustion, phase and result
mappings, invalid attempts, immutable environment values, injected time and the
order of watchdog, runtime and stop observations. Reusing the scripted manager
and the bounded journal reader limits duplication. CodeScene flagged mean
complexity in execution and journal handling. Separate helpers now isolate
interruption publication, member checks and bounded query construction. The
watchdog tests reuse the manager call transcript instead of wrapping dispatch.
Relative to `49f0b90`, production including docstrings grew by 229 lines and
tests by 176. The cumulative code count is 5,980 of 6,000 with 20 left.
Documentation uses 377 lines and configuration remains 14 lines.

The local review found that expiry of the shared timeout could still erase the
tail. A delayed second query reproduced the lost escalation. The first extract
now returns to the event loop before the second worker starts, under the same
two-second deadline. All 23 evidence tests passed after repair.

### Session contract clarification

At `74ff194`, 4,206 tests passed with 27 Kani skips and 26 passing snapshots.
Both rootless targets passed all eight cases.
[Hosted CI](https://github.com/leynos/rust-prover-tools/actions/runs/50955187087)
passed. The
[pre-merge reconciliation](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7934815414)
confirmed the test and architecture repairs at source level, including the
separate receipt and outcome contracts. The
[whole-plan assessment](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7934777644)
requested structured documentation for session closure and absence checks.
Document handle invalidation, idempotent disconnect and lookup errors. Removing
redundant protocol ellipses and naming the controller path keeps the module at
400 lines. This adds ten net code lines, bringing expenditure to 5,990 of
6,000. Documentation and configuration totals are unchanged.

### Preserve the newest manager observation

The
[review of 787084f](https://github.com/leynos/rust-prover-tools/pull/319#discussion_r5023126814)
exposed a lost kill notice after a runtime notice and 31 unrelated rows. The
regression failed with `lost escalation`. Read newest first and restore
chronological order after filtering, including when supplementing the tail.
Optional read failures now log their category. All 394 focused tests passed.

Keep the approved command, path and receipt contracts. Project the immutable
receipt through all 240 decision cases without adapter imports. Apply
classified observations in the receipt. Successful absence queries leave
session and bus authority intact. Owner loss still invalidates the bus. Inject
controller reads through the existing private ports. Keep reference acquisition
with the connection owner and reuse the receipt, settlement and journal
boundaries. Sharing the receipt fixture and failed-command stream test and
using direct defaults for stable ports limits the net increase to eight code
lines. The cumulative expenditure is 5,998 of 6,000 code lines, 385 of 650
documentation lines and 14 of 300 configuration lines.

### Isolate receipt decisions from adapter imports

At `0f67ca2` all gates passed with 4,207 tests, 27 skips, 26 snapshots and
eight isolated cases. The
[assessment](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7966337640)
and
[architecture review](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7966435465)
identified a transitive import through the package initializer. Checking
`sys.modules` before receipt recovery failed in a fresh interpreter. Use the
parent package's lazy attribute pattern for the two lifecycle exports. The same
check now passes. A fresh process ran all 240 projection cases from
`test_decisions.py` via `runpy.run_path` without loading lifecycle, launcher,
storage or journal. All 394 focused cases passed. Sharing the row and byte
boundary stream and reusing the recovery subprocess limits the increase to one
code line. Totals are 5,999 of 6,000 code lines, 388 of 650 documentation lines
and 14 of 300 configuration lines.

### Private execution inputs and review status

The
[assessment](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7967193705)
confirmed EP-M0 through EP-M3 and both earlier architecture repairs at
`6ad16fc`. Full gates passed with 4,207 tests, 27 skips, 26 snapshots and eight
isolated cases.
[CI](https://github.com/leynos/rust-prover-tools/actions/runs/51162951119)
passed. The
[next review](https://github.com/leynos/rust-prover-tools/pull/319#pullrequestreview-6481981767)
requested structured boundary test documentation and narrower effect inputs.

The 394 focused cases passed before refactoring. Changing tests first exposed
39 failures before wiring the private ports. Scripted launches and recovery now
supply their own ports behind unchanged public functions. Inject capture,
priority observations, controller roots and the journal runner. The receipt
owns publication and event logging. Journal merging and reset take only the
receipt and required authority. Keep one connection owner through cancellation.
Keep the raw outcome and receipt contracts, immutable command snapshot and
single request promotion function. The fresh interpreter also checks that
pathlib, systemd, dbus-next and supervision stay unloaded.

All 394 focused cases passed again. Removing global patches, the file-open
forwarder and duplicate publication methods offsets the new seams and parameter
documentation. CodeScene flagged five launch arguments. Grouping priority with
the existing launch inputs keeps four arguments. The 394 cases passed again.
The lint gate caught an implicit process status encoding. Restore explicit
ASCII decoding with replacement for non-ASCII names. The net reduction of four
code lines brings totals to 5,994 of 6,000 code lines, 388 of 650 documentation
lines and 14 of 300 configuration lines.

### Reconcile the current Ruff rules

All local gates at `5420e04` passed, including 4,207 tests with 27 skips, 26
snapshots and eight isolated cases. The
[hosted lint run](https://github.com/leynos/rust-prover-tools/actions/runs/51372128539)
tested the merge with `2fa279c`, which upgraded Ruff to 0.17.8. The 24 commits
after `5debb37` replayed without conflicts. Only the surrounding Ruff rule
names in the project configuration differed in the range comparison. The
replayed tree matched the hosted merge tree exactly. The new locked Ruff
reproduced nine renamed-rule errors. Updating those nine rule names preserved
the exception boundaries and rationales. The focused check passed. Accounting
against `2fa279c` still gives 5,995 code, 388 documentation and 14
configuration lines. The prior recovery refs remain under
`refs/recovery/319-5420`.

### Separate the receipt from manager authority

At `185f72a`,
[CI](https://github.com/leynos/rust-prover-tools/actions/runs/51381557033) and
all local gates passed with 4,207 tests, 27 skips, 26 snapshots and eight
rootless cases. The
[assessment](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-8000484732)
and
[architecture reconciliation](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-8000544967)
confirmed the two warnings were addressed and requested a separate receipt.

Replace inheritance with one receipt held by the coordinator. Publication,
request recording and terminal harvesting accept the receipt independently of
the connection owner. Reaping receives only the receipt, launcher and deadline.
The coordinator retains the manager connection and held reference. The focused
query test failed on the old constructor and passed after the split. All 394
focused cases passed. Sharing the reap result update and removing redundant
factories kept the increase to four lines. Totals against `2fa279c` are 5,999
of 6,000 code lines, 388 of 650 documentation lines and 14 of 300 configuration
lines.

### Budget stop after formal review of 4634fba

The
[assessment](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-8001435275)
confirmed all four milestones and the previous three repairs.
[CI](https://github.com/leynos/rust-prover-tools/actions/runs/51387707088)
passed. The subsequent
[formal review](https://github.com/leynos/rust-prover-tools/pull/319#pullrequestreview-6492157596)
identified three open threads. These findings still require regression tests.

- [Live escalation](https://github.com/leynos/rust-prover-tools/pull/319#discussion_r5043013984).
  Live collection copies only stop attribution. Preserve positive kill evidence
  when a later read fails or omits it, within the existing byte and row caps.
- [Concurrent recovery](https://github.com/leynos/rust-prover-tools/pull/319#discussion_r5043013992).
  Atomic replacement alone permits stale publication. Prefer serializing
  recovery from load through final publication using a stable lock independent
  of the replaced file. Avoid blocking the event loop. A generation check would
  also need atomic exclusion between checking and replacing. Exercise
  overlapping recoveries without replaying destructive calls.
- [Linux guard](https://github.com/leynos/rust-prover-tools/pull/319#discussion_r5043014002).
  Apply the existing platform boundary to the review tests.

Reconcile the
[saved checks](https://github.com/leynos/rust-prover-tools/pull/319#issuecomment-7858560224)
for receipt and port responsibilities, query effects, event coverage and ADR
layout. Preserve private injection and the disposable rootless Podman boundary.

Against `2fa279c`, production uses 2,716 lines, tests 3,075 and other code 208,
totalling 5,999 of 6,000. Documentation uses 388 of 650 and configuration 14 of
300. The one remaining code line triggered the budget stop. The initial
request for 6,400 lines was superseded by the decision below.

### Authorized budget exception on 2027-01-02

The owner raised the code ceiling from 6,000 to **8,000 lines**. This clears
the budget stop. The scope, dependency approvals, rootless Podman boundary,
other budgets and stop conditions remain unchanged.

At checkpoint `aae2827`, the diff against `2fa279c` consumed 5,999 lines. The
exception leaves **2,001 lines available**. None of the increase has been
spent. The figures below count additions and deletions once across the branch
diff, so successive revisions of a line do not inflate the total.

| Code area                 | Lines | Purpose                                                                             |
| ------------------------- | ----: | ----------------------------------------------------------------------------------- |
| Production library        | 2,716 | Policy, launch consent, manager ownership, evidence, settlement and recovery        |
| Scope tests and snapshots | 3,048 | Scripted faults, decision cases, restart histories and isolated real-manager probes |
| Existing publication test | 27    | Correct the draft-publication oracle                                                |
| Fixture scripts and image | 199   | Rootless provisioning, isolation checks, cleanup and offline failure tests          |
| Makefile                  | 9     | Explicit integration targets                                                        |
| Total                     | 5,999 | 2,001 lines remain                                                                  |

Documentation remains at 388 of 650 lines and configuration at 14 of 300. The
ExecPlan itself is excluded.

We reused the supervision command and output types, the bounded command runner
and dbus-next for the wire protocol. One receipt projects into the same outcome
model for live and recovered attempts. The scripted manager serves launch,
cancellation and restart tests. One parameterized decision table checks all 240
cases and their receipt projections. The existing recovery subprocess also
checks import isolation. The two integration targets share the Podman fixture
and use Make, uv and pytest.

The private ports replaced global file and process patches. Removing the
file-open forwarder and duplicate publication methods helped reduce the private
injection repair from 5,999 to 5,995 cumulative lines. Separating receipt state
from manager authority then cost four net lines. Keep the remaining allowance
for demonstrated review needs and their regressions.

### Review repairs on the current target

On 2027-01-02 all 28 commits replayed from `2fa279c` onto `a4bc554` without
conflicts. The resulting tree matched the independent Git merge tree. The new
locked environment includes Cuprum 0.2.0b3. The competing recovery test
observed a premature load and all three watchdog histories lost a live kill.
After adding directory locking and retaining one bounded positive sample, 395
focused tests passed. Applied the Linux guard to review tests and moved the
ownership ADR under `docs/adrs`. The real-manager boundary is unchanged.

At `116a266`, full gates passed with 4,208 tests, 27 skips, 26 snapshots and
all eight real-manager cases in rootless Podman. The subsequent refactor keeps
the manager and process operations out of the receipt. The file operations own
deadline conversion. Capture and redacted events share a reporting module. The
wire protocol now documents errors beside the bus implementation. Changing the
private interfaces in tests first produced 26 failures. All 397 focused cases
then passed, including explicit checks of read-only queries, capture failures
and recovery and journal diagnostics.

Against `a4bc554`, production uses 2,822 lines, scope tests 3,205, the
publication test 27 and fixture scripts and Makefile 208. The total is 6,262 of
8,000 lines, an increase of 263 since approval. Documentation uses 406 of 650
lines and configuration 14 of 300. Reusing the watchdog histories, recovery
script and bounded journal reader avoided a second backend or test harness. No
new dependencies were required.

## Revision note

2027-01-02. Added four lines to check for directory sync and resource support
with existing pytest helpers. No new dependencies or platform adapters.

2027-01-02. Corrected the prior total to 6,242 including the seven lines
omitted in the previous breakdown. Sharing the Linux marker added 16 net lines
across three suites. No production code changed in this repair.

2027-01-02. Recorded the recovery and journal fixes, the private port split and
the supporting validation on the updated base.

2027-01-02. Recorded the authorized 8,000-line ceiling, expenditure and reuse
decisions. The open review findings still require validation.

2026-12-24. Recorded the Ruff reconciliation, receipt split and budget stop
after the new formal review. Approval of the implementation remains in force.

Initial draft incorporates the Wyvern survey and community review. The first
implementation decision depends on real reference retention.

[supervision]: ../kani-supervised-execution.md
[snapshot]: kani-monthly-snapshot-distribution.md
[dev]: ../developers-guide.md
[users]: ../users-guide.md
[d6]: ../kani-snapshot-distribution-design.md#d6-evidence-and-operational-handoff
[bus]: https://man7.org/linux/man-pages/man5/org.freedesktop.systemd1.5.html
