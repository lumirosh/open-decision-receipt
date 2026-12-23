# The decision nobody made

An approval is given while everything is clear. An alert opens. Twenty-five minutes later it clears. Nothing has been paid yet.

Does the approval still count?

Both answers can be right. One company says a fresh check is enough. Another wants a new approval. A third has never decided, and somebody in accounts payable has been deciding it alone, one payment at a time. That third company is this example.

## Run it

```bash
python scripts/missing-decision-demo.py
python scripts/missing-decision-demo.py --json
```

```text
09:00  The controller approves invoice 7. No open alert.  ->  APPROVED
09:20  An alert opened at 09:15. The agent asks before paying.  ->  HOLD
09:45  The alert has cleared. The agent asks again.  ->  HOLD
       The policy doesn't say whether the approval survives that. This case can be settled by: ap_controller. Owner of the rule: none on file.
09:50  Someone approves again without mentioning the hold.  ->  HOLD
09:55  The controller looks at the hold and approves this payment again.  ->  USABLE
09:57  The agent pays.  ->  SEALED
10:05  A second approval for the same invoice.  ->  HOLD

Still missing from the policy: after_condition_failure (no_open_alert)
  work stopped on it: 1   settled by role: {'ap_controller': 1}   still open: 0
  One more approval would settle one more case. Only a policy change makes a rule.
```

Everything is synthetic, on a simulated clock. No money moves.

## What to look at

**09:20 and 09:45 are different holds.** At 09:20 the alert is open, and there is nothing to decide yet. At 09:45 every check passes again. Only the policy's answer is missing, so the hold names the question, who may settle this case and who owns the rule. Here nobody owns it.

**09:50 is a real approval, and it isn't enough.** The approver doesn't mention the hold, so nothing shows that they knew about the alert.

**09:55 settles one payment.** The approval names the hold the approver looked at. The policy is as silent as before.

**10:05 is one invoice, approved twice.** The act already happened, so the second approval gets a hold. A real second payment has its own identifier.

## Making the rule

The owner of the policy writes one of these into the authority rule:

| Rule | After an alert has cleared |
|---|---|
| `after_condition_failure: recheck` | A fresh check that passes is enough |
| `after_condition_failure: reapproval` | A new approval is needed |

Approvals given before the change don't inherit it. If the rule also says `requires_adoption_record: true`, it holds until there is a record of who adopted it. See the [lifecycle](./lifecycle.md#when-the-policy-is-silent).

## What this doesn't show

- That the hold is obeyed. The runtime has to ask, and the resource has to refuse the second commit itself. Two checks at the same moment can both pass.
- That the approver is who the record says, or that the fraud desk is right. Both are taken as supplied.
- An alert that nobody asked about. The record knows only what a check recorded.
- That the decision at 09:55 was a good one. The list counts decisions. It doesn't grade them.
