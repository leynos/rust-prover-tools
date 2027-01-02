# ADR 0001: Own scoped proof invocations through a persistent manager reference

## Status

Accepted. One persistent user-manager reference owns each selected proof
invocation through bounded settlement and identity-checked recovery.

## Date

2026-12-21.

## Context and problem statement

A proof process can outlive its launcher while systemd applies a runtime limit
or stop grace to its scope. The reporter must retain evidence and avoid
stopping a replacement unit after a name is reused. A one-shot `systemd-run`
call cannot hold a reference while the reporter observes the terminal result.

## Decision

Use an explicitly selected Python library backend with one persistent
asynchronous user-bus connection per attempt. Pin the manager's unique bus
owner. Persist a fresh unit name and ownership token before launch. A small
helper waits in the scope until the reporter verifies its peer credentials,
scope membership, manager identity, and effective policy. The reporter holds a
unit reference through terminal evidence capture and releases it after cleanup.

Keep the verifier verdict, launcher status, manager result, stop cause, journal
observations, and cleanup outcome separate. Require positive per-unit journal
evidence to attribute runtime expiry or kill escalation. Persist a versioned
receipt and let recovery proceed only when it can reacquire and verify the
recorded identity.

The backend is exposed as a Python API. Existing Kani and Verus command
selection and accounting are outside this decision and remain later integration
work.

## Consequences

The Linux implementation depends on `dbus-next` and systemd user-manager
delegation. The asynchronous connection currently adapts the pinned client's
private socket setup hook, so client upgrades require a connection regression
test. A reporter connection loss drops the reference while systemd's runtime
limit and stop grace continue to bound the workload.

Real manager checks run in an isolated rootless Podman systemd container.
Production host cgroup and manager configuration are not changed. The host
still needs rootless Podman and sufficient delegation to run the fixture.
