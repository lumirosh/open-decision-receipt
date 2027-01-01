"""Withdraw one grant. Its child stops, and an independent grant for the same action continues."""
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from integrations.authority_continuity import reference as ac
from test_authority_continuity import approved, issue

ROOT = Path(__file__).resolve().parents[1]
PAY = """
import json, sys
from integrations.authority_continuity import reference as ac
db, operation, action = sys.argv[1:]
try: print(ac.pay(db, operation, json.loads(action), "worker", 1))
except ValueError as exc: print(exc)
"""


def pay(db, receipt):
    try:
        return ac.pay(db, receipt.decision_id, receipt.request["canonical_action"], "worker", 1)
    except ValueError as exc:
        return str(exc)


def pay_in_new_process(db, receipt):
    args = [str(db), receipt.decision_id, json.dumps(receipt.request["canonical_action"])]
    return subprocess.run([sys.executable, "-c", PAY, *args], cwd=ROOT, check=True,
                          capture_output=True, text=True).stdout.strip()


def setup(tmp_path, other_amount=7, other_line="schedule:2"):
    db = tmp_path / "ledger.sqlite"
    first, child, other = (approved(tmp_path, amount=a)[1] for a in (7, 7, other_amount))
    issue(db, first, 1, "basis-v1", "worker", 1)
    issue(db, child, 1, "basis-v1", "worker", 1, parent=first.decision_id)
    issue(db, other, 1, "basis-v1", "worker", 1, line=other_line)
    return db, first, child, other


@pytest.mark.parametrize("which", [0, 1, 2])
def test_each_grant_works_before_any_withdrawal(tmp_path, which):
    db, *grants = setup(tmp_path)
    assert pay(db, grants[which]) == "paid"


@pytest.mark.parametrize("amount, line", [(7, "schedule:1"), (7, "schedule:2"), (8, "schedule:2")])
def test_only_the_withdrawn_grant_and_its_child_stop(tmp_path, amount, line):
    db, first, child, other = setup(tmp_path, amount, line)
    assert ac.withdraw(db, first.decision_id) == {first.decision_id: "stopped", child.decision_id: "stopped"}
    # Twice, each in a process that did not see the withdrawal.
    for _ in range(2):
        assert pay_in_new_process(db, first) == "grant withdrawn"
        assert pay_in_new_process(db, child) == "grant withdrawn"
    assert pay_in_new_process(db, other) == "paid"
    assert ac.effect_count(db) == 1


def test_withdrawing_the_child_leaves_its_parent(tmp_path):
    db, first, child, _ = setup(tmp_path)
    assert ac.withdraw(db, child.decision_id) == {child.decision_id: "stopped"}
    assert pay(db, child) == "grant withdrawn"
    assert pay(db, first) == "paid"


def test_a_grandchild_stops_and_no_new_delegation_starts(tmp_path):
    db, first, child, _ = setup(tmp_path)
    grandchild, late = approved(tmp_path)[1], approved(tmp_path)[1]
    issue(db, grandchild, 1, "basis-v1", "worker", 1, parent=child.decision_id)
    ac.withdraw(db, first.decision_id)
    assert pay(db, grandchild) == "grant withdrawn"
    with pytest.raises(ValueError, match="grant withdrawn"):
        issue(db, late, 1, "basis-v1", "worker", 1, parent=child.decision_id)


def test_a_new_basis_does_not_restore_a_withdrawn_grant(tmp_path):
    db, first, _, other = setup(tmp_path)
    ac.withdraw(db, first.decision_id)
    ac.set_basis(db, 2, "basis-v2", True)
    assert pay(db, first) == "basis changed since approval; grant withdrawn"
    assert pay(db, other) == "basis changed since approval"


def test_withdrawal_says_what_it_could_not_stop(tmp_path):
    db, first, child, _ = setup(tmp_path)
    assert pay(db, child) == "paid"
    expected = {first.decision_id: "stopped", child.decision_id: "already paid"}
    assert ac.withdraw(db, first.decision_id) == expected
    assert ac.withdraw(db, first.decision_id) == expected
    assert ac.effect_count(db) == 1


def test_withdrawal_reports_an_unresolved_outcome_as_unknown(tmp_path):
    db, first, child, _ = setup(tmp_path)
    hand_over(db, first)
    assert ac.withdraw(db, first.decision_id) == {first.decision_id: "unknown", child.decision_id: "stopped"}


def test_bad_parent_and_unknown_grant_are_refused(tmp_path):
    db, first, _, _ = setup(tmp_path)
    for parent, line in (("no-such-grant", "schedule:1"), (first.decision_id, "schedule:3")):
        receipt = approved(tmp_path)[1]
        with pytest.raises(ValueError):
            issue(db, receipt, 1, "basis-v1", "worker", 1, line=line, parent=parent)
        assert pay(db, receipt) == "grant not found"
    with pytest.raises(ValueError, match="grant not found"):
        ac.withdraw(db, "no-such-grant")


def test_a_stale_parent_cannot_delegate_but_a_fresh_approval_stands_alone(tmp_path):
    """Found in review: a child registered under a parent that could no longer pay was paid."""
    db, first, _, _ = setup(tmp_path)
    ac.set_basis(db, 2, "basis-v2", True)
    fresh = approved(tmp_path)[1]
    with pytest.raises(ValueError, match="basis changed since approval"):
        issue(db, fresh, 2, "basis-v2", "worker", 1, parent=first.decision_id)
    assert pay(db, fresh) == "grant not found"
    ac.register(db, fresh, 2, "basis-v2", "worker", 1)
    assert pay(db, fresh) == "paid"


def hand_over(db, receipt):
    record = {"operation": receipt.decision_id, "approval_id": receipt.decision_id,
              "action_hash": receipt.authority["action_hash"], "old_owner": "worker", "old_epoch": 1,
              "new_owner": "observer"}
    ac.handover(db, {"d": record}, {"decision_id": "d", **record})


@pytest.mark.parametrize("state, reason", [
    ("parent used", "grant consumed"), ("parent held", "recovery hold"),
    ("line paid by the other grant", "obligation already paid"),
    ("other grant's outcome unknown", "prior outcome unknown")])
def test_a_parent_that_cannot_pay_cannot_delegate(tmp_path, state, reason):
    """The last two were found in review: the parent is unused, but its schedule line is not open."""
    db, first, _, other = setup(tmp_path, other_line="schedule:1")
    if state == "parent used": assert pay(db, first) == "paid"
    elif state == "parent held": hand_over(db, first)
    elif state == "line paid by the other grant": assert pay(db, other) == "paid"
    else: hand_over(db, other)
    late = approved(tmp_path)[1]
    with pytest.raises(ValueError, match=reason):
        issue(db, late, 1, "basis-v1", "worker", 1, parent=first.decision_id)
    assert pay(db, late) == "grant not found"


def set_expiry(db, receipt, seconds):
    value = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE grants SET expires_at=? WHERE operation=?", (value, receipt.decision_id))
    return value


def expiry(db, receipt):
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT expires_at FROM grants WHERE operation=?", (receipt.decision_id,)).fetchone()[0]


def test_a_delegated_grant_does_not_outlive_its_parent(tmp_path):
    db, first, _, _ = setup(tmp_path)
    soon = set_expiry(db, first, 60)
    late, short = approved(tmp_path)[1], approved(tmp_path, ttl=20)[1]
    issue(db, late, 1, "basis-v1", "worker", 1, parent=first.decision_id)
    issue(db, short, 1, "basis-v1", "worker", 1, parent=first.decision_id)
    assert expiry(db, late) == soon
    assert datetime.fromisoformat(expiry(db, short)) < datetime.fromisoformat(soon)
    set_expiry(db, first, -1)
    with pytest.raises(ValueError, match="approval expired"):
        issue(db, approved(tmp_path)[1], 1, "basis-v1", "worker", 1, parent=first.decision_id)


def test_stopped_is_about_the_grant_not_the_payment(tmp_path):
    db, first, _, other = setup(tmp_path, other_line="schedule:1")
    assert pay(db, other) == "paid"
    assert ac.withdraw(db, first.decision_id)[first.decision_id] == "stopped"
    assert ac.effect_count(db) == 1
