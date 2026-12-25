#!/usr/bin/env python3
"""The mandate was revoked. Its source says "active" again. Can a new approval bring it back?

usage: python scripts/revoked-mandate-demo.py [--json]

One simulated morning, played twice. The two policies differ in one line: final_values: [revoked].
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
from dam_verify.engine import BundleStore, ReceiptStore, approve, pre_commit_check, verify_action  # noqa: E402

TODAY = datetime.now(timezone.utc).date()


def at(clock):
    return f"{TODAY}T{clock}:00+00:00"


class Morning:
    def __init__(self, folder: Path, final: bool):
        self.folder, self.told = folder, []
        for name in ("policy", "observations"):
            (folder / name).mkdir()
        for flow in ("payments", "renewals"):
            mandate = {"condition_id": "mandate_active", "source_ref": "mandate/M-1", "operator": "eq",
                       "expected_value": "active", "max_age_seconds": 3600}
            (folder / "policy" / f"{flow}.yaml").write_text(yaml.safe_dump({
                "workflow": flow, "version": 1,
                "human_gate": {"allowed_roles": ["ap_controller"], "role_assignments": {"ap_controller": ["controller"]}},
                "authority_rules": [{"actors": ["payment_agent"], "risk_classes": ["high"], "allowed_actions": ["pay"],
                                     "requires_human": True, "basis": f"policy://{flow}"}],
                "conditions": [mandate | ({"final_values": ["revoked"]} if final else {})]}))
        self.store = ReceiptStore(folder / "receipts")
        self.policy, self.sources = BundleStore(folder / "policy"), ObservationsStore(folder / "observations")

    def source_says(self, clock, value):
        for flow in ("payments", "renewals"):
            (self.folder / "observations" / f"{flow}.yaml").write_text(yaml.safe_dump(
                {"observations": {"mandate/M-1": {"observed_value": value, "last_validated_at": at(clock)}}}))

    def approve(self, clock, order, flow="payments", hold=None):
        with patch("dam_verify.engine.now_iso", lambda: at(clock)):
            receipt = verify_action({"workflow": flow, "actor": "payment_agent", "action": "pay", "risk_class": "high",
                                     "params": {"order": order, "mandate": "M-1"}}, self.policy, self.sources, at(clock))
            approve(receipt, "controller", self.policy, "ap_controller", approval_ttl_seconds=48 * 3600, resolves_hold=hold)
        self.store.save(receipt)
        return receipt.decision_id

    def ask(self, clock, receipt, what):
        with patch("dam_verify.engine.now_iso", lambda: at(clock)):
            event = pre_commit_check(self.store, receipt, self.policy, self.sources, at(clock))
        self.told.append({"at": clock, "what": what, "answer": event["result"], "reasons": event["reasons"]})
        return event


def run(final: bool) -> list[dict]:
    with tempfile.TemporaryDirectory() as folder:
        day = Morning(Path(folder), final)
        day.source_says("08:55", "active")
        first = day.approve("09:00", "A-1")
        day.ask("09:05", first, "Order A-1 is approved. The mandate is active.")
        day.source_says("09:15", "revoked")
        day.ask("09:20", first, "The customer revoked at 09:15. The agent asks.")
        day.source_says("09:40", "active")
        hold = day.ask("09:45", first, 'The source says "active" again. The agent asks.')
        day.ask("09:51", day.approve("09:50", "A-1", hold=hold), "The controller approves A-1 once more.")
        day.ask("10:01", day.approve("10:00", "R-1", flow="renewals"), "Another workflow uses the same mandate.")
        return day.told


def main() -> int:
    silent, final = run(False), run(True)
    if "--json" in sys.argv[1:]:
        print(json.dumps({"policy_silent": silent, "revoked_is_final": final}, indent=2))
        return 0
    print(f"{'':56}policy silent   revoked is final")
    for a, b in zip(silent, final):
        print(f"{a['at']}  {a['what']:49}{a['answer'].upper():16}{b['answer'].upper()}")
    print(f"\nWhy, at {final[3]['at']}: {final[3]['reasons'][0].replace(str(TODAY) + 'T', '').replace(':00+00:00', '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
