"""The reply is lost, the first approval ends, and a second valid approval arrives for the same bill."""
import pytest

from dam_verify.engine import BundleStore, approve, verify_action
from integrations.authority_continuity import reference as ac
from test_authority_continuity import issue

POLICY = """
workflow: payables
version: 1
human_gate:
  allowed_roles: [controller]
  role_assignments:
    controller: [maya]
authority_rules:
  - actors: [agent_a, agent_b]
    risk_classes: [high]
    allowed_actions: [pay_invoice]
    requires_human: true
    basis: payables-policy
"""
BILL = {"invoice": "INV-7", "supplier": "VENDOR-X", "amount": 18500}


def approval(tmp_path, actor):
    (tmp_path / "payables.yaml").write_text(POLICY)
    bundles = BundleStore(tmp_path)
    receipt = verify_action({"workflow": "payables", "actor": actor, "action": "pay_invoice", "params": BILL}, bundles)
    return approve(receipt, "maya", bundles, "controller")


def pay(db, receipt, owner):
    return ac.pay(db, receipt.decision_id, receipt.request["canonical_action"], owner, 1)


def first_attempt(db, receipt, commits):
    """All the caller ever sees is a lost reply, whichever of the two happened."""
    if commits:
        assert pay(db, receipt, "a") == "paid"
    return "Unknown"


def two_approvals(tmp_path, second_line="INV-7"):
    db = tmp_path / "ledger.sqlite"
    first, second = approval(tmp_path, "agent_a"), approval(tmp_path, "agent_b")
    assert first.decision_id != second.decision_id
    assert first.request["action_hash"] == second.request["action_hash"]  # the same bill
    issue(db, first, 1, "basis-v1", "a", 1, line="INV-7")
    issue(db, second, 1, "basis-v1", "b", 1, line=second_line)
    return db, first, second


def test_it_paid_and_the_reply_was_lost(tmp_path):
    db, first, second = two_approvals(tmp_path)
    assert first_attempt(db, first, commits=True) == "Unknown"
    ac.withdraw(db, first.decision_id)
    with pytest.raises(ValueError, match="already paid"):
        pay(db, second, "b")
    assert ac.effect_count(db) == 1
    assert ac.reconcile(db, first.decision_id) == "RECONCILED"


def test_it_did_not_pay_but_nobody_knows_that_yet(tmp_path):
    db, first, second = two_approvals(tmp_path)
    assert first_attempt(db, first, commits=False) == "Unknown"
    assert ac.reconcile(db, first.decision_id) == "UNKNOWN"  # no payment found, but it may still arrive
    with pytest.raises(ValueError, match="prior outcome unknown"):
        pay(db, second, "b")
    assert ac.effect_count(db) == 0


def test_nobody_recorded_the_lost_reply(tmp_path):
    db, first, second = two_approvals(tmp_path)
    assert first_attempt(db, first, commits=False) == "Unknown"
    assert ac.journal_status(db, first.decision_id) is None
    assert pay(db, second, "b") == "paid"
    with pytest.raises(ValueError, match="already paid"):
        pay(db, first, "a")
    assert ac.effect_count(db) == 1


def test_it_can_no_longer_pay_so_the_bill_is_free_again(tmp_path):
    db, first, second = two_approvals(tmp_path)
    first_attempt(db, first, commits=False)
    ac.reconcile(db, first.decision_id)
    assert ac.withdraw(db, first.decision_id) == {first.decision_id: "unknown"}
    with pytest.raises(ValueError, match="prior outcome unknown"):
        pay(db, second, "b")  # withdrawing alone settles nothing
    assert ac.reconcile(db, first.decision_id) == "NO EFFECT"
    assert pay(db, second, "b") == "paid"
    with pytest.raises(ValueError, match="withdrawn"):
        pay(db, first, "a")  # the first request arrives late
    assert ac.effect_count(db) == 1


def test_the_same_bill_entered_twice_is_paid_twice(tmp_path):
    """Nothing here ties the two entries together, so every check passes. This is the limit of the example."""
    db, first, second = two_approvals(tmp_path, second_line="INV-7 entered again")
    first_attempt(db, first, commits=True)
    ac.withdraw(db, first.decision_id)
    assert pay(db, second, "b") == "paid"
    assert ac.effect_count(db) == 2


def test_an_outcome_once_settled_stays_settled(tmp_path):
    db, first, _ = two_approvals(tmp_path)
    ac.withdraw(db, first.decision_id)
    assert ac.reconcile(db, first.decision_id) == "NO EFFECT"
    scope = {"operation": first.decision_id, "approval_id": first.decision_id,
             "action_hash": first.request["action_hash"], "old_owner": "a", "old_epoch": 1, "new_owner": "c"}
    assert ac.handover(db, {"D1": scope}, {"decision_id": "D1", **scope}) == "NO EFFECT"
    assert ac.reconcile(db, first.decision_id) == "NO EFFECT"


def test_an_attempt_nobody_registered_is_not_called_no_effect(tmp_path):
    db = tmp_path / "ledger.sqlite"
    assert ac.reconcile(db, "DR-never-seen") == "UNKNOWN"
