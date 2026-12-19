"""Post-seal replay for the synthetic AP payment run (Sample Review B1-B4).

One command: python3 scripts/ap-payment-post-seal-replay.py
Expected on the late-finding lifecycle: 6/0/6/0 reopened records for
B1 fraud alert, B2 approver role revoked, B4 agent authority revoked, B3 control.
Synthetic: no bank, no live gate, no network.
"""
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

spec = importlib.util.spec_from_file_location("ap_demo", ROOT / "scripts" / "ap-payment-run-demo.py")
demo = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = demo
spec.loader.exec_module(demo)

from dam_verify import engine
from dam_verify.receipt import Receipt


def after(rows, mutate, when):
    with tempfile.TemporaryDirectory(prefix="odr-post-seal-") as tmp:
        tmp = Path(tmp)
        with demo.simulated_clock(demo.SimClock(demo.at(when))):
            store = engine.ReceiptStore(tmp / "receipts")
            for row in rows:
                store.save(Receipt(**row["receipt"]))
            world = demo.World(tmp / "world")
            world.root.mkdir(parents=True, exist_ok=True)
            if mutate:
                mutate(world)
            bundles = world.bundles()
            conditions = engine.check_conditions(
                store, bundles, world.observation_store(), evaluated_at=demo.at(when)
            )
            watches = engine.watch(store, bundles)
            parents = [r for r in store.all() if r.parent_receipt_id is None and r.status == "sealed"]
            return len(conditions) + len(watches), len(parents)


def main():
    rows = [r for r in demo.simulate([("09:15", "fraud alert", demo.fraud_alert)])["results"]
            if r.get("gate") == "PASS"]

    def agent_revoked(world):
        rule = world.bundle["authority_rules"][0]
        rule["allowed_actions"] = []
        rule["denied_actions"] = sorted(set(rule["denied_actions"]) | {"pay_invoice"})

    cases = [
        ("B1", demo.fraud_alert),
        ("B2", demo.controller_revoked),
        ("B4", agent_revoked),
        ("B3", None),
    ]
    results = []
    for case, mutate in cases:
        reopened, sealed = after(rows, mutate, "09:20")
        assert sealed == 6, (case, sealed)
        results.append((case, reopened))

    counts = [count for _, count in results]
    print(f"{counts[0]}/{counts[1]}/{counts[2]}/{counts[3]}")
    print(json.dumps([{"case": case, "reopened": count, "parents_still_sealed": 6}
                      for case, count in results]))
    assert counts == [6, 0, 6, 0], counts


if __name__ == "__main__":
    main()
