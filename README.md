# Open Decision Receipt

## Approved at 09:00. Still authorized at 09:20?

A controller approves twelve supplier payments. Fifteen minutes later, a fraud alert opens on one supplier. The agent reaches the next payment five minutes after that.

The approval did not change. Its basis did.

**Open Decision Receipt (ODR)** is a vendor-neutral receipt format and Python reference lifecycle that binds an exact action to its recorded authority, evidence, and execution.

A trace shows what ran. A Decision Receipt makes the basis for allowing it inspectable.

## Run the payment demo

Requires Python 3.11+. From a Python environment where you can install packages:

```bash
git clone https://github.com/lumirosh/open-decision-receipt.git
cd open-decision-receipt
python -m pip install -e '.[dev]'
python scripts/ap-payment-run-demo.py
```

The [synthetic payment run](./docs/case-study-ap-payment-run.md) shows three things:

1. **Three roles, one credential.** The decision rule denies a bank-detail change; the shared credential could still make it.
2. **A valid approval, a changed condition.** At 09:20 the demo's runtime gate holds invoice 7. If bypassed, ODR refuses to seal the recorded action.
3. **A stop is not a rollback.** Six payments are already committed in the simulation. One went to the alerted supplier before the alert and needs a recall or confirmation decision.

```text
Committed and sealed                      6      $42,000
Held at the gate                          1      $18,500
Queued, not attempted                     5      $34,400
Already paid to VENDOR-X before alert     1       $9,800
```

The $9,800 is part of the committed $42,000, not an additional payment.

**This is a simulation, not a banking integration.** Data, identities, permissions, clock, and gate are synthetic. ODR does not move money or stop actions by itself.

Run the acceptance matrix, export its evidence, or run the tests:

```bash
python scripts/ap-payment-run-demo.py --suite
python scripts/ap-payment-run-demo.py --suite --out ./ap-demo-evidence
python -m pytest -q
```

The matrix covers valid payments, changed bank details, fraud alerts, out-of-role actions, revoked approvers, unavailable feeds, stale checks, excess credential privileges, feed trust (frozen, silenced and false-alarm sources), and blast radius. Scenario details are in the [worked case](./docs/case-study-ap-payment-run.md). Its 300-second credential cache and witness independence are assumptions, not measured IAM latency or verified source independence. The cap is a synthetic, single-run gate rule, not an ODR engine guarantee.

## The alert cleared. Does the approval still count?

Most policies don't say. Someone decides it, payment by payment, and nobody sees that a decision is missing.

```bash
python scripts/missing-decision-demo.py
```

```text
09:00  The controller approves invoice 7. No open alert.  ->  APPROVED
09:20  An alert opened at 09:15. The agent asks before paying.  ->  HOLD
09:45  The alert has cleared. The agent asks again.  ->  HOLD
09:50  Someone approves again without mentioning the hold.  ->  HOLD
09:55  The controller looks at the hold and approves this payment again.  ->  USABLE
09:57  The agent pays.  ->  SEALED
10:05  A second approval for the same invoice.  ->  HOLD
```

`pre_commit_check()` asks whether an unspent approval can still be used, without spending it. When the policy is silent it holds, and names the missing decision, the roles that may settle this case and the owner of the rule. `open_decisions()` counts how often that happens. Forty approvals settle forty cases. They don't make a rule. [How it works](./docs/case-study-missing-decision.md).

## The mandate was revoked. Then its source said "active" again.

A suspension can end. A revocation can't. The policy has to say which is which, in one line: `final_values: [revoked]`. The demo plays one morning twice, without that line and with it.

```bash
python scripts/revoked-mandate-demo.py
```

```text
is revoked final?      no      yes
09:05 order approved   USABLE  USABLE
09:20 mandate revoked  HOLD    HOLD
09:45 active again     HOLD    HOLD
09:51 approved again   USABLE  HOLD
10:01 other workflow   USABLE  HOLD
```

Once a check has recorded a final value, no later reading and no new approval brings the mandate back, in any workflow whose policy lists it. ODR knows only what a recorded check has read, so ask `pre_commit_check()` before every act. [How it works](./docs/lifecycle.md#before-the-commit-is-this-approval-still-usable).

## You wrote "stop". What stopped?

Everyone tests the way in. Almost nobody tests the way out. This drill writes the stop the way people do in a hurry: for everyone, without the brackets, without saying who.

```bash
dam-verify stop-drill examples/end-to-end-artifact-bundle/authority-basis.yaml
```

For each stop it checks whether new work is refused, whether yesterday's approval is refused, and what else went down or started up with it. We ran it on our own last release first. 8 of 23 stops worked. Now all 23 do. [How it works, and what it doesn't show](./docs/stop-drill.md).

## What the receipt preserves

- **Authority:** the asserted approver or policy rule, scope, role, and validity window.
- **Action:** the exact canonical action approved and the execution record supplied by the executor.
- **Basis:** the evidence and conditions checked, including whether they still held at use.
- **History:** a sealed record; later drift can append a reopen event and linked child without rewriting the parent.

Missing authority or required evidence does not become approval. A changed action, expired approval, or broken bound condition refuses sealing. Refusing a seal after execution is evidence, not prevention: the integrating runtime must check before acting.

See the complete [lifecycle](./docs/lifecycle.md), [receipt example](./examples/loan-denial-receipt.yaml), and [replayable artifact bundle](./examples/end-to-end-artifact-bundle/README.md).

## Use it in your workflow

1. Supply trusted policy, evidence, and authenticated actor information.
2. Verify the proposed action and obtain scoped approval where required.
3. Recheck at the runtime boundary with `pre_commit_check()`, execute only if permitted, and persist the execution and seal result, including failures.
4. Watch the referenced basis and require a new lifecycle when it changes.

ODR supplies the record and reference checks. Your integration owns authentication, permission enforcement, action execution, and independent outcome observation. The reference library does not provide atomic, cross-process one-shot enforcement; see [persistence limitations](./docs/limitations.md#failed-seal-consumption-depends-on-persistence).

## Go deeper

- **Build:** [CLI quickstart](./docs/quickstart.md), [optional SQLite authority-continuity reference](./integrations/authority_continuity/README.md), [optional Google ADK workflows](./integrations/google_adk/README.md), [MCP bridge](./docs/mcp-verified-action-bridge.md).
- **Review:** [architecture](./docs/architecture.md), [conformance levels](./docs/mappings/conformance.md), [limitations](./docs/limitations.md).
- **Explore:** [Decision Receipts, the paper](./docs/decision-receipts.md), [all documentation, worked cases, mappings, and research](./docs/README.md).

Schema validation is not a governed workflow: L1 checks documentation, L2 records binding, and L3 requires lifecycle behavior. The mappings are implementation aids, not compliance certification.

## Boundaries

ODR is an open receipt format and minimal reference implementation, not an IAM system, runtime enforcement engine, GRC suite, signature scheme, or legal opinion.

Actors and authority sources are supplied by the integration. Approval records the asserted actor and scope; it does not authenticate the approver or independently establish that they held legitimate authority. A matching action hash binds recorded objects; it does not prove the evidence is true or that the real-world action occurred as recorded. Execution details are supplied by the executor, not independently observed by ODR. Read the [full limitations](./docs/limitations.md) before relying on a receipt.

The optional [SQLite continuity example](./integrations/authority_continuity/README.md) demonstrates a local resource-side admission and recovery hold. It is separate from this receipt contract and adds no default ODR policy or external enforcement.

## Contributing and license

Improve the evidence boundary without bypassing it. See [CONTRIBUTING.md](./CONTRIBUTING.md) and [SECURITY.md](./SECURITY.md).

Apache-2.0. Maintained by [LumiRosh Research](https://lumirosh.com).
