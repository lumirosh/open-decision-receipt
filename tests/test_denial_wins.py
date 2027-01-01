"""A rule that denies an action stops it, whichever rule permits it and whenever the denial was added."""
import pytest

from dam_verify.engine import BundleStore, approve, canonical_action, seal, verify_action

POLICY = """
workflow: pay
version: {version}
human_gate:
  allowed_roles: [boss]
  role_assignments:
    boss: [maya]
authority_rules:
"""
RULE = """  - actors: [{actor}]
    risk_classes: [high]
    allowed_actions: {allowed}
    denied_actions: {denied}
    requires_human: true
    basis: {basis}
"""
PERMIT = RULE.format(actor="bot", allowed="[send_payment]", denied="[]", basis="finance")
STOP = RULE.format(actor="bot", allowed="[]", denied="[send_payment]", basis="emergency-stop")


def check(tmp_path, rules, version=1):
    (tmp_path / "pay.yaml").write_text(POLICY.format(version=version) + rules)
    bundles = BundleStore(tmp_path)
    request = {"workflow": "pay", "actor": "bot", "action": "send_payment", "params": {"amount": 7}}
    return bundles, verify_action(request, bundles)


def execution(receipt):
    return {"canonical_action": canonical_action("pay", "send_payment", {"amount": 7}), "result": "sent"}


@pytest.mark.parametrize("rules", [PERMIT + STOP, STOP + PERMIT])
def test_a_denial_in_another_rule_wins_in_either_order(tmp_path, rules):
    _, receipt = check(tmp_path, rules)
    assert receipt.status == "denied"
    assert receipt.findings[-1]["finding"] == "rule 'emergency-stop' denies 'send_payment' - denied"


@pytest.mark.parametrize("version", [1, 2])
def test_a_stop_added_after_approval_refuses_the_seal(tmp_path, version):
    """With the version left at 1, nothing else in the policy shows that it changed."""
    bundles, receipt = check(tmp_path, PERMIT)
    approve(receipt, "maya", bundles, "boss")
    assert receipt.status == "authorized"
    bundles, fresh = check(tmp_path, PERMIT + STOP, version)
    assert seal(receipt, execution(receipt), bundles).status != "sealed"
    assert fresh.status == "denied"


def test_without_the_stop_the_same_approval_seals(tmp_path):
    bundles, receipt = check(tmp_path, PERMIT)
    approve(receipt, "maya", bundles, "boss")
    assert seal(receipt, execution(receipt), bundles).status == "sealed"


@pytest.mark.parametrize("denied", ['["*"]', '["send_*"]', "send_payment", "[7]"])
def test_a_denial_we_cannot_read_exactly_denies_and_says_so(tmp_path, denied):
    _, receipt = check(tmp_path, RULE.format(actor="bot", allowed="[send_payment]", denied=denied, basis="finance"))
    assert receipt.status == "denied"
    assert "must list exact action names" in receipt.findings[-1]["finding"]


@pytest.mark.parametrize("stop", [
    STOP.replace("[bot]", "[other_bot]"),
    STOP.replace("risk_classes: [high]", "risk_classes: [low]"),
    STOP.replace("[send_payment]", "[delete_account]"),
    STOP + "    revoked: true\n",
    STOP + "    expires_at: '2026-01-01T00:00:00Z'\n",
])
def test_a_denial_for_something_else_or_no_longer_live_does_not_stop_it(tmp_path, stop):
    _, receipt = check(tmp_path, PERMIT + stop)
    assert receipt.status == "needs_human_review"
