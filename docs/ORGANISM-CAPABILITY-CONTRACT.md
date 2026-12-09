# Organism contract: capability invariants independent of repository count

Status: proposed architecture contract. This document does not claim that the full implementation or conformance suite already exists.

## Goal

The system is a dynamically changing set of components. Repository count, names, and topology are inventory data, not product requirements. The stable product is the set of externally observable capabilities and safety invariants.

A component may be added, removed, replaced, split, or consolidated. Such a change is acceptable only when required capabilities remain available or the change explicitly declares and approves a capability migration.

## 1. Capability catalog is the source of truth

Each capability has a stable, namespaced identifier and a versioned contract:

- `capability_id`
- `contract_version`
- owner and supported implementations
- inputs, outputs, error semantics, timeout and retry semantics
- authorization requirements and trust boundary
- required evidence and executable conformance probes
- criticality and allowed degraded modes

Do not use repository name, workflow filename, or claim numeric ID as the capability identity. Those are implementation locators and may change.

## 2. Runtime graph, not just repository graph

Represent observed execution as typed edges:

`trigger -> workflow -> job -> step -> script -> process/API/event -> consumer -> effect`

Every edge records source commit SHA, caller identity, target identity, contract version, timestamp/run ID, outcome, and evidence locator. Distinguish:
- declared edge (configuration says it may happen);
- observed edge (runtime telemetry proves it happened);
- verified edge (observed behavior satisfies the versioned contract).

A `uses:` reference alone proves only a declared workflow dependency. It does not prove execution or successful behavior.

## 3. Evidence and verdict rules

Every PASS must reference fresh, primary evidence that proves the exact capability assertion. Evidence is bound by a composite identity:

`capability_id + contract_version + subject_repo + subject_sha + workflow_ref + run_id + run_attempt + probe_id`

Numeric claim IDs and filenames are metadata only. Historical results may be retained as history but cannot satisfy a current-run requirement.

Verdicts:
- PASS: required probe ran against the declared subject SHA and independently verified the expected behavior.
- FAIL: probe ran and demonstrated a contract violation.
- UNVERIFIABLE: required environment, permission, dependency, or evidence is absent.
- DRIFT: implementation or documentation conflicts with the versioned contract.
- NOT_APPLICABLE: explicitly justified by a reviewed capability mapping; never inferred from missing files.

No status is upgraded by analogy, carry-forward, inventory totals, or a successful unrelated smoke test.

## 4. Lifecycle invariants

### Add component
A component is admitted only after it declares capabilities, trust boundaries, dependencies, health probes, and evidence exporters. Run compatibility probes against existing consumers before activation.

### Remove component
Before removal, compute reverse runtime dependencies and identify alternate providers. Removal is blocked if it removes the last provider of a required capability without an approved migration.

### Replace or upgrade
Run old and new implementations against the same contract test vectors. Require compatibility or an explicitly versioned breaking change. Record the implementation transition and rollback target.

### Degraded operation
Define criticality and fallback per capability. A component outage must produce a bounded, observable degraded state—not a false healthy status. Recovery must be probed end-to-end.

## 5. Security and provenance

- Pin executable dependencies by immutable commit or digest where practical.
- Record both caller SHA and the exact SHA of fetched/executed shared code.
- Separate integrity checksums from digital signatures.
- Sign attestations only with protected keys; verify against independently distributed trust roots.
- Enforce least privilege, explicit audience, expiry, replay protection, and fail-closed authorization.
- Treat external dispatch, subprocess, downloaded code, HTTP, WebSocket, and artifact consumption as runtime edges.

## 6. Required platform-level conformance suite

The suite must be repository-count agnostic and test at least:

1. Discovery: new component is found without hard-coded repository totals.
2. Identity: rename/move does not create a new capability or misattribute evidence.
3. Add/remove: capability coverage remains stable through provider replacement.
4. Contract compatibility: producer and consumer agree on schema and error semantics.
5. Runtime trace: declared calls are distinguished from observed calls.
6. Freshness: stale evidence cannot produce current PASS.
7. Provenance: caller and executed shared-code SHAs are independently checked.
8. Authorization: unauthorized API and WebSocket actions are rejected.
9. Resilience: timeout, retry, reconnect, duplicate delivery, and partial outage behavior are bounded and tested.
10. Recovery: a failed capability returns to healthy only after a fresh end-to-end probe.
11. Scale: discovery and verification work with arbitrary component counts and pagination.
12. Auditability: each verdict can be reproduced from immutable run artifacts and exact commands.

## 7. Rollout sequence

1. Publish capability schema and stable identity rules.
2. Map existing high-criticality functions to capabilities; do not bulk-convert every repository first.
3. Instrument runtime edges at shared execution boundaries (workflow dispatch, HTTP clients/servers, subprocess, WebSocket, artifact fetch).
4. Build a verifier that consumes traces and runs contract probes.
5. Gate only capabilities with complete probes and primary evidence; keep incomplete coverage explicitly UNVERIFIABLE.
6. Expand coverage by risk and dependency centrality, not by repository count.
7. Add/remove/replace simulation to CI before making topology changes routine.

## Acceptance criterion

The system passes when a controlled test can add, remove, and replace components while the required capability contracts remain satisfied, all changes are traceable to immutable evidence, and any broken capability is detected as such. A repository inventory is supporting metadata—not the acceptance result.
