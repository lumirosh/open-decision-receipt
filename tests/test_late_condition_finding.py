"""Late findings: when did a condition change, and when did we learn it?

A post-seal condition check must keep two facts apart:
  * the condition stopped holding after the action ran (the basis held at execution);
  * the condition had already stopped holding when the action ran, and was learned later.
Only a source-asserted ``effective_at`` separates them. Without one, the relation is
unknown, never "held". A condition holding again now cannot validate an execution
that ran on a broken basis.
"""
import importlib.util
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for module_name in list(sys.modules):
    if module_name == "dam_verify" or module_name.startswith("dam_verify."):
        del sys.modules[module_name]

from dam_verify.conditions import ObservationsStore  # noqa: E402
from dam_verify.engine import (  # noqa: E402
    BundleStore,
    ReceiptStore,
    check_conditions,
    revalidate,
    seal,
    verify_action,
    watch,
)
from dam_verify.receipt import AUTHORIZED, NEEDS_HUMAN_REVIEW, SEALED, Receipt  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "conditioned_containment.yaml"
SCHEMA = json.loads((ROOT / "schemas" / "decision-receipt.schema.json").read_text())
WORKFLOW = "conditioned_containment"


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@pytest.fixture
def stores(tmp_path):
    bundles_dir = tmp_path / "bundles"
    bundles_dir.mkdir()
    (bundles_dir / f"{WORKFLOW}.yaml").write_text(FIXTURE.read_text())
    return BundleStore(bundles_dir), ReceiptStore(tmp_path / "receipts"), tmp_path


def _observations(tmp_path, values) -> ObservationsStore:
    directory = tmp_path / "obs"
    directory.mkdir(exist_ok=True)
    (directory / f"{WORKFLOW}.yaml").write_text(yaml.safe_dump({"observations": values}))
    return ObservationsStore(directory)


def _holding(at: str) -> dict:
    return {
        "threat_intel_indicator": {"observed_value": "ACTIVE", "last_validated_at": at},
        "asset_criticality": {"observed_value": "TIER2", "last_validated_at": at},
    }


def _request() -> dict:
    return {
        "actor": "containment_agent_v2",
        "workflow": WORKFLOW,
        "action": "isolate_host",
        "risk_class": "high",
        "context_refs": ["threat_intel_indicator", "asset_criticality"],
        "params": {"host": "HOST-7734"},
    }


def _execution() -> dict:
    return {
        "executed_by": "containment_agent_v2",
        "execution_result": "success",
        "canonical_action": {
            "workflow": WORKFLOW,
            "action_type": "isolate_host",
            "parameters": {"host": "HOST-7734"},
        },
    }


def _sealed_parent(bundles, receipts, tmp_path):
    checked_at = _iso(datetime.now(timezone.utc))
    observations = _observations(tmp_path, _holding(checked_at))
    receipt = verify_action(_request(), bundles, observations=observations, evaluated_at=checked_at)
    parent = seal(receipt, _execution(), bundles, observations=observations, evaluated_at=checked_at)
    assert parent.status == SEALED
    receipts.save(parent)
    return parent


def _late_check(bundles, receipts, tmp_path, parent, *, effective_offset=None, stale=False,
                discovered_offset=timedelta(hours=1)):
    executed = _parse(parent.execution["executed_at"])
    discovered = executed + discovered_offset
    validated = discovered - (timedelta(hours=2) if stale else timedelta(seconds=60))
    values = _holding(_iso(validated))
    values["threat_intel_indicator"]["observed_value"] = "REVOKED"
    if effective_offset is not None:
        values["threat_intel_indicator"]["effective_at"] = _iso(executed + effective_offset)
    observations = _observations(tmp_path, values)
    children = check_conditions(receipts, bundles, observations, evaluated_at=_iso(discovered))
    return children, observations, _iso(discovered)


def _finding(child) -> dict:
    return child.check["late_finding"]


def test_condition_already_not_holding_at_execution_is_a_late_finding(stores):
    bundles, receipts, tmp_path = stores
    parent = _sealed_parent(bundles, receipts, tmp_path)
    before = parent.to_dict()

    children, _, discovered_at = _late_check(
        bundles, receipts, tmp_path, parent, effective_offset=-timedelta(minutes=10))

    assert len(children) == 1
    finding = _finding(children[0])
    assert finding["basis_at_execution"] == "not_holding"
    assert finding["executed_at"] == parent.execution["executed_at"]
    assert finding["discovered_at"] == discovered_at
    indicator = finding["conditions"]["threat_indicator_active"]
    assert indicator["relation"] == "not_holding_at_execution"
    # What the record held at execution stays visible next to the late finding.
    assert indicator["observed_at_execution"] == "ACTIVE"
    assert indicator["validated_at_execution"] is not None
    assert any("late finding" in f["finding"] for f in children[0].findings)
    assert list(Draft202012Validator(SCHEMA).iter_errors(children[0].to_dict())) == []

    event = receipts.events_for(parent.decision_id)[0]
    assert event["event_type"] == "ConditionCheckEvent"
    assert event["basis_at_execution"] == "not_holding"
    assert event["parent_executed_at"] == parent.execution["executed_at"]
    assert event["evaluated_at"] == discovered_at
    assert receipts.load(parent.decision_id).to_dict() == before  # parent immutable


@pytest.mark.parametrize(("second_effective", "relation", "legacy", "expected"), [
    ("09:30", "changed_after_execution", False, "held"),
    ("09:19", "not_holding_at_execution", False, "not_holding"),
    (None, "unknown", False, "unknown"),
    ("09:30", "changed_after_execution", True, "unknown"),
])
def test_late_finding_uses_historical_threshold(stores, monkeypatch, second_effective, relation, legacy, expected):
    from copy import deepcopy
    from dam_verify.conditions import evaluate_conditions
    from dam_verify.engine import late_finding

    bundles, _, tmp_path = stores
    path = tmp_path / "bundles" / f"{WORKFLOW}.yaml"
    bundle = yaml.safe_load(path.read_text())
    definitions = bundle["conditions"]
    policy = {"mode": "k_of_n", "k": 1,
              "members": ["threat_indicator_active", "host_not_critical"]}
    bundle["authority_rules"][0]["compensation"] = policy
    path.write_text(yaml.safe_dump(bundle))
    executed = "2026-11-02T09:20:00Z"
    discovered = "2026-11-02T09:40:00Z"
    monkeypatch.setitem(seal.__globals__, "now_iso", lambda: executed)
    observations_at_execution = _observations(tmp_path, _holding(executed))
    receipt = verify_action({**_request(), "compensation": policy}, bundles,
                            observations=observations_at_execution, evaluated_at=executed)
    parent = seal(receipt, _execution(), bundles, observations=observations_at_execution, evaluated_at=executed)
    assert parent.status == SEALED
    assert not list(Draft202012Validator(SCHEMA).iter_errors(parent.to_dict()))
    original = parent.check["conditions_at_execution"]
    if legacy:
        parent = deepcopy(parent)
        original = parent.check["conditions_at_execution"]
        original["compensation"].pop("k", None)
        original["compensation"].pop("members", None)
    observations = _holding(discovered)
    observations["threat_intel_indicator"].update(observed_value="REVOKED", effective_at="2026-11-02T09:15:00Z")
    observations["asset_criticality"]["observed_value"] = "TIER1"
    if second_effective:
        observations["asset_criticality"]["effective_at"] = f"2026-11-02T{second_effective}:00Z"
    # The current bundle's threshold is not the rule for judging past execution.
    current = evaluate_conditions(definitions, observations, discovered, {**policy, "k": 2})
    assert original["holds"] and original["compensation"]["applied"]
    assert not current["holds"]
    finding = late_finding(parent, current, discovered)
    assert finding["conditions"]["threat_indicator_active"]["relation"] == "not_holding_at_execution"
    assert finding["conditions"]["host_not_critical"]["relation"] == relation
    assert finding["basis_at_execution"] == expected


def test_condition_changed_after_execution_keeps_basis_held(stores):
    bundles, receipts, tmp_path = stores
    parent = _sealed_parent(bundles, receipts, tmp_path)

    children, _, _ = _late_check(bundles, receipts, tmp_path, parent, effective_offset=timedelta(minutes=10))

    finding = _finding(children[0])
    assert finding["basis_at_execution"] == "held"
    assert finding["conditions"]["threat_indicator_active"]["relation"] == "changed_after_execution"


@pytest.mark.parametrize(("field", "value", "relation", "offset"), [
    ("name", "new_indicator_condition", "changed_after_execution", 10),
    ("expected_value", "OTHER", "changed_after_execution", 10),
    ("expected_value", "OTHER", "not_holding_at_execution", -10),
])
def test_late_finding_does_not_judge_execution_against_a_changed_rule(stores, field, value, relation, offset):
    bundles, receipts, tmp_path = stores
    parent = _sealed_parent(bundles, receipts, tmp_path)
    path = tmp_path / "bundles" / f"{WORKFLOW}.yaml"
    bundle = yaml.safe_load(path.read_text())
    bundle["conditions"][0][field] = value
    path.write_text(yaml.safe_dump(bundle))

    children, _, _ = _late_check(bundles, receipts, tmp_path, parent, effective_offset=timedelta(minutes=offset))
    finding = _finding(children[0])
    assert next(iter(finding["conditions"].values()))["relation"] == relation
    assert finding["basis_at_execution"] == "unknown"
    assert receipts.load(parent.decision_id).to_dict() == parent.to_dict()


def test_missing_effective_at_is_unknown_not_held(stores):
    bundles, receipts, tmp_path = stores
    parent = _sealed_parent(bundles, receipts, tmp_path)

    children, _, _ = _late_check(bundles, receipts, tmp_path, parent)

    finding = _finding(children[0])
    assert finding["basis_at_execution"] == "unknown"
    assert finding["conditions"]["threat_indicator_active"]["relation"] == "unknown"


def test_stale_finding_has_unknown_relation_even_with_effective_at(stores):
    bundles, receipts, tmp_path = stores
    parent = _sealed_parent(bundles, receipts, tmp_path)

    children, _, _ = _late_check(
        bundles, receipts, tmp_path, parent, effective_offset=-timedelta(minutes=10), stale=True)

    finding = _finding(children[0])
    assert finding["basis_at_execution"] == "unknown"
    assert {entry["state"] for entry in finding["conditions"].values()} == {"stale"}


def test_effective_at_later_than_discovery_is_unknown(stores):
    bundles, receipts, tmp_path = stores
    parent = _sealed_parent(bundles, receipts, tmp_path)

    children, _, _ = _late_check(bundles, receipts, tmp_path, parent, effective_offset=timedelta(hours=3))

    assert _finding(children[0])["basis_at_execution"] == "unknown"


def test_revalidation_refused_when_basis_was_not_holding_at_execution(stores):
    bundles, receipts, tmp_path = stores
    parent = _sealed_parent(bundles, receipts, tmp_path)
    children, _, discovered_at = _late_check(
        bundles, receipts, tmp_path, parent, effective_offset=-timedelta(minutes=10))
    child = children[0]

    cleared = _observations(tmp_path, _holding(discovered_at))
    result = revalidate(child, bundles, cleared, evaluated_at=discovered_at)

    assert result.status == NEEDS_HUMAN_REVIEW
    assert "human disposition" in result.findings[-1]["finding"]
    with pytest.raises(ValueError):
        seal(result, _execution(), bundles, observations=cleared, evaluated_at=discovered_at)


@pytest.mark.parametrize("offset", [timedelta(minutes=10), None])
def test_revalidation_of_past_execution_is_review_only(stores, offset):
    bundles, receipts, tmp_path = stores
    parent = _sealed_parent(bundles, receipts, tmp_path)
    children, _, discovered_at = _late_check(
        bundles, receipts, tmp_path, parent, effective_offset=offset)

    cleared = _observations(tmp_path, _holding(discovered_at))
    result = revalidate(children[0], bundles, cleared, evaluated_at=discovered_at)

    assert result.status == NEEDS_HUMAN_REVIEW
    assert result.check["conditions"]["holds"]
    from dam_verify.engine import approve
    with pytest.raises(ValueError, match="historical review"):
        approve(result, "reviewer", bundles, "reviewer")
    with pytest.raises(ValueError, match="historical review"):
        seal(result, _execution(), bundles, observations=cleared, evaluated_at=discovered_at)


def test_late_check_is_idempotent(stores):
    bundles, receipts, tmp_path = stores
    parent = _sealed_parent(bundles, receipts, tmp_path)
    _, observations, discovered_at = _late_check(
        bundles, receipts, tmp_path, parent, effective_offset=-timedelta(minutes=10))

    assert check_conditions(receipts, bundles, observations, evaluated_at=discovered_at) == []


# ------------------------------------------------- payment run: Fixture 03, scenario V4

def _load_demo():
    spec = importlib.util.spec_from_file_location("ap_payment_run_demo_late", ROOT / "scripts" / "ap-payment-run-demo.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_payment_run_late_alert_separates_payments_before_and_after_the_alert():
    """9a sealed all twelve payments on an 08:58 'no alert' answer while a real alert
    opened at 09:15. At 09:40 the alert is learned, effective 09:15."""
    demo = _load_demo()

    def freeze_feed(world):
        source = world.sources["fraud_alerts"]
        source.truth, source.mode = demo.ALERTED_VENDOR, "frozen"

    run = demo.simulate([("09:15", "true alert, source frozen", freeze_feed)])
    sealed = [r for r in run["results"] if r["gate"] == "PASS" and r["receipt_status"] == SEALED]
    assert len(sealed) == 12

    with tempfile.TemporaryDirectory(prefix="odr-late-") as tmp, \
            demo.simulated_clock(demo.SimClock(demo.at("09:40"))):
        tmp = Path(tmp)
        receipts = ReceiptStore(tmp / "receipts")
        for row in sealed:
            receipts.save(Receipt(**row["receipt"]))
        world = demo.World(tmp / "world")
        world.root.mkdir(parents=True, exist_ok=True)
        world.observations["fraud_alerts"] = {
            "observed_value": demo.ALERTED_VENDOR,
            "last_validated_at": demo.at("09:40"),
            "effective_at": demo.at("09:15"),
        }
        bundles, observations = world.bundles(), world.observation_store()
        children = check_conditions(receipts, bundles, observations, evaluated_at=demo.at("09:40"))

        invoice_of = {row["decision_id"]: row["invoice"] for row in sealed}
        basis = {invoice_of[c.parent_receipt_id]: c.check["late_finding"]["basis_at_execution"] for c in children}
        assert basis == {
            **{f"INV-00{n}": "held" for n in range(1, 7)},
            **{inv: "not_holding" for inv in ("INV-007", "INV-008", "INV-009", "INV-010", "INV-011", "INV-012")},
        }

        seventh = next(c for c in children if invoice_of[c.parent_receipt_id] == "INV-007")
        indicator = seventh.check["late_finding"]["conditions"]["fraud-alert-clear"]
        assert indicator["validated_at_execution"] == demo.at("08:58")  # the answer's time, not the check time
        assert indicator["effective_at"] == demo.at("09:15")
        assert list(Draft202012Validator(SCHEMA).iter_errors(seventh.to_dict())) == []

        world.observations["fraud_alerts"] = {"observed_value": "none", "last_validated_at": demo.at("09:40")}
        resumed = revalidate(seventh, bundles, world.observation_store(), evaluated_at=demo.at("09:40"),
                             approver=demo.CONTROLLER, approver_role=demo.CONTROLLER_ROLE)
        assert resumed.status == NEEDS_HUMAN_REVIEW  # no second authorization for the paid invoice

        assert check_conditions(receipts, bundles, observations, evaluated_at=demo.at("09:40")) == []
        assert all(receipts.load(row["decision_id"]).status == SEALED for row in sealed)


def test_approver_role_removed_after_use_does_not_reopen_sealed_payments():
    """An approver leaving later does not make an approval that was valid when used invalid."""
    demo = _load_demo()
    run = demo.simulate([("09:15", "fraud alert", demo.fraud_alert)])
    sealed = [r for r in run["results"] if r["gate"] == "PASS"]
    assert len(sealed) == 6

    with tempfile.TemporaryDirectory(prefix="odr-role-") as tmp, \
            demo.simulated_clock(demo.SimClock(demo.at("09:40"))):
        tmp = Path(tmp)
        receipts = ReceiptStore(tmp / "receipts")
        for row in sealed:
            receipts.save(Receipt(**row["receipt"]))
        world = demo.World(tmp / "world")
        world.root.mkdir(parents=True, exist_ok=True)
        demo.controller_revoked(world)
        bundles = world.bundles()
        assert watch(receipts, bundles) == []
        assert check_conditions(receipts, bundles, world.observation_store(), evaluated_at=demo.at("09:40")) == []
