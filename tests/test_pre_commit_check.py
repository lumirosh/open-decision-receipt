"""PreCommitVerified: ask whether an unspent approval still stands, without spending it.

seal() consumes the approval, so using it as the question burns the answer. These tests
use one payment policy, one fraud source and approvals that nothing has spent yet.
"""
import copy
from datetime import datetime, timedelta, timezone

import pytest
import yaml

from dam_verify.conditions import ObservationsStore
from dam_verify.engine import (
    BundleStore, ReceiptStore, approve, authority_hash, canonical_action, check_conditions, pre_commit_check, seal,
    verify_action, watch,
)
from dam_verify.receipt import AUTHORIZED, SEALED

WORKFLOW, PARAMS = "vendor_payment", {"obligation": "INV-3", "amount": 4400, "currency": "USD", "payee": "VENDOR-X"}
REQUEST = {"workflow": WORKFLOW, "actor": "runtime", "action": "pay_vendor", "risk_class": "high", "params": PARAMS}
BASE = datetime.now(timezone.utc)


def at(minutes):
    return (BASE + timedelta(minutes=minutes)).isoformat()


def policy(**rule):
    return {
        "workflow": WORKFLOW, "version": 1,
        "human_gate": {"allowed_roles": ["payer"], "role_assignments": {"payer": ["alice"]}},
        "authority_rules": [{"actors": ["runtime"], "risk_classes": ["high"], "allowed_actions": ["pay_vendor"],
                             "requires_human": True, "basis": "policy://payment#v1", **rule}],
        "conditions": [{"condition_id": "no_alert", "source_ref": "fraud_source", "operator": "eq",
                        "expected_value": "none", "max_age_seconds": 3600}],
    }


class World:
    def __init__(self, root, body):
        for name in ("policy", "observations"):
            (root / name).mkdir()
        self.root, self.store = root, ReceiptStore(root / "receipts")
        self.bundles, self.observations = BundleStore(root / "policy"), ObservationsStore(root / "observations")
        self.policy(body)
        self.source("none", -2)
        self.receipt = self.grant()
        self.id = self.receipt.decision_id

    def policy(self, body):
        (self.root / "policy" / f"{WORKFLOW}.yaml").write_text(yaml.safe_dump(body))

    def source(self, value, minute, **extra):
        self.reading = {"observed_value": value, "last_validated_at": at(minute), **extra}
        (self.root / "observations" / f"{WORKFLOW}.yaml").write_text(
            yaml.safe_dump({"observations": {"fraud_source": self.reading}}))

    def grant(self, ttl=6 * 3600):
        receipt = verify_action(REQUEST, self.bundles, self.observations, at(0))
        approve(receipt, "alice", self.bundles, "payer", approval_ttl_seconds=ttl)
        self.store.save(receipt)
        return receipt

    def check(self, minute):
        return pre_commit_check(self.store, self.id, self.bundles, self.observations, at(minute))

    def seal(self, minute):
        receipt = seal(self.store.load(self.id), {"canonical_action": canonical_action(WORKFLOW, "pay_vendor", PARAMS)},
                       self.bundles, self.observations, at(minute))
        self.store.save(receipt)
        return receipt


@pytest.fixture
def world(tmp_path):
    return lambda **rule: World(tmp_path, policy(**rule))


def test_a_usable_answer_spends_nothing_and_leaves_a_record(world):
    w = world()
    before = w.store.load(w.id).to_dict()
    answer = w.check(5)
    assert (answer["result"], answer["reasons"]) == ("usable", [])
    assert w.store.load(w.id).to_dict() == before
    assert w.store.events_for(w.id) == [answer]
    assert answer["approval"]["approver"] == "alice"
    assert w.seal(6).status == SEALED


def test_a_hold_spends_nothing(world):
    w = world(after_condition_failure="recheck")
    w.source("open", 40, effective_at=at(15))
    answer = w.check(45)
    assert answer["result"] == "hold" and "breached" in answer["reasons"][0]
    receipt = w.store.load(w.id)
    assert receipt.status == AUTHORIZED and receipt.authority["consumed_at"] is None


@pytest.mark.parametrize("rule, result, reason", [
    ("recheck", "usable", None),
    ("reapproval", "hold", "policy requires a new approval"),
    (None, "hold", "policy does not say"),
    ("typo", "hold", "policy does not say"),
])
def test_after_the_alert_closes_the_policy_decides(world, rule, result, reason):
    w = world(**({"after_condition_failure": rule} if rule else {}))
    w.source("open", 40)
    w.check(45)
    w.source("none", 90)
    answer = w.check(90)
    assert answer["result"] == result and answer["failed_since_approval"] == ["no_alert"]
    assert reason is None or reason in answer["reasons"][-1]


def test_a_new_approval_after_the_failure_is_not_held_by_it(world):
    w = world(after_condition_failure="reapproval")
    w.source("open", -1)
    w.check(0)
    w.source("none", 1)
    assert w.check(1)["result"] == "usable"


def test_an_old_reading_cannot_overrule_a_newer_one_on_record(world):
    """The source froze: it answers again with what it said before the alert."""
    w = world(after_condition_failure="recheck")
    w.source("open", 40)
    w.check(45)
    w.source("none", -2)
    answer = w.check(46)
    assert answer["result"] == "hold" and "already on record" in answer["reasons"][0]


def test_a_contrary_reading_from_the_same_moment_is_a_conflict(world):
    w = world(after_condition_failure="recheck")
    w.source("open", 40)
    w.check(45)
    w.source("none", 40)
    assert "already on record" in w.check(46)["reasons"][0]


def test_a_finding_about_another_payment_reaches_this_approval(world):
    w = world(after_condition_failure="reapproval")
    first, w.id = w.id, w.grant().decision_id
    assert w.seal(6).status == SEALED
    w.id = first
    w.source("open", 40, effective_at=at(15))
    assert len(check_conditions(w.store, w.bundles, w.observations, at(40))) == 1
    w.source("none", 90)
    assert "requires a new approval" in w.check(90)["reasons"][0]


def test_a_stale_reading_is_a_hold_but_not_a_failed_condition(world):
    w = world(after_condition_failure="reapproval")
    w.source("none", 1)
    assert "stale" in w.check(70)["reasons"][0]
    w.source("none", 71)
    assert w.check(71)["result"] == "usable"


def test_a_finding_in_another_workflow_does_not_reach_this_one(world):
    w = world(after_condition_failure="reapproval")
    other = w.store.load(w.id)
    other.decision_id, other.workflow = "DR-other", "another_workflow"
    other.check["conditions"] |= {"holds": False}
    other.check["conditions"]["conditions"]["no_alert"] |= {
        "state": "breached", "observed_value": "open", "last_validated_at": at(3)}
    w.store.save(other)
    assert w.check(5)["result"] == "usable"


def _revoke(w):
    w.policy(policy(revoked=True))


def _remove_approver(w):
    body = policy()
    body["human_gate"]["role_assignments"] = {"payer": ["bob"]}
    w.policy(body)


def _expire(w):
    receipt = w.store.load(w.id)
    receipt.authority["approval_expires_at"] = at(-1)
    w.store.save(receipt)


@pytest.mark.parametrize("change, reason", [
    (_revoke, "authority changed"), (_remove_approver, "approver authority changed"), (_expire, "approval expired"),
    (lambda w: w.seal(5), "consumed"),
])
def test_it_refuses_what_seal_would_refuse(world, change, reason):
    w = world()
    change(w)
    answer = w.check(6)
    assert answer["result"] == "hold" and reason in answer["reasons"][0]


def test_the_policy_choice_is_bound_and_old_hashes_do_not_move(world):
    w = world(after_condition_failure="recheck")
    before = w.receipt.check["authority_hash_at_check"]
    changed = policy(after_condition_failure="reapproval")
    assert len({before, authority_hash(changed, REQUEST), authority_hash(policy(), REQUEST)}) == 3
    assert "after_condition_failure" not in str(verify_action(
        REQUEST, BundleStore(_write(w.root / "plain", policy())), w.observations, at(0)).check["authority_snapshot"])


def _write(folder, body):
    folder.mkdir()
    (folder / f"{WORKFLOW}.yaml").write_text(yaml.safe_dump(body))
    return folder


def test_a_workflow_without_conditions_still_gets_an_answer(tmp_path):
    body = copy.deepcopy(policy())
    del body["conditions"]
    w = World(tmp_path, body)
    assert w.check(500)["result"] == "usable" and watch(w.store, w.bundles) == []


def test_one_invoice_is_not_paid_twice_with_two_approvals(world):
    w = world()
    first, w.receipt = w.receipt, w.grant()
    assert w.seal(5).status == SEALED
    second = pre_commit_check(w.store, w.receipt.decision_id, w.bundles, w.observations, at(6))
    assert first.request["action_hash"] == w.receipt.request["action_hash"]
    assert second["result"] == "hold" and first.decision_id in second["reasons"][0]
