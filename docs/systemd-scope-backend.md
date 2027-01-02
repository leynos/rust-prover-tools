# Shared systemd scope backend

## Purpose and scope

The backend runs one caller-selected command in a temporary systemd user scope.
It keeps the reporter outside the scope so the reporter can collect evidence
after systemd stops the payload. This library supplies an invocation boundary.
It does not configure repository budgets, select proof files, or change
existing CLI routes.

The Linux-only asynchronous client in `scopes.bus` loads lazily.
`pyproject.toml` and `uv.lock` pin `dbus-next==0.2.3`. Recheck connection
shutdown and reference retention on Python 3.14 before changing the pin.

## Ownership and release

Each attempt receives a fresh unit name and a random ownership token stored in
a private receipt before launch. The launcher creates the scope and waits in a
minimal helper. A persistent asynchronous user-bus connection pins the
manager's unique owner. The reporter acquires a reference, checks the token,
invocation identity, active state, effective policy, and helper cgroup, then
releases the helper once.

One coordinator holds the same connection from consent through settlement.
Splitting those steps between independent owners would let cancellation
interrupt the transfer of a live reference. The coordinator can instead finish
cleanup with the authority it acquired before releasing the helper. Private
adapters let tests substitute launch, storage and environment inputs without
giving public callers control over identity checks.

A manager owner change invalidates the connection. Stop and reset operations
recheck identity while the reference is held. An unknown reply is not evidence
that the unit is absent. Routine attempts request collection. Diagnostic
attempts can retain a failed unit until evidence has been captured and reset.

The execution module launches the helper and controls consent. Settlement
handles stop, reset, reaping and release. Both operate on the same coordinator.
Cancellation takes an explicit recovery flag, so a failed capture cannot turn
an evidence error into a caller cancellation. Relative settlement timeouts
share one injected monotonic deadline.

## Policy and result

Runtime and stop grace are finite positive microsecond values. Optional CPU,
memory, swap, task, and I/O controls require delegated controllers. Nice is
applied to the payload helper. The library rejects unsupported settings before
consent and does not fall back to an uncontained process.

A priority capability observed in the reporter can disappear during exec. After
peer authentication the helper applies the requested nice value. A denial sends
a distinct response on the private channel and waits for closure so launcher
exit cannot hide the diagnostic. Only the ready response can lead to consent. A
refusal records `execution: PriorityDeniedError`.

Caller status, verifier verdict, manager result, stop request, attributed
cause, and cleanup confirmation remain separate. A pass requires verifier
success, manager success, caller status zero, confirmed cleanup, and no stop or
setup veto. Missing terminal evidence is an infrastructure failure. A verifier
failure remains the primary result when capture or cleanup also fails.

If evidence collection fails and the reporter requests a stop, the receipt
records `Request.EVIDENCE`. Its first cause is `Cause.EVIDENCE` unless a prior
event already explains termination. This is an infrastructure failure. A caller
cancellation records `Request.CANCEL`. Neither request changes the raw process
status or manager result.

Journal evidence is restricted to the exact unit and attempt window and is
bounded by bytes and time. Runtime expiry requires a positive runtime-limit
record. Kill escalation requires a positive kill record. Silence, generic
timeout, and job OOM counters do not establish attribution.

Read the tail newest first so the overflow row cannot displace the final kill
notice. Present the matched messages in chronological order. The journal
adapter recognizes manager text. The receipt combines the classified runtime
and kill observations with existing stop evidence. A failed read logs only the
stage and exception category.

If per-process kills fill the journal tail, a second query selects the exact
runtime message within the same overall timeout. Both reads check identity and
time. The retained extract still fits 32 rows and 16,384 bytes. A failed
supplemental command leaves the truncated tail intact. Settlement merges only
journal observations so that concurrent output errors survive.

## Receipt and recovery

Importing the decision and receipt types leaves the execution adapters
unloaded. The package resolves `run_scoped` and `recover_scope` on access.

`ScopeEvidence` is the public receipt record. Its `outcome` property projects
the decision inputs into `Outcome`, which has no schema version, paths, boot
identifier or journal text. Callers need those fields for recovery and
inspection. Storage validates the version and restores typed values before the
projection. Keeping the record separate from the decision avoids a second copy
of every receipt field.

The private `scope.json` sidecar is versioned. It records attempt and unit
identity, policy, boot and monotonic times, capture path, caller and manager
results, stop evidence, and cleanup state. Publication syncs the temporary file
before replacement and syncs the directory after replacement. If directory sync
fails, the new receipt may already be visible but durability is unconfirmed.

`recover_scope` reads the receipt and reacquires the manager reference only
when the recorded identity matches. It never replays launch, stop, or reset
after ownership becomes unknown. Keep unresolved receipts for operator
inspection.

Recovery holds an advisory lock on the stable attempt directory from load
through final publication. Locking the replaced receipt inode would leave later
callers free to race on its successor. Non-blocking attempts yield to the event
loop for up to 30 seconds. Cancellation releases the lock after shielded
settlement. Live and terminal reads share one evidence merge that retains a
positive kill sample without combining overlapping extracts.

The reporter emits
[structured events](developers-guide.md#shared-systemd-scope-backend) for live
diagnosis. Only the synced receipt and its adjacent dispatch markers survive a
reporter restart as recovery inputs. A debug event cannot establish that the
manager received a stop or reset.

## Verification boundary

The deterministic model checks action histories against an independent manager
map. Scripted tests cover cancellation, lost acknowledgements, stale identity,
capture faults and repeated recovery. Real manager acceptance uses the
disposable rootless Podman fixture, with its own Rocky systemd user manager,
bus, journal and delegated controllers. `make test-scope-retention` checks the
retention premise. `make test-scope-library` checks the production library.

The fixture verifies private PID and cgroup namespaces, SELinux confinement,
unprivileged user-manager readiness, and effective reporter limits. Missing
delegation is a fixture failure. No production host configuration or host
systemd manager is used.
