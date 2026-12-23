"""Which decisions has the policy never made, and how often do people make them case by case?"""
from __future__ import annotations

from .conditions import _utc
from .engine import answered_holds, covers
from .receipt import REVOKED


def open_decisions(store) -> list[dict]:
    """One row for each question a policy leaves open, counted from recorded holds.

    Counts cases and roles, never names: the row is about the policy, not about the person
    who has been carrying it. Repetition is a reason to review a policy. It grants nothing.
    """
    holds = {event["event_id"]: event for event in store.events() if event.get("event_type") == "PreCommitCheckEvent"}
    # What each approval answered, by the same test pre_commit_check() makes. One that was taken back settles nothing.
    answers = [(_utc(receipt.authority["approved_at"]), receipt.authority.get("approver_role"), answered)
               for receipt in store.all()
               if receipt.status != REVOKED and receipt.authority.get("approved_at")
               and (answered := answered_holds(store, receipt, holds))]
    rows: dict[tuple, dict] = {}
    for hold in sorted(holds.values(), key=lambda item: item["checked_at"]):
        for item in hold["open_decisions"]:
            key = (hold["workflow"], hold["policy"]["basis"], item["question"], tuple(item["conditions"]))
            row = rows.setdefault(key, {"cases": {}, "first_held_at": hold["checked_at"]})
            row["cases"].setdefault(hold["parent_receipt_id"], []).append(hold)
            row |= {"last_held_at": hold["checked_at"], "case_roles": item["case_roles"],
                    "rule_adopted_by": item["rule_adopted_by"], "rule_owner": item["rule_owner"]}
    report = []
    for (workflow, basis, question, conditions), row in rows.items():
        cases = row.pop("cases")
        roles = [role for case in cases.values() if (role := _settled_by(case, answers))]
        report.append({
            "workflow": workflow, "policy": basis, "question": question, "conditions": list(conditions),
            "cases_held": len(cases), "settled_by_role": {role: roles.count(role) for role in sorted(set(roles))},
            "still_open": len(cases) - len(roles), **row,
        })
    return sorted(report, key=lambda row: (-row["cases_held"], row["workflow"], row["question"], row["conditions"]))


def _settled_by(case: list[dict], answers: list[tuple]) -> str | None:
    """The role behind the latest approval whose approver had seen every hold on this case up to then."""
    settled = [(approved_at, role) for approved_at, role, answered in answers
               if (before := [hold for hold in case if _utc(hold["checked_at"]) <= approved_at])
               and all(covers(answered, hold) for hold in before)]
    return max(settled, key=lambda item: item[0])[1] if settled else None
