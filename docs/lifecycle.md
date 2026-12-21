# Open Decision Receipt Lifecycle

The canonical ODR lifecycle connects institutional authority to verified execution. It separates preparation, the consequence boundary, result observation, reconciliation, and sealing so that authorization is not confused with execution or evidence.

A bounded authorization is single-use in the reference lifecycle. Successful consequence records when and by which execution hash it was consumed; reuse requires a new receipt lifecycle. Sealing is a Consequence Commit, not permission to promote the result into reusable knowledge.

```mermaid
stateDiagram-v2
    [*] --> Observed
    Observed --> Proposed
    Proposed --> Mandated
    Mandated --> Authorized
    Authorized --> Prepared
    Prepared --> PreCommitVerified
    PreCommitVerified --> Committed
    Committed --> ResultObserved
    ResultObserved --> Reconciled
    Reconciled --> Sealed
    Sealed --> [*]

    Proposed --> Held
    Proposed --> Rejected
    Mandated --> Expired
    Mandated --> Revoked
    Authorized --> Revoked
    Prepared --> Cancelled
    PreCommitVerified --> Rejected
    Committed --> PartialEffect
    ResultObserved --> ResultUnknown
    Reconciled --> Compensated
    Reconciled --> Rejected
    Sealed --> ReopenEvent
    ReopenEvent --> ChildLifecycle
```

## Canonical states

| State | Meaning |
|---|---|
| `Observed` | A need, risk, or signal is captured. Observation grants no authority. |
| `Proposed` | A bounded route or action is described. Proposal grants no authority. |
| `Mandated` | A named authority establishes purpose, scope, risk ceiling, conditions, and evidence obligations. |
| `Authorized` | Current policy and approval state permit a concrete actor to prepare one bounded attempt. |
| `Prepared` | Exact actor, action, target, parameters, context, and required capability are bound for evaluation. |
| `PreCommitVerified` | The prepared action passes current authority, policy, delegation, context, and revocation checks before consequence. |
| `Committed` | The admitted action crosses the consequence boundary. |
| `ResultObserved` | Resulting state and available execution evidence are captured. |
| `Reconciled` | Authorization, attempted and committed action, observed result, obligations, and evidence coverage are compared. |
| `Sealed` | An immutable Decision Receipt is created for the reconciled lifecycle. |

## Operational aliases

These terms may appear in implementations without defining another canonical lifecycle:

- `Claimed` is an operational substate of `Prepared`.
- `Executed` spans `Committed` and `ResultObserved`; attempted action, consequence crossing, and observed result remain distinct.
- `Submitted` is an evidence-submission event within `ResultObserved`.
- `Verified` is a verdict produced by `Reconciled`.
- `Watch` is a post-seal monitoring operation, not a lifecycle state.

## Post-seal drift

A sealed receipt is immutable. `watch` evaluates its referenced evidence and authority basis over time. A dispute, material drift, new evidence, defect, or remediation need creates an append-only `ReopenEvent` that references the sealed parent receipt. Re-evaluation or re-execution occurs in a linked `ChildLifecycle` with a `parent_receipt_id`; it does not mutate the sealed receipt.

```text
Sealed parent receipt
→ watch detects material change
→ append ReopenEvent(parent_receipt_id)
→ create ChildLifecycle(parent_receipt_id)
→ re-establish authority before any new action
```

### Late findings: changed afterwards, or already broken?

A post-seal condition child is for review only. Even when its current conditions clear, historical `held` or `unknown` does not authorize another execution. Use a fresh decision for new work; a fresh decision is not evidence that another payment is due.

A post-seal condition check can learn one of two different things:

- the condition stopped holding **after** the action ran, so the basis held at execution;
- the condition had **already** stopped holding when the action ran, and the system learned it later.

An observation may carry `effective_at`, the source-asserted time from which its value applies (for example when an alert was raised). It is distinct from `last_validated_at`, which is when the source last answered. `check_conditions` compares `effective_at` with the parent's `executed_at` and records a `late_finding` on the linked child: `basis_at_execution` is `held`, `not_holding` or `unknown`, with the per-condition relation, the time it was learned and what the record held at execution. The `ConditionCheckEvent` carries the same `basis_at_execution`, `parent_executed_at` and `evaluated_at`.

Without `effective_at`, or for a stale or unknown state, the relation is `unknown`. `effective_at` is the source's assertion; ODR records it and does not verify it. The time relation alone does not establish the historical basis. A missing execution-time condition or a changed condition definition set leaves `basis_at_execution` unknown; `held` requires a passing execution check and a holding observation for each affected condition.

With threshold compensation (`k_of_n`), ODR records the threshold and members with the condition check. Late findings use the execution snapshot, not the current bundle's threshold: enough confirmed holds means `held`; too few even if every unknown held means `not_holding`; otherwise the basis is `unknown`. Legacy threshold snapshots without enough policy detail stay `unknown`. A condition holding now does not substitute for a missing or inconclusive execution-time observation.

When the basis was `not_holding` at execution, scoped revalidation is refused: a condition that holds again now cannot validate an execution that already ran on a broken basis, and re-authorizing the same action would record it as validated. The child stays in `needs_human_review` for a human disposition, such as recall, confirmation or accepted exception. The sealed parent is unchanged.

## Interruption and closure outcomes

`Held`, `Rejected`, `Expired`, `Revoked`, `Cancelled`, `PartialEffect`, `Compensated`, `ResultUnknown`, `Remediated`, `Superseded`, and `ClosedWithException` are explicit outcomes. Revocation during prepared or committed work requires best-effort stop, result observation, partial-effect reconciliation, and compensation or named-human escalation.

## Tenses

| Tense | Operation | Question |
|---|---|---|
| Before | `verify` | Is this exact prepared action authorized against the current basis? |
| Before | `approve` | Who binds scoped authority into the mandate or approval object? |
| Commit | `execute` | What exact action crossed the consequence boundary? |
| After | `reconcile` | Did observed execution remain within authority and satisfy its obligations? |
| After | `seal` | Can the reconciled evidence be sealed without mutating prior history? |
| Later | `watch` | Has the evidence or authority basis materially changed? |
| Replay | `replay` | Can an auditor reconstruct why the action was allowed, refused, or reopened? |

## Current reference-implementation profile

The Python reference implementation exposes a narrower runtime vocabulary: `draft`, `unknown`, `denied`, `escalated`, `needs_human_review`, `authorized`, `sealed`, and `revoked`. Those are implementation statuses, not a second canonical lifecycle.

Post-seal drift preserves the sealed parent, appends a `ReopenEvent`, and creates a linked child receipt in `needs_human_review`. For receipts carrying a resolved authority path, Watch also recomputes its canonical path hash and records affected authority dependencies. Legacy receipts without that field retain the authority-hash behavior. Seal-time check/use drift occurs before an immutable receipt exists and therefore returns the same attempt to `needs_human_review` rather than creating a post-seal reopen event.

## Demo spine

```text
T0: authority and evidence basis are current
T1: exact action is prepared
T2: pre-commit verification allows, refuses, or routes to review
T3: allowed action commits and its result is observed
T4: independent reconciliation seals the receipt
T5: referenced basis changes
T6: watcher appends a ReopenEvent and creates a linked child lifecycle
```

One-line version:

```text
Same actor, same action, same workflow. Valid yesterday, blocked today, with an immutable parent receipt and a linked explanation of what changed.
```

For a producer-to-consumer sequence diagram and a replayable high-risk credit example, see [`case-study-loan-denial.md`](./case-study-loan-denial.md).
