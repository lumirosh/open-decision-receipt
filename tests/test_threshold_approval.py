"""The policy says one of two conditions is enough. A person must be able to act on that."""
import pytest

from dam_verify.engine import approve, revalidate, verify_action
from dam_verify.receipt import AUTHORIZED, NEEDS_HUMAN_REVIEW, SEALED
from test_final_values import two  # noqa: F401
from test_pre_commit_check import REQUEST, at


def _request(w, minute):
    return verify_action(REQUEST, w.bundles, w.observations, at(minute))


def _failed(receipt):
    return [item["condition_id"] for item in receipt.check["failed_conditions"]]


def test_a_person_can_approve_when_enough_conditions_hold(two):  # noqa: F811
    two.source("suspended", 3)
    receipt = approve(_request(two, 4), "alice", two.bundles, "payer")
    assert receipt.status == AUTHORIZED and _failed(receipt) == ["no_alert"]


def test_revalidation_ends_in_an_approval_not_in_an_error(two):  # noqa: F811
    two.source("suspended", 3, expires_at="unreadable")  # unknown: no threshold covers that
    paused = _request(two, 4)
    assert paused.check["conditions"]["holds"] is False
    two.source("suspended", 5)
    out = revalidate(paused, two.bundles, two.observations, at(6), approver="alice", approver_role="payer")
    assert out.status == AUTHORIZED and _failed(out) == ["no_alert"]


def test_too_few_conditions_still_cannot_be_approved(two):  # noqa: F811
    two.source("revoked", 3)
    with pytest.raises(ValueError, match="failed conditions"):
        approve(_request(two, 4), "alice", two.bundles, "payer")


def test_a_refused_seal_is_not_approved_on_the_strength_of_the_earlier_check(two):  # noqa: F811
    two.source("revoked", 3)
    refused = two.seal(4)
    assert refused.status == NEEDS_HUMAN_REVIEW and refused.check["conditions"]["holds"] is True
    refused.authority["consumed_at"] = None  # even if a host lost that part of the record
    with pytest.raises(ValueError, match="failed conditions"):
        approve(refused, "alice", two.bundles, "payer")


def test_a_receipt_that_does_not_show_the_threshold_is_not_approved(two):  # noqa: F811
    two.source("suspended", 3)
    old = _request(two, 4)
    del old.check["conditions"]
    with pytest.raises(ValueError, match="failed conditions"):
        approve(old, "alice", two.bundles, "payer")


def test_the_threshold_approval_can_be_sealed(two):  # noqa: F811
    two.source("suspended", 3)
    two.receipt = two.again(4)
    two.id = two.receipt.decision_id
    assert two.check(5)["result"] == "usable" and two.seal(6).status == SEALED
