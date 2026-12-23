#!/usr/bin/env python3
"""The alert cleared. Does the approval still count? A synthetic payment, start to finish.

usage: python scripts/missing-decision-demo.py [--json]

One simulated morning, one invoice, one policy that doesn't say what a cleared alert means.
Nothing moves money. Everything is written to a temporary folder and deleted.
"""
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dam_verify.conditions import ObservationsStore  # noqa: E402
from dam_verify.engine import (  # noqa: E402
    BundleStore, ReceiptStore, approve, pre_commit_check, seal, verify_action,
)
from dam_verify.open_decisions import open_decisions  # noqa: E402

FLOW, TODAY = "supplier_payment", datetime.now(timezone.utc).date()
INVOICE = {"obligation": "INV-7", "amount": 18500, "currency": "USD", "payee": "VENDOR-X"}
POLICY = {
    "workflow": FLOW, "version": 1,
    "human_gate": {"allowed_roles": ["ap_controller"], "role_assignments": {"ap_controller": ["controller"]}},
    "authority_rules": [{"actors": ["payment_agent"], "risk_classes": ["high"], "allowed_actions": ["pay_invoice"],
                         "requires_human": True, "basis": "policy://payments"}],
    "conditions": [{"condition_id": "no_open_alert", "source_ref": "fraud_desk", "operator": "eq",
                    "expected_value": "none", "max_age_seconds": 3600}],
}


def at(clock):
    return f"{TODAY}T{clock}:00+00:00"


class Morning:
    def __init__(self, folder: Path):
        for name in ("policy", "observations"):
            (folder / name).mkdir()
        (folder / "policy" / f"{FLOW}.yaml").write_text(yaml.safe_dump(POLICY))
        self.seen = folder / "observations" / f"{FLOW}.yaml"
        self.store = ReceiptStore(folder / "receipts")
        self.policy, self.sources = BundleStore(folder / "policy"), ObservationsStore(folder / "observations")
        self.told = []

    def tell(self, clock, what, answer=""):
        self.told.append({"at": clock, "what": what, "answer": answer})

    def fraud_desk(self, clock, value):
        self.seen.write_text(yaml.safe_dump({"observations": {"fraud_desk": {"observed_value": value, "last_validated_at": at(clock)}}}))

    def approve(self, clock, hold=None):
        request = {"workflow": FLOW, "actor": "payment_agent", "action": "pay_invoice", "risk_class": "high", "params": INVOICE}
        with patch("dam_verify.engine.now_iso", lambda: at(clock)):
            receipt = verify_action(request, self.policy, self.sources, at(clock))
            approve(receipt, "controller", self.policy, "ap_controller", approval_ttl_seconds=48 * 3600, resolves_hold=hold)
        self.store.save(receipt)
        return receipt.decision_id

    def ask(self, clock, receipt):
        with patch("dam_verify.engine.now_iso", lambda: at(clock)):
            return pre_commit_check(self.store, receipt, self.policy, self.sources, at(clock))

    def pay(self, clock, receipt):
        with patch("dam_verify.engine.now_iso", lambda: at(clock)):
            paid = self.store.load(receipt)
            seal(paid, {"canonical_action": paid.request["canonical_action"], "execution_result": "synthetic"},
                 self.policy, self.sources, at(clock))
            self.store.save(paid)
        return paid.status


def run() -> dict:
    with tempfile.TemporaryDirectory() as folder:
        day = Morning(Path(folder))
        day.fraud_desk("08:55", "none")
        first = day.approve("09:00")
        day.tell("09:00", "The controller approves invoice 7. No open alert.", "approved")

        day.fraud_desk("09:15", "open")
        day.tell("09:20", "An alert opened at 09:15. The agent asks before paying.", day.ask("09:20", first)["result"])

        day.fraud_desk("09:40", "none")
        hold = day.ask("09:45", first)
        missing = hold["open_decisions"][0]
        day.tell("09:45", "The alert has cleared. The agent asks again.", hold["result"])
        day.tell("", "The policy doesn't say whether the approval survives that. This case can be settled by: "
                 f"{', '.join(missing['case_roles'])}. Owner of the rule: {missing['rule_owner'] or 'none on file'}.")

        unaware = day.approve("09:50")
        day.tell("09:50", "Someone approves again without mentioning the hold.", day.ask("09:51", unaware)["result"])
        aware = day.approve("09:55", hold=hold)
        day.tell("09:55", "The controller looks at the hold and approves this payment again.", day.ask("09:56", aware)["result"])
        day.tell("09:57", "The agent pays.", day.pay("09:57", aware))

        again = day.approve("10:05")
        day.tell("10:05", "A second approval for the same invoice.", day.ask("10:06", again)["result"])
        return {"timeline": day.told, "open_decisions": open_decisions(day.store)}


def main() -> int:
    result = run()
    if "--json" in sys.argv[1:]:
        print(json.dumps(result, indent=2))
        return 0
    for step in result["timeline"]:
        print(f"{step['at']:6} {step['what']}" + (f"  ->  {step['answer'].upper()}" if step["answer"] else ""))
    row, = result["open_decisions"]
    print(f"\nStill missing from the policy: {row['question']} ({', '.join(row['conditions'])})")
    print(f"  work stopped on it: {row['cases_held']}   settled by role: {row['settled_by_role']}   still open: {row['still_open']}")
    print("  One more approval would settle one more case. Only a policy change makes a rule.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
