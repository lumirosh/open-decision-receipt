# Authority-continuity reference

This optional adapter imports an actual authorized receipt from ODR's `BundleStore`, `verify_action`, and `approve` APIs. A local SQLite transaction then checks the registered action hash, approval expiry, basis generation and snapshot, and owner epoch before consuming the grant and recording one synthetic effect. This is resource-side behavior in the example, not core ODR enforcement or an added default policy such as separation of duties.

Run from the repository root with Python 3.11 or later:

```bash
python -m integrations.authority_continuity.reference
python -m pytest -q tests/test_authority_continuity.py tests/test_withdraw_one_grant.py tests/test_lost_reply_second_permission.py
```

The demo uses an isolated temporary directory by default and prints JSON. `--out DIR` keeps its SQLite database and policy fixture in the specified directory. The test command requires the project's development dependencies to be installed.

A basis snapshot or enabled-state change requires a strictly greater generation; generation cannot decrease. Republish does not revive an old grant. A refused payment names every cause that applies: `basis withdrawn` (currently disabled), `basis changed since approval` (enabled again, but at a later generation or snapshot) and `action commitment changed`. The first two describe the basis the approval relied on; the third describes the request. The reason does not say whether a policy requires reapproval or whether someone terminated the grant. The resource checks approval expiry against its own system clock, not a caller-supplied time. A successful pay consumes the grant and records its effect atomically in this local SQLite database. The demo then hands ownership to a recovery observer, increments the fencing epoch, and sets a recovery hold. Handover grants no permission to send or resend. Reconciliation looks up a matching effect in this same local mock ledger: a match is `RECONCILED`; no match is `NO EFFECT` only when the grant has been withdrawn, and `UNKNOWN` otherwise. Reconciliation does not independently observe a payment-provider outcome.

The journal is a mutable current-state table, not an immutable audit ledger. The policy, actor, approver, basis, and handover registry are trusted but unauthenticated fixture inputs. This example provides no real PSP or money movement, IAM, cryptographic authority, independent outcome attestation, schema migrations, or cross-store transaction. It has no automatic resend or resume API, and nothing clears the recovery hold on a grant. Settling an attempt as `NO EFFECT` frees its schedule line for another grant, not for the same one. SQLite behavior here is not PostgreSQL race proof and does not reproduce separate PostgreSQL/Docker crash or race experiments. Nothing in the adapter changes the ODR receipt contract or enforces actions outside this example.

Use a fresh fixture database; there is no migration for earlier unbound effects. Before registration the trusted schedule owner calls `assign(path, obligation, decision_id, action_hash)` with an independently established schedule-line ID and expected payload commitment. The worker cannot select another line in `pay`. `operation` remains the legacy grant key (decision ID); each call generates a new attempt ID, recorded on a successful effect. An unresolved journal entry holds the whole line, including fresh grants. Reconciliation grants no permission. Two genuine lines with identical actions can both pay. If the owner creates two IDs for one amount due the same two effects remain possible; this example does not authenticate that owner or validate the underlying agreement.

## Withdraw one grant, keep the other

Disabling the basis stops every grant that relies on it. `withdraw(path, operation)` stops one grant and everything delegated from it, and leaves every other grant alone, including one for exactly the same action. It is final: no call in this example restores a withdrawn grant, and a new delegation from it is refused. It returns what it found for each grant it covers: `stopped`, `already paid`, or `unknown`. A withdrawal does not undo a payment, and `stopped` is about the grant, not the payment: another grant may already have paid the same schedule line.

A grant can be delegated only while it could itself pay, and the delegated grant expires no later than its parent. After the basis changes, a fresh approval is registered as an independent grant, without `parent`.

The tests use two independent grants for the same action. With different actions, an implementation that withdraws by action instead of by grant gives the same answers and looks correct. Callers of `withdraw`, and the `parent` given to `register`, are trusted fixture inputs. A delegation that was never recorded cannot be followed.

## The reply was lost, and someone has a fresh permission

A payment is sent, the reply is lost, and the first approval ends. A second person holds a valid approval for the same bill and sends it again with a new ID. Every permission check passes. The second approval says they may pay. It doesn't say the first payment didn't happen.

| The first attempt | The same bill is | The second attempt | Payments |
|---|---|---|---|
| paid | one schedule line | refused: already paid | 1 |
| didn't pay, and was recorded as `UNKNOWN` | one schedule line | refused until settled | 0 |
| didn't pay, and nobody recorded the unknown outcome | one schedule line | paid; the first request is refused if it arrives later | 1 |
| didn't pay, withdrawn, then reconciled | one schedule line | paid | 1 |
| paid | entered as two schedule lines | paid again | 2 |

`reconcile(path, operation)` settles an open attempt as `RECONCILED` or `NO EFFECT`. Finding no payment isn't enough for `NO EFFECT`, because the first request may still be on its way. Withdraw its grant first, so it can never pay, and then look. This is exact here because grants and payments share one database. Against a real payment provider, the provider has to confirm that it will refuse the first request.

The example does not notice a lost reply by itself: `reconcile` or `handover` has to record it. Here a missed record still ends in one payment because the check and effect share one database. With an external provider, both requests may complete, so reserve the amount and record the attempt as open before sending rather than waiting for a missing reply.

The last row is the limit of this example: it can't see that two schedule lines are the same bill.
