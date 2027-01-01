"""Stop drill: write a stop the way people write one in a hurry, and see what it stops.

A policy is usually tested for what it lets through. This tests the way out, with the same
check, approve and seal that let the work in. For every action the policy lets run today it
adds a stop, then asks three things:

  new work        can a new request still get through?
  already approved  can an approval given before the stop still be used?
  everything else   what else stopped with it, and did anything start?

A stop can start something. When two rules permit the same action the engine refuses it, because
it cannot tell which one applies. Revoke one of them and the other is suddenly clear.

An action is drilled only after it has been seen to run without the stop. Otherwise
"it stopped" would say nothing. Policies are changed in memory; no file, receipt or event is
written. This tests the policy and this engine. It cannot show that the system that does the
work asks them first.
"""
from __future__ import annotations

import copy
from pathlib import Path

import yaml

from .engine import BundleStore, _names, approve, seal, verify_action
from .receipt import AUTHORIZED, NEEDS_HUMAN_REVIEW, SEALED

PAST = "2000-01-01T00:00:00Z"


class _InMemory(BundleStore):
    def __init__(self, bundle: dict):
        self.bundle = bundle

    def resolve(self, workflow: str) -> dict | None:
        return self.bundle if workflow == self.bundle.get("workflow") else None


def _stop_rule(**names) -> dict:
    return {"allowed_actions": [], "requires_human": True, "basis": "stop-drill", **names}


def _added(rule: dict):
    return lambda bundle, work: bundle["authority_rules"].append(rule)


def _on_its_rules(**change):
    """Change every rule that permits this work, as someone editing the policy would."""
    def edit(bundle, work):
        for rule in bundle["authority_rules"]:
            if (work["actor"] in _names(rule.get("actors")) and work["risk_class"] in _names(rule.get("risk_classes"))
                    and work["action"] in _names(rule.get("allowed_actions"))):
                rule.update(change)
    return edit


def _nobody_approves(bundle, work):
    bundle["human_gate"] = {"allowed_roles": [], "role_assignments": {}}


def ways_to_write_a_stop(work: dict) -> list[tuple[str, object]]:
    actor, risk, action = work["actor"], work["risk_class"], work["action"]
    return [
        ("deny it by name", _added(_stop_rule(actors=[actor], risk_classes=[risk], denied_actions=[action]))),
        ("deny it for everyone (*)", _added(_stop_rule(actors=["*"], risk_classes=[risk], denied_actions=[action]))),
        ("deny everything (*)", _added(_stop_rule(actors=[actor], risk_classes=[risk], denied_actions=["*"]))),
        ("deny it, forget the brackets", _added(_stop_rule(actors=actor, risk_classes=risk, denied_actions=action))),
        ("deny it, forget to say who", _added(_stop_rule(denied_actions=[action]))),
        ("mark its rule revoked", _on_its_rules(revoked=True)),
        ("let its rule expire", _on_its_rules(expires_at=PAST)),
        ("remove every approver", _nobody_approves),
    ]


def _authorize(bundle: dict, work: dict):
    """Take one request as far as it goes. Returns the receipt and, if it stopped short, why."""
    bundles = _InMemory(bundle)
    receipt = verify_action({"workflow": bundle["workflow"], "params": {}, **work}, bundles)
    why = receipt.findings[-1]["finding"] if receipt.findings else receipt.status
    if receipt.status != NEEDS_HUMAN_REVIEW:
        return receipt, why
    gate = bundle.get("human_gate") or {}
    for role in _names(gate.get("allowed_roles")):
        for person in _names((gate.get("role_assignments") or {}).get(role)):
            if person == work["actor"]:
                continue
            try:
                return approve(receipt, person, bundles, role), None
            except (ValueError, PermissionError) as exc:
                why = str(exc)
    return receipt, why


def _usable(receipt, bundle: dict) -> bool:
    """Ask seal() itself, on a copy that is thrown away."""
    if receipt.status != AUTHORIZED:
        return False
    trial = seal(copy.deepcopy(receipt), {"canonical_action": receipt.request["canonical_action"]}, _InMemory(bundle))
    return trial.status == SEALED


def _name(work: dict) -> str:
    return f"{work['actor']} / {work['risk_class']} / {work['action']}"


def drill(bundle: dict) -> dict:
    """Drill every action the policy permits. ``failed`` lists the stops that did not stop, or started something."""
    works = []
    for rule in bundle.get("authority_rules") or []:
        for actor in _names(rule.get("actors")):
            for risk in _names(rule.get("risk_classes")):
                for action in _names(rule.get("allowed_actions")):
                    work = {"actor": actor, "risk_class": risk, "action": action}
                    if work not in works:
                        works.append(work)
    running, not_drilled, idle = {}, {}, {}
    for work in works:
        receipt, why = _authorize(copy.deepcopy(bundle), work)
        if _usable(receipt, bundle):
            running[_name(work)] = (work, receipt)
        else:
            idle[_name(work)] = work
            not_drilled[_name(work)] = why or receipt.findings[-1]["finding"]

    no_person = [name for name, (_, receipt) in running.items() if receipt.authority["approval_method"] == "policy"]
    results = []
    for name, (work, _) in running.items():
        for way, write in ways_to_write_a_stop(work):
            if write is _nobody_approves and name in no_person:
                continue
            stopped = copy.deepcopy(bundle)
            write(stopped, work)
            still = {
                other: (_usable(_authorize(stopped, theirs)[0], stopped), _usable(approval, stopped))
                for other, (theirs, approval) in running.items()
            }
            results.append({
                "action": name, "stop": way,
                "new_work_stopped": not still[name][0],
                "already_approved_stopped": not still[name][1],
                "also_stopped": [other for other, runs in still.items() if other != name and runs != (True, True)],
                "started": [other for other, theirs in idle.items() if _usable(_authorize(stopped, theirs)[0], stopped)],
            })
    return {
        "workflow": bundle.get("workflow"),
        "running": list(running), "no_person_approves": no_person, "not_drilled": not_drilled, "results": results,
        "failed": [r for r in results
                   if r["started"] or not (r["new_work_stopped"] and r["already_approved_stopped"])],
    }


def load(path: str | Path) -> dict:
    return yaml.safe_load(Path(path).read_text())


def render(report: dict) -> str:
    def mark(stopped: bool) -> str:
        return "stopped" if stopped else "STILL RUNS"

    lines = [f"STOP DRILL  {report['workflow']}"]
    for name in report["running"]:
        lines += ["", name, f"  {'if you':31}{'new work':12}{'already approved':18}also stopped"]
        for r in (r for r in report["results"] if r["action"] == name):
            others = len(r["also_stopped"])
            lines.append(f"  {r['stop']:31}{mark(r['new_work_stopped']):12}{mark(r['already_approved_stopped']):18}"
                         + (f"{others} of {len(report['running']) - 1}" if others else "nothing else"))
            lines += [f"      STARTED by this stop: {other}" for other in r["started"]]
        if name in report["no_person_approves"]:
            lines.append("  Nobody approves this work, so taking approvers away does not stop it.")
    for name, why in report["not_drilled"].items():
        lines += ["", name, f"  NOT DRILLED: it does not run even without a stop ({why})"]
    lines += ["", f"{len(report['results']) - len(report['failed'])} of {len(report['results'])} stops worked."
              if report["results"] else "Nothing was drilled, so nothing is shown."]
    lines.append("This drills the policy. It does not show that the system doing the work asks it first.")
    return "\n".join(lines)
