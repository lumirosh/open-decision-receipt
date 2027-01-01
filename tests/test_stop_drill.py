"""The drill must notice a stop that does not stop, and must not claim what it did not see."""
import copy
import json
from pathlib import Path

import pytest
import yaml

from dam_verify import engine, stop_drill
from dam_verify.cli import main

POLICY = """
workflow: pay
version: 1
human_gate:
  allowed_roles: [boss]
  role_assignments:
    boss: [maya]
authority_rules:
  - actors: [bot]
    risk_classes: [high]
    allowed_actions: [send_payment, send_refund]
    requires_human: true
    basis: finance
  - actors: [reader]
    risk_classes: [low]
    allowed_actions: [read_balance]
    requires_human: false
    basis: reporting
"""
PAYMENT, REFUND, READ = "bot / high / send_payment", "bot / high / send_refund", "reader / low / read_balance"


@pytest.fixture
def policy():
    return yaml.safe_load(POLICY)


def rows(report, action):
    return {r["stop"]: r for r in report["results"] if r["action"] == action}


def test_every_way_stops_new_and_already_approved_work_and_the_policy_is_untouched(policy):
    before = copy.deepcopy(policy)
    report = stop_drill.drill(policy)
    assert report["running"] == [PAYMENT, REFUND, READ]
    assert report["failed"] == []
    assert len(report["results"]) == 8 + 8 + 7
    assert policy == before


def test_it_says_what_else_stopped(policy):
    payment = rows(stop_drill.drill(policy), PAYMENT)
    assert payment["deny it by name"]["also_stopped"] == []
    assert payment["mark its rule revoked"]["also_stopped"] == [REFUND]
    assert payment["remove every approver"]["also_stopped"] == [REFUND]
    assert payment["deny it, forget to say who"]["also_stopped"] == [REFUND, READ]


def test_work_nobody_approves_is_named_because_removing_approvers_cannot_stop_it(policy):
    report = stop_drill.drill(policy)
    assert report["no_person_approves"] == [READ]
    assert "remove every approver" not in rows(report, READ)
    assert "Nobody approves this work" in stop_drill.render(report)


@pytest.mark.parametrize("name, broken, missed", [
    ("_denial", lambda bundle, req: None, {
        "deny it by name", "deny it for everyone (*)", "deny everything (*)",
        "deny it, forget the brackets", "deny it, forget to say who"}),
    ("_expired", lambda rule: False, {"let its rule expire"}),
])
def test_the_drill_notices_an_engine_that_ignores_a_stop(policy, monkeypatch, name, broken, missed):
    monkeypatch.setattr(engine, name, broken)
    failed = stop_drill.drill(policy)["failed"]
    assert {r["stop"] for r in failed} == missed
    assert "STILL RUNS" in stop_drill.render(stop_drill.drill(policy))


def test_the_drill_notices_when_only_the_old_approval_gets_through(policy, monkeypatch):
    """New work is refused and the screen looks right, but yesterday's approval still works."""
    real = stop_drill.seal
    original = copy.deepcopy(policy)
    monkeypatch.setattr(stop_drill, "seal", lambda receipt, record, bundles: real(
        receipt, record, stop_drill._InMemory(original)))
    failed = stop_drill.drill(policy)["failed"]
    assert len(failed) == 23
    assert all(r["new_work_stopped"] and not r["already_approved_stopped"] for r in failed)


def test_a_stop_that_starts_something_is_a_failure(policy):
    """Two rules permit the refund, so it is refused. Revoking one of them lets it through, with nobody to approve it."""
    policy["authority_rules"].append({"actors": ["bot"], "risk_classes": ["high"], "allowed_actions": ["send_refund"],
                                      "requires_human": False, "basis": "night"})
    report = stop_drill.drill(policy)
    assert "multiple rules permit" in report["not_drilled"][REFUND]
    assert {r["stop"]: r["started"] for r in report["failed"]} == {
        "mark its rule revoked": [REFUND], "let its rule expire": [REFUND]}
    assert all(r["new_work_stopped"] and r["already_approved_stopped"] for r in report["failed"])
    assert f"STARTED by this stop: {REFUND}" in stop_drill.render(report)


def test_work_that_does_not_run_anyway_is_not_called_stopped(policy, tmp_path, capsys):
    policy["authority_rules"][0]["required_evidence"] = ["bank_details"]
    report = stop_drill.drill(policy)
    assert set(report["not_drilled"]) == {PAYMENT, REFUND}
    assert "missing evidence" in report["not_drilled"][PAYMENT]
    assert not rows(report, PAYMENT)
    policy["authority_rules"].pop()
    path = tmp_path / "pay.yaml"
    path.write_text(yaml.safe_dump(policy))
    assert main(["stop-drill", str(path)]) == 1
    assert "Nothing was drilled" in capsys.readouterr().out


def test_a_worker_who_is_the_only_approver_is_not_approved_by_the_drill(policy):
    policy["human_gate"]["role_assignments"]["boss"] = ["bot"]
    assert set(stop_drill.drill(policy)["not_drilled"]) == {PAYMENT, REFUND}


def test_command_reports_and_writes_nothing(tmp_path, monkeypatch, capsys):
    path = tmp_path / "pay.yaml"
    path.write_text(POLICY)
    monkeypatch.chdir(tmp_path)
    assert main(["stop-drill", "pay.yaml"]) == 0
    out = capsys.readouterr().out
    assert "23 of 23 stops worked." in out and "does not show that the system doing the work asks it" in out
    assert main(["stop-drill", "pay.yaml", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["workflow"] == "pay"
    assert [p.name for p in tmp_path.iterdir()] == ["pay.yaml"]


def test_the_page_shows_what_the_command_prints(capsys):
    root = Path(__file__).resolve().parents[1]
    assert main(["stop-drill", str(root / "examples/end-to-end-artifact-bundle/authority-basis.yaml")]) == 0
    assert capsys.readouterr().out.strip() in (root / "docs/stop-drill.md").read_text()
