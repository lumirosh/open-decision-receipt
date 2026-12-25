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

## Before the commit: is this approval still usable?

`seal()` consumes an authorization, so it cannot be used to ask the question. `pre_commit_check()` is the reference step for `PreCommitVerified`. It puts an unspent authorization through the same gate as `seal()`, on a copy, then adds what the receipt store already knows about the same workflow and source. It spends nothing, changes no receipt and appends one `PreCommitCheckEvent`, so a hold leaves a record.

- **An older reading cannot overrule a newer one.** If the store holds a contrary observation from the same source that is as recent or more recent, the answer is `hold`. A source that froze before an alert would otherwise look clean.
- **A condition that failed and recovered is a policy question.** The authority rule states `after_condition_failure: recheck` (a passing fresh check is enough) or `reapproval` (a new approval is needed). If the rule says neither, the answer is `hold`. The choice is part of the authority hash.
- **Some values are final.** A suspension can end. A revocation can't. A condition may list its `final_values`, for example `[revoked]`. Once any check recorded in this store has seen one, `pre_commit_check()` holds every approval that rests on that `source_ref`, old or new, whatever the source says later. That reaches across workflows, as long as the workflow's own policy lists the value, so a `source_ref` must name one thing in the whole store. A `k_of_n` threshold does not make up for a final value either, at any step, including `seal()` and a late finding. The event names it under `final_conditions`, and `needs_new_approval` is false because a new approval would not help. `revalidate()` refuses too: it always reads its own receipt, and what other checks saw only if you pass it the `store`. The list belongs to the policy. Whoever may change the policy can remove a value or point to another `source_ref`, and that is a decision to review like any other policy change. A list that is empty, malformed or contains the expected value makes the condition `unknown`. Without `final_values` nothing changes: a value that comes back can be approved again.
- **The same observation cannot change its date.** If observations carry an `observation_id`, one already on record with a different `last_validated_at` gives `hold`. Without an identifier, a caller that writes the fetch time as the observation time still makes an old reading look fresh.
- **One action, one act.** If another approval of the same action was already used, the answer is `hold`, whether the act was sealed or its outcome is still unclear. A real second payment is another obligation and has its own identifier. Two checks at the same moment can still both pass, so the resource must refuse the second commit itself.
- **Three things stay apart in the event:** the policy, the original approval, and this check. The check is not a new approval.

#### When the policy is silent

A policy can leave a question open: may an unspent approval survive an alert that opened and closed? Does an adoption record count if it arrived after the approval? In those cases the answer is `hold`, and the event names the question under `open_decisions`, with the roles that may settle this case (`case_roles`), whoever is recorded as having adopted the policy (`rule_adopted_by`) and whoever may change it today (`rule_owner`). The second does not imply the third: people sign a policy and leave. `rule_owner` comes only from a `policy_owner` stated in the bundle, and is null otherwise. A detail the policy happens to omit is not a hold. The question arises only when something the approval rested on has failed or changed.

For a condition, that means it failed after the approval and has recovered since. While the alert is open the answer is a plain `hold`, with nothing to settle yet. An alert counts even if the reading that showed it had expired by the time it was checked. An approval that is spent or revoked raises no question, because nothing is left to decide.

- **A new approval settles one case.** When a hold needs a new approval (`needs_new_approval`), the next approval of the same action must name it: `approve(..., resolves_hold=event)`. Without that, `pre_commit_check()` holds again, because nothing shows that the approver knew. The receipt keeps the reference in `authority.resolves_hold`. Name the last hold: it answers for the earlier holds on the same approval, and not for a later one. If other approvals of the same action were held too, the next hold lists them under `unmentioned_holds`, and whoever names that hold has answered them all. "The same action" means the same `action_hash`, so give every obligation its own identifier in the action's parameters.
- **No approval makes a rule.** `resolves_hold.settles` is always `this_case_only`. A standing answer is a change to the policy, which changes the authority hash. A rule that says `requires_adoption_record: true` also holds until a record of its adoption is available. Approvals from before the change do not inherit it.
- **Repetition is a reason to review the policy.** `open_decisions(store)` lists each open question with the number of cases held, the roles that settled them and the cases still open. A case counts as settled by the same test that `pre_commit_check()` makes. An approval that was revoked, or that names a hold which is not on record, settles nothing. The list counts cases and roles, not names, and it grants nothing.

A failure, or a final value, is known only if some check recorded it in this store. `source_ref` is the identity of what was observed: if one source answers about many payees, give each its own reference. `usable` is not enforcement, because the world can still move before the commit. The resource must check again as it commits, and `seal()` itself does not consult earlier observations.

### Which observation, and who adopted the policy

An observation may carry `observation_id`, `observation_digest` and `retrieved_at`. The record keeps them next to `last_validated_at` (when the source made the observation) and `evaluated_at` (when it was checked). Only `last_validated_at` counts for age. A source may also end its own answer with `expires_at`, like the `exp` of a signed status list. From that moment the condition is `stale`, even if `max_age_seconds` would allow longer; a later `expires_at` never stretches `max_age_seconds`. An `expires_at` that cannot be read makes the condition `unknown`.

A bundle may state `adoption`: `adopted_by`, `effective_at` and a `record` with `ref` and `digest`. Every new receipt carries `check.policy_adoption`, which says `record_available` or `record_unavailable`. The record is referenced, not verified. A missing record leaves the adoption unverified; it does not show that the policy was never adopted, and it does not undo an approval, so it is not part of the authority hash. A rule that needs the record before use says `requires_adoption_record: true`. For such a rule:

| When | What happens |
|---|---|
| Record missing before the act | `pre_commit_check()` holds. The approval stays unspent |
| Same digest, different `ref` | Nothing. Only the address moved |
| Different digest from the one on file at approval | Hold for a new approval. A person says whether the basis changed or only the file |
| No record at approval, one available now | `late_adoption_record: accept` or `reapproval` decides. If the rule says neither, hold and name the question |
| Missing or different at `seal()` | `needs_human_review`, not `sealed`. `seal()` runs after the act, so this is a finding, not prevention |
| Missing or different after the seal | `watch` opens one linked review with drift type `policy_adoption`. The sealed receipt does not change |

Every sealed receipt also carries `check.policy_adoption_at_execution`, so the two states can be compared. Where the record is optional, its absence is noted and stops nothing.

A path that acts must ask `pre_commit_check()` first, by decision id. An approval held in memory does not know that it was revoked. The Google ADK example asks before it writes its artifact, and the command line has `pre-commit`. The authority-continuity adapter and the payment-run demo have gates of their own, which do not check adoption records.

### Ending one approval

`revoke_approval()` moves one unspent approval from `Authorized` to `Revoked`. Only a role that may approve in that workflow can do it. The original approval stays readable, and no later check, policy or observation revives it. Setting `revoked: true` on a rule is different: it stops every approval under the rule, but only while it is set. Restoring the same rule restores them.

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

With threshold compensation (`k_of_n`), ODR records the threshold and members with the condition check. When enough conditions hold, a person can approve or revalidate, and whatever still failed stays on the receipt under `failed_conditions`. Late findings use the execution snapshot, not the current bundle's threshold: enough confirmed holds means `held`; too few even if every unknown held means `not_holding`; otherwise the basis is `unknown`. Legacy threshold snapshots without enough policy detail stay `unknown`. A condition holding now does not substitute for a missing or inconclusive execution-time observation.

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
