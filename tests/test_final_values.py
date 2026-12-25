"""A mandate was revoked, then its source said "active" again. A fresh approval must not revive it."""
import copy
from unittest.mock import patch

import pytest
import yaml

from dam_verify.conditions import BREACHED, HOLDING, UNKNOWN, condition_definition_hash, evaluate_condition, evaluate_conditions
from dam_verify.engine import approve, check_conditions, pre_commit_check, revalidate, seal, verify_action
from dam_verify.open_decisions import open_decisions
from dam_verify.receipt import AUTHORIZED, NEEDS_HUMAN_REVIEW, SEALED
from test_pre_commit_check import REQUEST, World, at, policy

FINAL = ["revoked"]


def clock(minute):
    # The engine's own globals: other test modules may have loaded a second copy under the same name.
    return patch.dict(pre_commit_check.__globals__, now_iso=lambda: at(minute))


def body(final=FINAL, **rule):
    out = policy(**rule)
    out["conditions"][0] |= {"expected_value": "active"}
    if final is not None:
        out["conditions"][0]["final_values"] = final
    return out


class Mandate(World):
    def source(self, value, minute, **extra):
        super().source("active" if value == "none" else value, minute, **extra)

    def ask(self, receipt, minute):
        with clock(minute):
            return pre_commit_check(self.store, receipt.decision_id, self.bundles, self.observations, at(minute))

    def check(self, minute):
        return self.ask(self.receipt, minute)

    def seal(self, minute):
        with clock(minute):
            receipt = seal(self.store.load(self.id), {"canonical_action": self.receipt.request["canonical_action"]},
                           self.bundles, self.observations, at(minute))
        self.store.save(receipt)
        return receipt

    def again(self, minute, hold=None):
        with clock(minute):
            receipt = verify_action(REQUEST, self.bundles, self.observations, at(minute))
            approve(receipt, "alice", self.bundles, "payer", approval_ttl_seconds=6 * 3600, resolves_hold=hold)
        self.store.save(receipt)
        return receipt


@pytest.fixture
def mandate(tmp_path):
    return lambda *args, **rule: Mandate(tmp_path, body(*args, **rule))


@pytest.mark.parametrize("rule", [{}, {"after_condition_failure": "recheck"}, {"after_condition_failure": "reapproval"}])
@pytest.mark.parametrize("names_hold", [True, False])
def test_no_approval_revives_a_revoked_mandate(mandate, rule, names_hold):
    m = mandate(**rule)
    m.source("revoked", 3)
    held = m.check(4)
    assert held["result"] == "hold" and held["final_conditions"] == ["no_alert"]
    m.source("active", 10)
    old, new = m.check(11), m.ask(m.again(12, held if names_hold else None), 13)
    for answer in (old, new):
        assert answer["result"] == "hold" and answer["final_conditions"] == ["no_alert"]
        assert answer["needs_new_approval"] is False and answer["open_decisions"] == []
        assert any("'revoked' was seen" in reason and "final" in reason for reason in answer["reasons"])


def test_another_open_question_does_not_offer_a_new_approval_as_the_way_out(mandate):
    rule = {"requires_adoption_record": True, "late_adoption_record": "reapproval"}
    m = mandate(**rule)
    m.policy(body(**rule) | {"adoption": {"record": {"ref": "minutes", "digest": "sha256:1"}}})
    assert m.check(2)["needs_new_approval"] is True
    m.source("revoked", 3)
    assert m.check(4)["needs_new_approval"] is False


def test_a_suspension_still_ends(mandate):
    m = mandate(after_condition_failure="reapproval")
    m.source("suspended", 3)
    m.check(4)
    m.source("active", 10)
    held = m.check(11)
    assert held["needs_new_approval"] is True and held["final_conditions"] == []
    assert m.ask(m.again(12, held), 13)["result"] == "usable"


def test_without_final_values_nothing_changes(mandate):
    m = mandate(None)
    m.source("revoked", 3)
    held = m.check(4)
    m.source("active", 10)
    assert m.ask(m.again(12, held), 13)["result"] == "usable"
    plain = policy()["conditions"]
    assert condition_definition_hash(plain) != condition_definition_hash([plain[0] | {"final_values": FINAL}])


def test_a_revocation_seen_by_a_refused_request_counts(mandate):
    m = mandate()
    m.source("revoked", 3)
    m.store.save(verify_action(REQUEST, m.bundles, m.observations, at(4)))
    m.source("active", 10)
    assert m.ask(m.again(12), 13)["final_conditions"] == ["no_alert"]


def test_revalidation_cannot_overwrite_the_reading(mandate):
    m = mandate()
    m.source("revoked", 3)
    refused = verify_action(REQUEST, m.bundles, m.observations, at(4))
    m.store.save(refused)
    m.source("active", 10)
    out = revalidate(refused, m.bundles, m.observations, at(11), approver="alice", approver_role="payer")
    m.store.save(out)
    assert out.status == NEEDS_HUMAN_REVIEW and "final" in out.findings[-1]["finding"]
    assert out.check["conditions"]["conditions"]["no_alert"]["observed_value"] == "revoked"
    assert m.ask(m.again(12), 13)["result"] == "hold"


def test_a_revocation_found_after_the_seal_stops_the_next_act(mandate):
    m = mandate()
    assert m.seal(2).status == SEALED
    m.source("revoked", 3)
    child, = check_conditions(m.store, m.bundles, m.observations, at(4))
    m.source("active", 10)
    m.store.save(revalidate(child, m.bundles, m.observations, at(11), approver="alice", approver_role="payer"))
    other = verify_action(REQUEST | {"params": REQUEST["params"] | {"obligation": "INV-4"}}, m.bundles, m.observations, at(12))
    approve(other, "alice", m.bundles, "payer", approval_ttl_seconds=6 * 3600)
    m.store.save(other)
    answer = m.ask(other, 13)
    assert answer["result"] == "hold" and answer["final_conditions"] == ["no_alert"]


def test_revalidation_asks_the_store_what_other_checks_saw(mandate):
    m = mandate()
    m.source("suspended", 1)
    paused = verify_action(REQUEST, m.bundles, m.observations, at(2))  # this one never read the revocation
    m.store.save(paused)
    m.source("revoked", 3)
    m.check(4)
    m.source("active", 10)
    again = lambda **kw: revalidate(copy.deepcopy(paused), m.bundles, m.observations, at(11),  # noqa: E731
                                    approver="alice", approver_role="payer", **kw)
    out = again(store=m.store)
    assert out.status == NEEDS_HUMAN_REVIEW and "final" in out.findings[-1]["finding"]
    # Without the store it cannot know. The check before the act still holds.
    alone = again()
    assert alone.status == AUTHORIZED
    m.store.save(alone)
    assert m.ask(alone, 12)["final_conditions"] == ["no_alert"]


def _in_another_workflow(m, final):
    other = body(final) | {"workflow": "refunds"}
    (m.root / "policy" / "refunds.yaml").write_text(yaml.safe_dump(other))
    (m.root / "observations" / "refunds.yaml").write_text(yaml.safe_dump({"observations": {"fraud_source": m.reading}}))
    with clock(12):
        receipt = verify_action(REQUEST | {"workflow": "refunds"}, m.bundles, m.observations, at(12))
        approve(receipt, "alice", m.bundles, "payer", approval_ttl_seconds=6 * 3600)
    m.store.save(receipt)
    return m.ask(receipt, 13)


@pytest.mark.parametrize("final, result", [(FINAL, "hold"), (None, "usable")])
def test_a_revoked_mandate_is_ended_in_every_workflow_whose_policy_says_so(mandate, final, result):
    m = mandate()
    m.source("revoked", 3)
    m.check(4)
    m.source("active", 10)
    assert _in_another_workflow(m, final)["result"] == result


def test_a_suspension_elsewhere_does_not_end_anything_here(mandate):
    m = mandate()
    m.source("suspended", 3)
    m.check(4)
    m.source("active", 10)
    assert _in_another_workflow(m, FINAL)["result"] == "usable"


def test_another_mandate_is_not_touched(mandate):
    m = mandate()
    m.source("revoked", 3)
    m.check(4)
    other = body()
    other["conditions"][0]["source_ref"] = "another_mandate"
    m.policy(other)
    path = m.root / "observations" / "vendor_payment.yaml"
    path.write_text(yaml.safe_dump({"observations": {"another_mandate": {"observed_value": "active", "last_validated_at": at(10)}}}))
    assert m.ask(m.again(12), 13)["final_conditions"] == []


class Two(Mandate):
    """Two conditions, and a rule that is content when one of them holds."""

    def source(self, value, minute, **extra):
        super().source(value, minute, **extra)
        seen = {"fraud_source": self.reading, "second": {"observed_value": "ok", "last_validated_at": at(minute)}}
        (self.root / "observations" / "vendor_payment.yaml").write_text(yaml.safe_dump({"observations": seen}))


@pytest.fixture
def two(tmp_path):
    out = body()
    out["conditions"].append({"condition_id": "second", "source_ref": "second", "operator": "eq", "expected_value": "ok",
                              "max_age_seconds": 3600})
    out["authority_rules"][0]["compensation"] = {"mode": "k_of_n", "k": 1, "members": ["no_alert", "second"]}
    return Two(tmp_path, out)


def test_compensation_covers_a_suspension_at_every_step(two):
    two.source("suspended", 3)
    assert verify_action(REQUEST, two.bundles, two.observations, at(4)).check["conditions"]["holds"] is True
    assert two.check(4)["result"] == "usable"
    assert two.seal(5).status == SEALED
    assert check_conditions(two.store, two.bundles, two.observations, at(6)) == []


def test_compensation_never_covers_a_final_value(two):
    two.source("revoked", 3)
    refused = verify_action(REQUEST, two.bundles, two.observations, at(4))
    assert refused.status == NEEDS_HUMAN_REVIEW and refused.check["conditions"]["compensation"]["applied"] is False
    out = revalidate(refused, two.bundles, two.observations, at(4), approver="alice", approver_role="payer")
    assert out.status == NEEDS_HUMAN_REVIEW
    assert two.seal(5).status == NEEDS_HUMAN_REVIEW  # nobody asked pre_commit_check() first
    assert two.check(6)["result"] == "hold"


def test_a_final_value_that_went_stale_is_not_covered_either(two):
    two.source("revoked", 3)
    seen = {"fraud_source": two.reading, "second": {"observed_value": "ok", "last_validated_at": at(70)}}
    (two.root / "observations" / "vendor_payment.yaml").write_text(yaml.safe_dump({"observations": seen}))
    assert two.seal(71).status == NEEDS_HUMAN_REVIEW


@pytest.mark.parametrize("since, basis", [(1, "not_holding"), (4, "held"), (None, "unknown")])
def test_a_revocation_learned_after_the_act_is_placed_in_time(two, since, basis):
    assert two.seal(2).status == SEALED
    two.source("revoked", 5, **({} if since is None else {"effective_at": at(since)}))
    child, = check_conditions(two.store, two.bundles, two.observations, at(6))
    assert child.check["late_finding"]["basis_at_execution"] == basis


def test_a_policy_that_names_the_value_later_reaches_back(mandate):
    m = mandate(None)
    m.source("revoked", 3)
    m.check(4)
    m.source("active", 10)
    m.policy(body())
    assert m.ask(m.again(12), 13)["final_conditions"] == ["no_alert"]


@pytest.mark.parametrize("final", [[], None, "revoked", {"revoked": True}, ["active"], ["revoked", "active"]])
def test_a_list_that_makes_no_sense_is_unknown_not_ignored(final):
    definition = body()["conditions"][0] | {"final_values": final}
    assert evaluate_condition(definition, {"observed_value": "active", "last_validated_at": at(0)}, at(1)) == UNKNOWN
    out = evaluate_conditions([definition], {"fraud_source": {"observed_value": "active", "last_validated_at": at(0)}}, at(1))
    assert out["holds"] is False and "final" not in out["conditions"]["no_alert"]


def test_the_reading_itself_is_judged_as_before():
    definition = body()["conditions"][0]
    seen = lambda value: evaluate_condition(definition, {"observed_value": value, "last_validated_at": at(0)}, at(1))  # noqa: E731
    assert (seen("active"), seen("suspended"), seen("revoked")) == (HOLDING, BREACHED, BREACHED)


def test_the_check_spends_nothing(mandate):
    m = mandate()
    m.source("revoked", 3)
    before = copy.deepcopy(m.store.load(m.id).to_dict())
    m.check(4)
    assert m.store.load(m.id).to_dict() == before and m.store.load(m.id).status == AUTHORIZED
    assert open_decisions(m.store) == []
