"""What a record could see, what it could not, and ending one approval for good."""
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from dam_verify.engine import (
    approve, authority_hash, check_conditions, pre_commit_check, revoke_approval, verify_action,
)
from dam_verify.receipt import AUTHORIZED, REVOKED, SEALED
from test_pre_commit_check import REQUEST, World, at, policy

SCHEMA = Draft202012Validator(
    json.loads((Path(__file__).parent.parent / "schemas" / "decision-receipt.schema.json").read_text()))
SIGNED = {"adopted_by": "cfo", "effective_at": at(-90), "record": {"ref": "minutes://7", "digest": "sha256:abc"}}


@pytest.fixture
def world(tmp_path):
    def build(adoption=None, **rule):
        body = policy(after_condition_failure="recheck", **rule)
        return World(tmp_path, body | ({"adoption": adoption} if adoption else {}))
    return build


def adoption_of(w):
    return w.store.load(w.id).check["policy_adoption"]


# ---- who adopted the policy

def test_an_available_adoption_record_is_referenced(world):
    w = world(SIGNED)
    assert adoption_of(w) == {"policy_version": 1, "status": "record_available", **SIGNED}
    assert w.check(5)["policy"]["adoption"] == adoption_of(w)
    assert w.seal(6).status == SEALED and not list(SCHEMA.iter_errors(w.store.load(w.id).to_dict()))


@pytest.mark.parametrize("adoption", [
    {"adopted_by": "cfo", "effective_at": at(-90)}, {**SIGNED, "record": {"ref": "minutes://7"}},
    {**SIGNED, "record": "minutes://7"}, None])
def test_a_missing_record_is_recorded_and_undoes_nothing(world, adoption):
    w = world(adoption)
    assert (adoption_of(w)["status"], adoption_of(w)["record"]) == ("record_unavailable", None)
    assert adoption_of(w)["adopted_by"] == ("cfo" if adoption else None)
    assert w.check(5)["result"] == "usable" and w.seal(6).status == SEALED


def test_losing_the_record_later_does_not_change_the_authority(world):
    w = world(SIGNED)
    lost = policy(after_condition_failure="recheck") | {"adoption": {"adopted_by": "cfo"}}
    w.policy(lost)
    assert authority_hash(lost, REQUEST) == w.receipt.check["authority_hash_at_check"]
    answer = w.check(5)
    assert answer["result"] == "usable" and answer["policy"]["adoption"]["status"] == "record_unavailable"
    assert adoption_of(w)["status"] == "record_available"  # what the approval could see stays as it was


def test_a_policy_may_require_its_adoption_record(world):
    w = world(None, requires_adoption_record=True, late_adoption_record="accept")
    answer = w.check(5)
    assert answer["result"] == "hold" and "record of its own adoption" in answer["reasons"][0]
    assert w.store.load(w.id).status == AUTHORIZED and w.store.load(w.id).authority["consumed_at"] is None
    w.policy(policy(after_condition_failure="recheck", requires_adoption_record=True,
                    late_adoption_record="accept") | {"adoption": SIGNED})
    assert w.check(6)["result"] == "usable"
    assert authority_hash(policy(requires_adoption_record=True), REQUEST) != authority_hash(policy(), REQUEST)


# ---- which observation it was

SEEN = {"observation_id": "O1", "observation_digest": "sha256:o1"}


def test_an_observation_keeps_its_identity_and_three_separate_times(world):
    w = world()
    w.source("none", -2, **SEEN, retrieved_at=at(4))
    kept = w.check(5)["conditions"]["conditions"]["no_alert"]
    assert {key: kept[key] for key in SEEN} == SEEN
    assert (kept["last_validated_at"], kept["retrieved_at"]) == (at(-2), at(4))
    assert w.store.events_for(w.id)[0]["evaluated_at"] == at(5)
    w.receipt = w.grant()
    assert not list(SCHEMA.iter_errors(w.receipt.to_dict()))


def test_fetching_it_again_does_not_make_it_newer(world):
    w = world()
    w.source("none", -2, **SEEN, retrieved_at=at(70))
    assert "stale" in w.check(70)["reasons"][0]


def test_the_same_observation_cannot_change_its_date(world):
    w = world()
    w.source("none", -2, **SEEN)
    assert w.check(5)["result"] == "usable"
    w.source("none", 70, **SEEN)  # the time it was fetched, written as the time it was made
    answer = w.check(70)
    assert answer["result"] == "hold" and "on record as made at" in answer["reasons"][0]
    w.source("none", 70, observation_id="O2")
    assert w.check(71)["result"] == "usable"


def test_fetching_the_same_failure_again_is_not_a_new_finding(world):
    w = world()
    w.seal(5)
    for minute in (40, 50):
        w.source("open", 40, observation_id="A1", retrieved_at=at(minute))
        assert len(check_conditions(w.store, w.bundles, w.observations, at(minute))) == (minute == 40)


# ---- ending one approval

def end(w, by="alice", role="payer", reason="vendor under review"):
    return revoke_approval(w.store, w.id, w.bundles, by, role, reason)


def test_a_revoked_approval_stays_ended_and_its_neighbour_does_not(world):
    w = world()
    neighbour = w.grant().decision_id
    before = w.store.load(w.id).authority
    end(w)
    ended = w.store.load(w.id)
    assert ended.status == REVOKED and not list(SCHEMA.iter_errors(ended.to_dict()))
    assert {key: ended.authority[key] for key in before} == before  # the approval itself is still readable
    assert w.store.events_for(w.id)[-1]["event_type"] == "ApprovalRevokedEvent"
    w.source("none", 30)
    answer = w.check(31)
    assert answer["result"] == "hold" and "revoked" in answer["reasons"][0]
    assert pre_commit_check(w.store, neighbour, w.bundles, w.observations, at(31))["result"] == "usable"


def test_nothing_written_later_brings_it_back(world):
    w = world()
    copy_from_before = w.store.load(w.id)
    end(w)
    with pytest.raises(ValueError, match="already revoked"):
        w.store.save(copy_from_before)
    with pytest.raises(ValueError):
        w.seal(5)
    with pytest.raises(ValueError):
        approve(w.store.load(w.id), "alice", w.bundles, "payer")
    assert w.store.load(w.id).status == REVOKED


def test_who_may_end_an_approval_and_when(world):
    w = world()
    for by, role in (("mallory", "payer"), ("alice", "auditor")):
        with pytest.raises(PermissionError):
            end(w, by=by, role=role)
    with pytest.raises(ValueError, match="reason"):
        end(w, reason="")
    assert w.store.load(w.id).status == AUTHORIZED
    w.seal(5)
    with pytest.raises(ValueError, match="cannot revoke"):
        end(w)


def test_a_policy_approved_action_also_says_whether_its_adoption_is_on_record(tmp_path):
    w = World(tmp_path, policy())
    body = policy(requires_human=False)
    w.policy(body)
    receipt = verify_action(REQUEST, w.bundles, w.observations, at(0))
    assert receipt.authority["approver"] == "policy"
    assert receipt.check["policy_adoption"]["status"] == "record_unavailable"
