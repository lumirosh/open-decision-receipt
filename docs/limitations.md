# Limitations

Open Decision Receipt is deliberately small. Its credibility depends on not overclaiming.

## A receipt is not runtime enforcement

A Decision Receipt records why an action was allowed, denied, escalated, sealed, or reopened. Runtime controls still decide what actually executes.

Production systems may consume receipt verdicts, but the receipt itself is not a firewall, IAM layer, workflow engine, or policy enforcement point.

## A receipt is not identity binding

The reference implementation treats actors as strings. It does not prove that `release_workflow`, `operator`, or any named role corresponds to a cryptographic identity or authenticated session.

Identity binding belongs in the integrating system.

## A resolved path is not an authority service

The reference resolver projects one exact path from a supplied authority bundle. It does not discover organizational authority, authenticate its source, replace IAM or policy enforcement, or make observed behavior authoritative. Integrating systems remain responsible for trusted bundle provenance and runtime enforcement.

## Recorded execution binding is exact, not semantic or independent

The reference lifecycle binds request, approval, and recorded execution to a canonical action and refuses sealing when their action hashes differ. This is exact object equality, not semantic subset reasoning: it does not decide whether one transfer limit, query, trajectory, or sequence is safely contained within another.

The executor still supplies the execution record. ODR does not independently observe a tool, external system, or real-world outcome, and it does not yet record a named comparison method/version or a separate `match | mismatch | insufficient_evidence` verdict. Integrations that require independent outcome assurance must provide trusted execution attestation or observation.

So a sealed receipt keeps `outcome_state: indeterminate`, whatever the executor reported in `execution_result`. Until this change `seal()` wrote `confirmed` on its own, which said more than it knew. `status: sealed` with `reconciliation_required: false` means the recorded action matched its approval and nothing that was checked had changed. It does not mean the effect arrived. Receipts sealed earlier keep the old value and still verify; read their `confirmed` as "sealed", not as proof of the effect.

## The hash chain is not a signature scheme

`dam_verify.chain` is tamper-evident, not tamper-proof. It can show that local receipt history was modified after the fact. It does not replace digital signatures, trusted timestamping, HSM-backed signing, or external notarization.

## Evidence can still be wrong

A receipt records what evidence was visible and what basis was checked. It does not prove that the original evidence was true, complete, or honestly produced.

Bad evidence with a good receipt is still bad evidence. The receipt makes that dependency visible. Structured-query evidence can record a query's provenance and a result commitment, but it does not prove the query backend, source material, or result was true. See [`future-directions.md`](./future-directions.md).

A satisfied equality condition does not automatically establish that an external appraisal applies to the requested canonical action; the integration must derive and check that correspondence, not just reuse a generic verdict or an unrelated stored digest. See the [eight-case integration example](../examples/appraisal-binding/README.md).

An observation's `last_validated_at` later than its condition-evaluation timestamp is `unknown`, including a sub-second difference; the default evaluation clock uses whole-second `now_iso()` timestamps.

An observation's optional `effective_at` is the source's claim about when its value began to apply. A late finding that places a breach before or after execution is only as good as that claim, and the reference implementation compares a single `effective_at` per condition. A source that never states one yields `unknown`. Post-seal authority changes (`watch`) do not yet carry an effective time, so they cannot separate a prospective revocation from authority that was already absent when the action ran.

## Human approval is not automatically good approval

The receipt binds explicit approval to an asserted approver, assigned role, authority snapshot, expiry, and canonical action. The reference implementation does not prove cryptographic identity, organizational authority beyond the supplied bundle, competence, independence, freedom from pressure, or authorship.

That is why the schema records dissenting signals, separation of duties, approval basis, and accountability.

## Failed-seal consumption depends on persistence

`seal()` consumes authority in the returned receipt as soon as execution is attempted, and the shipped CLI and adapters persist that result. The library call and persistence step are not one atomic store transaction. A custom host that discards a failed `seal()` result and reloads the earlier authorized receipt can lose the consumption record. Library integrations must persist every seal result; a future store-level transaction is required before claiming atomic one-shot enforcement across arbitrary hosts.

`pre_commit_check()` doesn't change that. It holds a second approval for an action that is already on record as done or attempted, but two checks at the same moment can both answer `usable` before either act is recorded. The resource has to refuse the second commit.

## Optional resource-side continuity example

The [SQLite continuity reference](../integrations/authority_continuity/README.md) checks and consumes a grant in the same transaction as its own synthetic effect. That property belongs to the example resource, not to `seal()`, receipt persistence, or an arbitrary external provider. Its recovery hold prevents its current recovery owner from paying; observation does not authorize resend.

The example trusts supplied policy, approval records, resource control and its local effect ledger. It does not authenticate human mandate or workload identity, prove independent external outcomes, make two stores atomic, or reproduce the PostgreSQL/Docker crash and concurrency proof. It does not change the core lifecycle or remove the persistence limitation above.

## Not legal advice

Regulatory mappings are implementation aids, not legal advice. Use counsel and domain experts for binding interpretations.

## Current reference implementation boundaries

The reference code is intentionally boring:

- flat-file bundles and receipts
- local hash chain
- simple JSON/YAML examples
- no network service
- no user management
- no database migration layer
- no production runtime policy engine

Those omissions are intentional. The repo defines the portable receipt object and a minimal lifecycle, not a full governance platform.
