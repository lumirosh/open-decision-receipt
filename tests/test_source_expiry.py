"""A source may say how long its own answer can be relied on. It can shorten our trust, never extend it."""
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from dam_verify.conditions import evaluate_conditions
from dam_verify.receipt import NEEDS_HUMAN_REVIEW, SEALED
from test_pre_commit_check import World, at, policy, world  # noqa: F401  (world is a fixture)

SCHEMA = json.loads((Path(__file__).parent.parent / "schemas/decision-receipt.schema.json").read_text())
MANDATE = {"condition_id": "mandate_active", "source_ref": "status_list", "operator": "eq", "expected_value": "active",
           "max_age_seconds": 24 * 3600}


def state(minute, max_age=24 * 3600, **observation):
    seen = {"observed_value": "active", "last_validated_at": at(0), **observation}
    result = evaluate_conditions([{**MANDATE, "max_age_seconds": max_age}], {"status_list": seen}, at(minute))
    return result["conditions"]["mandate_active"], result["holds"]


@pytest.mark.parametrize("minute, expected", [(19, "holding"), (20, "stale"), (60, "stale")])
def test_the_sources_own_expiry_ends_reliance_even_when_the_policy_allows_longer(minute, expected):
    detail, holds = state(minute, expires_at=at(20))
    assert (detail["state"], holds) == (expected, expected == "holding")


def test_a_later_expiry_does_not_stretch_the_policys_own_limit():
    assert state(30, max_age=600, expires_at=at(600))[0]["state"] == "stale"


def test_reading_an_expired_list_again_does_not_renew_it():
    detail, holds = state(60, expires_at=at(20), retrieved_at=at(60))
    assert not holds
    assert (detail["last_validated_at"], detail["expires_at"], detail["retrieved_at"]) == (at(0), at(20), at(60))


@pytest.mark.parametrize("value", ["", "soon", 1797037200, "2026-12-23T09:20:00"])
def test_an_expiry_we_cannot_read_is_unknown_not_ignored(value):
    assert state(5, expires_at=value)[0]["state"] == "unknown"


def test_a_source_that_states_no_expiry_behaves_as_before():
    detail, holds = state(60)
    assert holds and "expires_at" not in detail


def test_the_check_before_the_act_and_the_seal_after_it_both_honour_it(world):  # noqa: F811
    w = world()
    w.source("none", 1, expires_at=at(20))
    assert w.check(19)["result"] == "usable"
    held = w.check(25)
    assert held["result"] == "hold" and "stale" in held["reasons"][0]
    assert w.seal(25).status == NEEDS_HUMAN_REVIEW


def test_a_sealed_receipt_keeps_the_expiry_and_stays_valid(world):  # noqa: F811
    w = world()
    w.source("none", 1, expires_at=at(20), retrieved_at=at(2))
    sealed = w.seal(5)
    assert sealed.status == SEALED
    assert at(20) in json.dumps(sealed.to_dict())
    assert not list(Draft202012Validator(SCHEMA).iter_errors(sealed.to_dict()))
