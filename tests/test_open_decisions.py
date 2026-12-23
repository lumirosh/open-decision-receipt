"""When the policy is silent: hold, name the missing decision, and never learn a rule from repetition."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from jsonschema import Draft202012Validator

from dam_verify.cli import main as cli
from dam_verify.conditions import ObservationsStore
from dam_verify.engine import (
    BundleStore, ReceiptStore,
    approve, authority_hash, canonical_action, pre_commit_check, revoke_approval, seal, verify_action, watch,
)
from dam_verify.open_decisions import open_decisions
from dam_verify.receipt import AUTHORIZED, NEEDS_HUMAN_REVIEW, SEALED
from integrations.google_adk.governed import decide_action, prepare_action, resume_action
from test_pre_commit_check import PARAMS, REQUEST, WORKFLOW, World, at, policy

SCHEMAS = Path(__file__).parent.parent / "schemas"
NEEDS = {"requires_adoption_record": True, "after_condition_failure": "recheck"}
SIGNED = {"adopted_by": "cfo", "effective_at": at(-90), "record": {"ref": "minutes://7", "digest": "sha256:abc"}}


@pytest.fixture
def world(tmp_path):
    def build(adoption=None, **rule):
        return World(tmp_path, body(adoption, **rule))
    return build


def body(adoption=None, **rule):
    return policy(**rule) | ({"adoption": adoption} if adoption else {})


def valid(name, value):
    return not list(Draft202012Validator(json.loads((SCHEMAS / name).read_text())).iter_errors(value))


def clock(minute):
    """Approvals, checks and readings share one clock, so before and after mean something."""
    return patch("dam_verify.engine.now_iso", lambda: at(minute))


def new_approval(w, minute, hold=None, request=REQUEST):
    with clock(minute):
        receipt = verify_action(request, w.bundles, w.observations, at(minute))
        approve(receipt, "alice", w.bundles, "payer", approval_ttl_seconds=24 * 3600, resolves_hold=hold)
    w.store.save(receipt)
    return receipt


def ask(w, receipt, minute):
    with clock(minute):
        return pre_commit_check(w.store, receipt.decision_id, w.bundles, w.observations, at(minute))


def alert_opens_and_closes(w, receipt, minute):
    w.source("open", minute)
    first = ask(w, receipt, minute + 1)
    w.source("none", minute + 2)
    return first, ask(w, receipt, minute + 3)


def pay(w, receipt, minute):
    sealed = seal(w.store.load(receipt.decision_id), {"canonical_action": receipt.request["canonical_action"]},
                  w.bundles, w.observations, at(minute))
    w.store.save(sealed)
    return sealed


# ---- the hold names the decision nobody made

def test_a_silent_policy_names_what_is_missing_and_who_can_settle_it(world):
    w = world(SIGNED)
    during, after = alert_opens_and_closes(w, w.receipt, 10)
    assert (during["result"], during["open_decisions"], during["needs_new_approval"]) == ("hold", [], False)
    assert after["result"] == "hold" and after["needs_new_approval"]
    assert after["open_decisions"] == [{"question": "after_condition_failure", "conditions": ["no_alert"],
                                        "case_roles": ["payer"], "rule_adopted_by": "cfo", "rule_owner": None}]


def test_an_unowned_policy_says_so(world):
    w = world()
    assert alert_opens_and_closes(w, w.receipt, 10)[1]["open_decisions"][0]["rule_adopted_by"] is None


@pytest.mark.parametrize("rule, needs", [("recheck", False), ("reapproval", True)])
def test_a_policy_that_spoke_leaves_no_open_decision(world, rule, needs):
    w = world(after_condition_failure=rule)
    answer = alert_opens_and_closes(w, w.receipt, 10)[1]
    assert (answer["open_decisions"], answer["needs_new_approval"]) == ([], needs)


# ---- the approval that settles a hold says so

@pytest.mark.parametrize("rule", [{}, {"after_condition_failure": "reapproval"}])
def test_a_new_approval_must_name_the_hold_it_settles(world, rule):
    w = world(**rule)
    hold = alert_opens_and_closes(w, w.receipt, 10)[1]
    unaware = ask(w, new_approval(w, 14), 15)
    assert unaware["result"] == "hold" and hold["event_id"] in unaware["reasons"][0]
    aware = new_approval(w, 16, hold)
    assert ask(w, aware, 17)["result"] == "usable" and pay(w, aware, 18).status == SEALED
    settled = w.store.load(aware.decision_id)
    assert settled.authority["resolves_hold"] == {
        "event_id": hold["event_id"], "parent_receipt_id": w.id, "reasons": hold["reasons"],
        "questions": [item["question"] for item in hold["open_decisions"]], "settles": "this_case_only"}
    assert valid("decision-receipt.schema.json", settled.to_dict())


def test_the_old_approval_stays_held_and_unspent(world):
    w = world()
    hold = alert_opens_and_closes(w, w.receipt, 10)[1]
    pay(w, new_approval(w, 16, hold), 17)
    assert w.check(18)["result"] == "hold" and w.store.load(w.id).authority["consumed_at"] is None


def test_every_approver_in_a_chain_must_have_seen_what_came_before(world):
    w = world()
    first = alert_opens_and_closes(w, w.receipt, 10)[1]
    second = new_approval(w, 20, first)
    later = alert_opens_and_closes(w, second, 21)[1]
    assert ask(w, new_approval(w, 30, first), 31)["result"] == "hold"  # knows of the first hold, not the second
    assert ask(w, new_approval(w, 32, later), 33)["result"] == "usable"


def test_an_approver_is_not_blamed_for_a_hold_that_came_later(world):
    w = world(**NEEDS | {"late_adoption_record": "accept"})
    w.policy(body(SIGNED, **NEEDS))  # the first approval now holds on a question of its own
    early = new_approval(w, 5)
    assert ask(w, w.receipt, 10)["needs_new_approval"]
    assert ask(w, early, 11)["result"] == "usable"


def test_a_hold_on_another_payment_is_not_this_approvers_business(world):
    w = world()
    hold = alert_opens_and_closes(w, w.receipt, 10)[1]
    other = REQUEST | {"params": PARAMS | {"obligation": "INV-4"}}
    assert ask(w, new_approval(w, 20, request=other), 21)["result"] == "usable"
    with pytest.raises(ValueError, match="another action"):
        new_approval(w, 22, hold, request=other)


def test_only_a_real_hold_can_be_named(world):
    w = world()
    usable = w.check(1)
    with pytest.raises(ValueError, match="not a hold"):
        new_approval(w, 2, usable)
    hold = alert_opens_and_closes(w, w.receipt, 10)[1]
    for false in ({"event_id": "PC-invented"}, {"reasons": ["nothing serious"]}):
        assert "not on record as described" in ask(w, new_approval(w, 16, hold | false), 17)["reasons"][0]


# ---- repetition is evidence for a review, not authority

def test_forty_settled_cases_do_not_settle_the_next(world):
    w = world()
    for case in range(40):
        request = REQUEST | {"params": PARAMS | {"obligation": f"INV-{case}"}}
        minute = 10 * case
        w.source("none", minute)
        receipt = new_approval(w, minute, request=request)
        hold = alert_opens_and_closes(w, receipt, minute + 1)[1]
        assert ask(w, new_approval(w, minute + 5, hold, request), minute + 6)["result"] == "usable"
    w.source("none", 400)
    last = new_approval(w, 400, request=REQUEST | {"params": PARAMS | {"obligation": "INV-41"}})
    assert alert_opens_and_closes(w, last, 401)[1]["result"] == "hold"
    row, = open_decisions(w.store)
    assert (row["cases_held"], row["settled_by_role"], row["still_open"]) == (41, {"payer": 40}, 1)
    assert "alice" not in json.dumps(row)


def test_asking_again_is_not_another_case(world):
    w = world()
    alert_opens_and_closes(w, w.receipt, 10)
    w.check(14), w.check(15)
    row, = open_decisions(w.store)
    assert (row["cases_held"], row["still_open"], row["question"], row["conditions"], row["rule_owner"]) == (
        1, 1, "after_condition_failure", ["no_alert"], None)


def test_the_owner_writes_the_rule_and_the_next_case_needs_nobody(world):
    w = world()
    hold = alert_opens_and_closes(w, w.receipt, 10)[1]
    rule = {"after_condition_failure": "recheck", "requires_adoption_record": True}
    w.policy(body(**rule))
    unadopted = new_approval(w, 20, hold)
    assert "record of its own adoption" in alert_opens_and_closes(w, unadopted, 21)[1]["reasons"][0]
    w.policy(body(SIGNED, **rule))
    other = REQUEST | {"params": PARAMS | {"obligation": "INV-9"}}
    adopted = new_approval(w, 30, request=other)
    assert alert_opens_and_closes(w, adopted, 31)[1]["result"] == "usable"
    assert w.check(35)["result"] == "hold"  # an approval from before the rule does not inherit it


# ---- the adoption record, from approval to after the seal

@pytest.mark.parametrize("record, result, reason", [
    ({"ref": "archive://moved/7", "digest": "sha256:abc"}, "usable", None),
    ({"ref": "minutes://7", "digest": "sha256:other"}, "hold", "not the one on file at approval"),
    (None, "hold", "record of its own adoption"),
])
def test_the_digest_is_the_record_and_its_address_is_not(world, record, result, reason):
    w = world(SIGNED, **NEEDS)
    w.policy(body(SIGNED | {"record": record}, **NEEDS))
    answer = w.check(5)
    assert answer["result"] == result and (reason is None or reason in answer["reasons"][0])
    assert answer["needs_new_approval"] is (reason == "not the one on file at approval")
    assert w.store.load(w.id).authority["consumed_at"] is None


@pytest.mark.parametrize("late, result, questions", [
    ("accept", "usable", []), ("reapproval", "hold", []), (None, "hold", ["late_adoption_record"]),
])
def test_a_record_that_arrives_after_the_approval(world, late, result, questions):
    rule = NEEDS | ({"late_adoption_record": late} if late else {})
    w = world(**rule)
    w.policy(body(SIGNED, **rule))
    answer = w.check(5)
    assert answer["result"] == result and [item["question"] for item in answer["open_decisions"]] == questions
    assert authority_hash(body(**rule), REQUEST) == authority_hash(body(SIGNED, **rule), REQUEST)
    if late:
        assert authority_hash(body(**rule), REQUEST) != authority_hash(body(**NEEDS), REQUEST)


@pytest.mark.parametrize("record", [None, {"ref": "minutes://7", "digest": "sha256:other"}])
def test_seal_does_not_vouch_for_a_record_it_cannot_see(world, record):
    """seal() runs after the act: it can refuse to vouch, it cannot prevent."""
    w = world(SIGNED, **NEEDS)
    w.policy(body(SIGNED | {"record": record}, **NEEDS))
    receipt = w.seal(5)
    assert receipt.status == NEEDS_HUMAN_REVIEW and "adoption" in receipt.findings[-1]["finding"]
    assert receipt.execution["reconciliation_required"] and receipt.execution["outcome_state"] == "indeterminate"
    assert receipt.check["policy_adoption"]["status"] == "record_available"
    assert receipt.check["policy_adoption_at_execution"]["record"] == record


def test_seal_refuses_when_the_record_was_never_there(world):
    w = world(**NEEDS)
    assert w.store.load(w.id).status == AUTHORIZED and w.seal(5).status == NEEDS_HUMAN_REVIEW


def test_an_optional_record_is_noted_twice_and_stops_nothing(world):
    w = world(SIGNED, after_condition_failure="recheck")
    w.policy(body(after_condition_failure="recheck"))
    receipt = w.seal(5)
    assert receipt.status == SEALED and valid("decision-receipt.schema.json", receipt.to_dict())
    assert [receipt.check[key]["status"] for key in ("policy_adoption", "policy_adoption_at_execution")] == [
        "record_available", "record_unavailable"]
    assert watch(w.store, w.bundles) == []


def test_losing_an_optional_record_after_the_seal_is_not_a_finding(world):
    w = world(SIGNED, after_condition_failure="recheck")
    w.seal(5)
    w.policy(body(after_condition_failure="recheck"))
    assert watch(w.store, w.bundles) == []


@pytest.mark.parametrize("record", [None, {"ref": "minutes://7", "digest": "sha256:other"}])
def test_losing_a_required_record_after_the_seal_opens_one_review(world, record):
    w = world(SIGNED, **NEEDS)
    sealed = w.seal(5).to_dict()
    assert watch(w.store, w.bundles) == []
    w.policy(body(SIGNED | {"record": {"ref": "archive://7", "digest": "sha256:abc"}}, **NEEDS))
    assert watch(w.store, w.bundles) == []
    w.policy(body(SIGNED | {"record": record}, **NEEDS))
    child, = watch(w.store, w.bundles)
    event, = [item for item in w.store.events_for(w.id) if item["event_type"] == "ReopenEvent"]
    assert event["drift_types"] == ["policy_adoption"] and valid("reopen-event.schema.json", event)
    assert (event["previous_adoption_digest"], event["current_adoption_digest"]) == (
        "sha256:abc", record and record["digest"])
    assert child.status == NEEDS_HUMAN_REVIEW and w.store.load(w.id).to_dict() == sealed
    assert watch(w.store, w.bundles) == []


# ---- the paths that act

CASE = Path(__file__).parent.parent / "integrations" / "google_adk" / "loan_denial" / "case-pack.yaml"


def _adk(tmp_path, change=None):
    pack = yaml.safe_load(CASE.read_text())
    pack["authority_rules"][0] |= {"requires_adoption_record": True}
    pack["adoption"] = SIGNED
    path = tmp_path / "case-pack.yaml"
    path.write_text(yaml.safe_dump(pack))
    rule, gate = pack["authority_rules"][0], pack["human_gate"]
    role = gate["allowed_roles"][0]
    request = {"workflow": pack["workflow"], "actor": rule["actors"][0], "action": rule["allowed_actions"][0],
               "risk_class": rule["risk_classes"][0], "params": {"subject_ref": "case-1"},
               "context_refs": list(pack.get("evidence_sources", {}))}
    ready = prepare_action(request=request, case_pack=path, receipts_dir=tmp_path / "receipts")
    if change:
        path.write_text(yaml.safe_dump(change(pack)))
    result = decide_action(
        decision_id=ready["decision_id"], gate_token=ready["gate_token"], decision="approve",
        approver=gate["role_assignments"][role][0], approver_role=role, note="reviewed", case_pack=path,
        receipts_dir=tmp_path / "receipts", actions_dir=tmp_path / "actions", okf_bundles_dir=tmp_path / "okf")
    return result, list((tmp_path / "actions").glob("*.json")) if (tmp_path / "actions").exists() else []


def test_the_adk_path_asks_before_it_acts(tmp_path):
    result, written = _adk(tmp_path)
    assert result["status"] == "sealed" and len(written) == 1


def test_the_adk_path_does_nothing_on_a_hold(tmp_path):
    result, written = _adk(tmp_path, lambda pack: {key: value for key, value in pack.items() if key != "adoption"})
    assert result["status"] == AUTHORIZED and result["held"] and written == []
    assert "record of its own adoption" in result["hold_reasons"][0]
    kept = json.loads(Path(result["receipt_path"]).read_text())
    assert kept["authority"]["consumed_at"] is None and kept["execution"] == {}


def test_a_held_adk_approval_can_carry_on_once_the_record_is_back(tmp_path):
    result, _ = _adk(tmp_path, lambda pack: {key: value for key, value in pack.items() if key != "adoption"})
    pack = tmp_path / "case-pack.yaml"
    where = dict(decision_id=result["decision_id"], case_pack=pack, receipts_dir=tmp_path / "receipts",
                 actions_dir=tmp_path / "actions", okf_bundles_dir=tmp_path / "okf")
    assert resume_action(**where)["held"] and not (tmp_path / "actions").exists()
    pack.write_text(yaml.safe_dump(yaml.safe_load(pack.read_text()) | {"adoption": SIGNED}))
    assert resume_action(**where)["status"] == "sealed" and len(list((tmp_path / "actions").glob("*.json"))) == 1
    with pytest.raises(ValueError, match="no unspent approval"):
        resume_action(**where)


def test_a_revoked_grant_holds_when_asked_by_id_even_if_an_old_copy_would_seal(world):
    w = world()
    old_copy = w.store.load(w.id)
    revoke_approval(w.store, w.id, w.bundles, "alice", "payer", "ended")
    assert w.check(5)["result"] == "hold"
    action = {"canonical_action": canonical_action(WORKFLOW, "pay_vendor", PARAMS)}
    assert seal(old_copy, action, w.bundles, w.observations, at(6)).status == SEALED  # why the path must ask by id
    with pytest.raises(ValueError, match="already revoked"):
        w.store.save(old_copy)


def test_the_command_line_asks_names_and_counts(world, capsys):
    w = world(SIGNED)
    where = ["--bundles-dir", str(w.root / "policy"), "--receipts-dir", str(w.root / "receipts")]
    hold = alert_opens_and_closes(w, w.receipt, 10)[1]
    assert cli([*where, "pre-commit", w.id]) == 1
    capsys.readouterr()
    assert cli([*where, "open-decisions"]) == 0
    row, = json.loads(capsys.readouterr().out)
    assert row["question"] == "after_condition_failure" and row["still_open"] == 1
    waiting = verify_action(REQUEST, w.bundles, w.observations, at(20))
    w.store.save(waiting)
    cli([*where, "approve", waiting.decision_id, "--approver", "alice", "--approver-role", "payer",
         "--resolves-hold", hold["event_id"]])
    assert w.store.load(waiting.decision_id).authority["resolves_hold"]["event_id"] == hold["event_id"]


# ---- what the register may claim

def test_who_adopted_a_rule_is_not_who_may_change_it_today(world):
    """The CFO signed the policy and left. The question must not go to an empty chair."""
    w = world(SIGNED)
    alert_opens_and_closes(w, w.receipt, 10)
    row, = open_decisions(w.store)
    assert (row["rule_adopted_by"], row["rule_owner"]) == ("cfo", None)
    before = authority_hash(w.bundles.resolve(WORKFLOW), {"actor": "runtime", "risk_class": "high", "action": "pay_vendor"})
    w.policy(body(SIGNED) | {"policy_owner": "head_of_finance"})
    assert authority_hash(w.bundles.resolve(WORKFLOW),
                          {"actor": "runtime", "risk_class": "high", "action": "pay_vendor"}) == before
    ask(w, w.receipt, 20)
    row, = open_decisions(w.store)
    assert (row["rule_adopted_by"], row["rule_owner"]) == ("cfo", "head_of_finance")


def test_an_answer_taken_back_settles_nothing(world):
    w = world(SIGNED)
    _, hold = alert_opens_and_closes(w, w.receipt, 10)
    again = new_approval(w, 16, hold)
    counts = lambda: [(row["settled_by_role"], row["still_open"]) for row in open_decisions(w.store)]
    assert counts() == [({"payer": 1}, 0)]
    with clock(17):
        revoke_approval(w.store, again.decision_id, w.bundles, "alice", "payer", "wrong supplier")
    assert counts() == [({}, 1)]
    new_approval(w, 18, hold)
    assert counts() == [({"payer": 1}, 0)]


@pytest.mark.parametrize("change", [{"event_id": "PC-missing"}, {"reasons": ["something else"]}])
def test_an_answer_that_names_no_recorded_hold_settles_nothing(world, change):
    """The check held this case while the register called it settled."""
    w = world(SIGNED)
    _, hold = alert_opens_and_closes(w, w.receipt, 10)
    answer = new_approval(w, 16, hold | change)
    assert ask(w, answer, 17)["result"] == "hold"
    row, = open_decisions(w.store)
    assert (row["settled_by_role"], row["still_open"]) == ({}, 1)


def test_a_paid_case_stays_settled(world):
    w = world(SIGNED)
    _, hold = alert_opens_and_closes(w, w.receipt, 10)
    again = new_approval(w, 16, hold)
    assert pay(w, again, 17).status == SEALED
    assert open_decisions(w.store)[0]["still_open"] == 0


def test_one_answer_settles_a_case_whose_failures_grew(tmp_path):
    """First one alert, then a second one, on the same payment. The approver saw the last hold, which names both."""
    rules = body(SIGNED)
    rules["conditions"].append({**rules["conditions"][0], "condition_id": "no_dispute", "source_ref": "dispute_desk"})
    w = World.__new__(World)
    readings = {}

    def source(name, value, minute):
        readings[name] = {"observed_value": value, "last_validated_at": at(minute)}
        (tmp_path / "observations" / f"{WORKFLOW}.yaml").write_text(yaml.safe_dump({"observations": readings}))
    for name in ("policy", "observations"):
        (tmp_path / name).mkdir()
    source("fraud_source", "none", -2), source("dispute_desk", "none", -2)
    w.root, w.store = tmp_path, ReceiptStore(tmp_path / "receipts")
    w.bundles, w.observations = BundleStore(tmp_path / "policy"), ObservationsStore(tmp_path / "observations")
    w.policy(rules)
    first = new_approval(w, 0)
    for minute, name in ((10, "fraud_source"), (20, "dispute_desk")):
        source(name, "open", minute)
        ask(w, first, minute + 1)
        source(name, "none", minute + 2)
        hold = ask(w, first, minute + 3)
    assert hold["open_decisions"][0]["conditions"] == ["no_alert", "no_dispute"]
    second = new_approval(w, 30, hold)
    assert ask(w, second, 31)["result"] == "usable"
    assert sum(row["still_open"] for row in open_decisions(w.store)) == 0


def test_a_later_failure_on_a_settled_case_opens_it_again(world):
    """The new approval is held too, for its own reason: that is another open case."""
    w = world(SIGNED)
    _, hold = alert_opens_and_closes(w, w.receipt, 10)
    second = new_approval(w, 16, hold)
    _, again = alert_opens_and_closes(w, second, 20)
    assert again["result"] == "hold"
    row, = open_decisions(w.store)
    assert (row["cases_held"], row["still_open"]) == (2, 1)


def test_an_answer_does_not_settle_a_question_that_came_later(world):
    w = world(SIGNED)
    _, hold = alert_opens_and_closes(w, w.receipt, 10)
    new_approval(w, 16, hold)
    other = {**hold, "event_id": "PC-other", "checked_at": at(15), "open_decisions": [
        {**hold["open_decisions"][0], "question": "late_adoption_record", "conditions": []}]}
    w.store.save_event(other)
    assert {row["question"]: row["still_open"] for row in open_decisions(w.store)} == {
        "after_condition_failure": 0, "late_adoption_record": 1}


# ---- found by random lives: engine and text disagreed

def two_sources(root, **rule):
    """The usual world with a second source, so that one case can fail in two ways."""
    rules = body(SIGNED, **rule)
    rules["conditions"].append({**rules["conditions"][0], "condition_id": "no_dispute", "source_ref": "dispute_desk"})
    w = World.__new__(World)
    for name in ("policy", "observations"):
        (root / name).mkdir()
    w.root, w.store = root, ReceiptStore(root / "receipts")
    w.bundles, w.observations = BundleStore(root / "policy"), ObservationsStore(root / "observations")
    readings = {}

    def say(name, value, minute, **extra):
        readings[name] = {"observed_value": value, "last_validated_at": at(minute), **extra}
        (root / "observations" / f"{WORKFLOW}.yaml").write_text(yaml.safe_dump({"observations": readings}))
    w.say = say
    w.policy(rules)
    say("fraud_source", "none", -2), say("dispute_desk", "none", -2)
    return w


@pytest.mark.parametrize("rule", [{}, {"after_condition_failure": "reapproval"}])
def test_an_alert_counts_even_if_its_reading_had_expired_when_it_was_seen(world, rule):
    """The signed list said "open" and ran out before anyone looked. The alert still happened."""
    w = world(SIGNED, **rule)
    w.source("open", 10, expires_at=at(12))
    assert ask(w, w.receipt, 15)["result"] == "hold"
    w.source("none", 20)
    after = ask(w, w.receipt, 21)
    assert (after["result"], after["needs_new_approval"]) == ("hold", True)


def test_naming_an_older_hold_does_not_answer_a_later_one(tmp_path):
    w = two_sources(tmp_path)
    first = new_approval(w, 0)
    w.say("fraud_source", "open", 10), ask(w, first, 11), w.say("fraud_source", "none", 12)
    older = ask(w, first, 13)
    w.say("dispute_desk", "open", 20), ask(w, first, 21), w.say("dispute_desk", "none", 22)
    last = ask(w, first, 23)
    assert ask(w, new_approval(w, 30, older), 31)["result"] == "hold"
    assert any(row["still_open"] for row in open_decisions(w.store))
    assert ask(w, new_approval(w, 32, last), 33)["result"] == "usable"
    assert sum(row["still_open"] for row in open_decisions(w.store)) == 0


def test_two_held_approvals_of_one_action_leave_a_way_out(world):
    """An approver can name one hold only. If two approvals were held, the next hold names both."""
    w = world(SIGNED)
    second = new_approval(w, 1)
    w.source("open", 10), ask(w, w.receipt, 11), w.source("none", 12)
    ask(w, w.receipt, 13)
    hold = ask(w, second, 14)
    held_again = ask(w, new_approval(w, 20, hold), 21)
    assert held_again["result"] == "hold" and len(held_again["unmentioned_holds"]) == 1
    assert ask(w, new_approval(w, 22, held_again), 23)["result"] == "usable"
    row, = open_decisions(w.store)
    assert (row["cases_held"], row["still_open"]) == (2, 0)


def test_the_question_waits_until_the_alert_is_gone(world):
    w = world(SIGNED)
    w.source("open", 10)
    for minute in (11, 12):
        answer = ask(w, w.receipt, minute)
        assert (answer["result"], answer["open_decisions"], answer["needs_new_approval"]) == ("hold", [], False)
    assert open_decisions(w.store) == []


@pytest.mark.parametrize("end", ["paid", "revoked"])
def test_an_approval_that_is_over_leaves_nothing_to_decide(world, end):
    w = world(SIGNED)
    if end == "paid":
        assert pay(w, w.receipt, 5).status == SEALED
    else:
        with clock(5):
            revoke_approval(w.store, w.id, w.bundles, "alice", "payer", "wrong supplier")
    new_approval(w, 6, None, {**REQUEST, "params": {**PARAMS, "obligation": "INV-4"}})
    other = [r for r in w.store.all() if r.decision_id != w.id][0]
    alert_opens_and_closes(w, other, 10)
    answer = ask(w, w.receipt, 20)
    assert (answer["result"], answer["open_decisions"], answer["needs_new_approval"]) == ("hold", [], False)


def test_a_false_reference_blames_only_the_approval_that_made_it(world):
    w = world(SIGNED)
    _, hold = alert_opens_and_closes(w, w.receipt, 10)
    wrong = ask(w, new_approval(w, 16, hold | {"event_id": "PC-missing"}), 17)
    assert "not on record" in " ".join(wrong["reasons"])
    good = ask(w, new_approval(w, 18, wrong), 19)
    assert "not on record" not in " ".join(good["reasons"])
