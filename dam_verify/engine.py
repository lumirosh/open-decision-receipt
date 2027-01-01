"""DAM verify-action engine - authorize, seal, watch.

The action path of DAM: the only new machinery on top of the existing
observe/lobby/verify/promote engines. Reference implementation on flat files;
Hermes grafts onto dam_rag / OKF store on the VPS.

Core invariants:
  1. No authority bundle -> UNKNOWN (never fail open).
  2. Action outside the actor's allowed set -> DENIED.
  3. Missing evidence -> NEEDS_HUMAN_REVIEW, never silently authorized.
  4. High-risk crosses the human gate unless a versioned authority bundle
     explicitly pre-authorizes a narrow action surface; policy exceptions stay
     bounded and are still replayable and watchable.
  5. seal() refuses to seal when check-time and execution-time context hashes
     diverge and routes the attempt back to human review.
  6. pre_commit_check() asks whether an unspent authorization can still be relied
     on. It spends nothing and leaves a record.
  7. watch() preserves sealed receipts, appends a ReopenEvent, and starts a
     linked child lifecycle when their evidence basis changes.
"""
from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .receipt import (
    Receipt, now_iso, sha256_of,
    AUTHORIZED, DENIED, NEEDS_HUMAN_REVIEW, REVOKED, UNKNOWN, SEALED,
)
from .conditions import (
    BREACHED,
    ObservationsStore,
    _utc,
    canonical_condition_definitions,
    compensation_refused,
    condition_refs,
    ended_conditions,
    evaluate_conditions,
    failed_conditions,
    HOLDING,
    holding_condition_ids,
)

# Relation of a post-seal condition finding to the parent's execution.
NOT_HOLDING_AT_EXECUTION = "not_holding_at_execution"
CHANGED_AFTER_EXECUTION = "changed_after_execution"
RELATION_UNKNOWN = "unknown"


# ---------------------------------------------------------------- bundle store

class BundleStore:
    """OKF-style authority bundles on disk. One YAML per workflow.

    Bundle shape:
      workflow: cert_gated_deployment
      version: 3
      authority_rules:
        - actors: [ops_agent, release_workflow]
          risk_classes: [high]
          allowed_actions: [deploy_certified_workflow]
          denied_actions: [modify_certification, bypass_gate]
          requires_human: true
          basis: "runbook://cert-gated-deployment#v3"
      evidence_sources:
        certification_status: {version: 7, content: "cert VALID until ..."}

    Actors, risk classes and actions are lists of exact names. A denial in any live rule for
    the actor and risk class wins, whichever rule permits the action and in whatever order.
    """

    def __init__(self, root: Path):
        self.root = Path(root)

    def resolve(self, workflow: str) -> dict | None:
        root = self.root.resolve()
        path = (root / f"{workflow}.yaml").resolve()
        if path.parent != root or not path.is_file():
            return None
        return yaml.safe_load(path.read_text())

    def evidence_for(self, workflow: str, refs: list[str]) -> tuple[dict, list[str]]:
        """Return ({ref: {version, content_hash}}, missing_refs)."""
        bundle = self.resolve(workflow) or {}
        sources = bundle.get("evidence_sources", {})
        found, missing = {}, []
        for ref in refs:
            src = sources.get(ref)
            if src is None:
                missing.append(ref)
            else:
                found[ref] = {
                    "version": src.get("version"),
                    "content_hash": sha256_of(src.get("content", "")),
                }
        return found, missing


def canonical_action(workflow: str, action: str, params: dict | None = None) -> dict:
    """Return the exact consequential object shared by request and execution."""
    return {
        "workflow": workflow,
        "action_type": action,
        "parameters": copy.deepcopy(params or {}),
    }


def approver_authority_snapshot(
    bundle: dict | None, approver: str, approver_role: str
) -> dict | None:
    if not bundle:
        return None
    gate = bundle.get("human_gate") or {}
    allowed_roles = sorted(_names(gate.get("allowed_roles")))
    assigned_approvers = sorted(_names((gate.get("role_assignments") or {}).get(approver_role)))
    if approver_role not in allowed_roles or approver not in assigned_approvers:
        return None
    return {
        "bundle": bundle.get("workflow"),
        "bundle_version": bundle.get("version"),
        "approver": approver,
        "approver_role": approver_role,
        "allowed_roles": allowed_roles,
        "assigned_approvers": assigned_approvers,
    }


def context_hash(evidence: dict) -> str:
    """Deliberately boring: hash of the evidence refs, versions, and content
    hashes the decision depends on. If any referenced source changes, the
    receipt's world has changed."""
    return sha256_of(evidence)


def _names(value) -> list:
    """Only a list names anything. ``"bot" in "robot"`` is true, so a bare string must match nobody."""
    return value if isinstance(value, list) else []


def _applies(rule: dict, req: dict) -> bool:
    return (req["actor"] in _names(rule.get("actors"))
            and req.get("risk_class", "high") in _names(rule.get("risk_classes")))


def _denial(bundle: dict, req: dict) -> str | None:
    """Why a live rule denies the action, or None. It wins over a permission in any other rule.

    A rule that denies something must say exactly who, which risk classes and which actions.
    If it does not, we cannot tell what it meant to stop, so it denies and says why.
    """
    for rule in bundle.get("authority_rules", []):
        if not rule.get("denied_actions") or rule.get("revoked", False) or _expired(rule):
            continue
        basis = rule.get("basis", "unspecified")
        for field in ("actors", "risk_classes", "denied_actions"):
            names = _names(rule.get(field))
            if not names or any(not isinstance(name, str) or "*" in name for name in names):
                return f"rule '{basis}' denies actions, so its {field} must list exact names"
        if _applies(rule, req) and req["action"] in rule["denied_actions"]:
            return f"rule '{basis}' denies '{req['action']}'"
    return None


def _exact_rules(bundle: dict, req: dict) -> list[dict]:
    if _denial(bundle, req):
        return []
    return [
        rule for rule in bundle.get("authority_rules", [])
        if _applies(rule, req)
        and req["action"] in _names(rule.get("allowed_actions"))
        and not rule.get("revoked", False)
        and not _expired(rule)
    ]


def authority_snapshot(bundle: dict | None, req: dict) -> dict | None:
    """Return the exact rule state relied on for this bounded action."""
    if bundle is None:
        return None
    if req.get("action"):
        rules = _exact_rules(bundle, req)
        rule = rules[0] if len(rules) == 1 else None
    else:
        rule = _match_rule(bundle, req)
    if rule is None:
        return None
    snapshot = {
        "bundle_version": bundle.get("version"),
        "actors": rule.get("actors", []),
        "risk_classes": rule.get("risk_classes", []),
        "allowed_actions": rule.get("allowed_actions", []),
        "denied_actions": rule.get("denied_actions", []),
        "requires_human": rule.get("requires_human", True),
        "basis": rule.get("basis"),
        "expires_at": rule.get("expires_at"),
        "revoked": rule.get("revoked", False),
    }
    # Preserve byte-for-byte legacy authority hashes when no condition contract exists.
    if bundle.get("conditions"):
        snapshot["conditions"] = canonical_condition_definitions(bundle["conditions"])
        snapshot["compensation"] = copy.deepcopy(rule.get("compensation"))
        if "after_condition_failure" in rule:
            snapshot["after_condition_failure"] = rule["after_condition_failure"]
    for field in ("requires_adoption_record", "late_adoption_record"):
        if field in rule:
            snapshot[field] = rule[field]
    return snapshot


def policy_adoption(bundle: dict | None) -> dict:
    """Who adopted this policy, and whether a record of that is available to us.

    Referenced, not verified. Kept out of the authority hash on purpose: a missing
    record leaves the adoption unverified, it does not undo an approval.
    """
    stated = (bundle or {}).get("adoption") or {}
    record = stated.get("record")
    available = isinstance(record, dict) and bool(record.get("ref")) and bool(record.get("digest"))
    return {
        "policy_version": (bundle or {}).get("version"),
        "adopted_by": stated.get("adopted_by"),
        "effective_at": stated.get("effective_at"),
        "record": copy.deepcopy(record) if available else None,
        "status": "record_available" if available else "record_unavailable",
    }


def _adoption_concern(rule: dict, at_approval: dict | None, now: dict) -> dict | None:
    """Why a rule that requires its adoption record cannot be relied on now, or None.

    The digest is the record. Its ``ref`` is only an address, and may move.
    """
    if not rule.get("requires_adoption_record"):
        return None
    if now["status"] != "record_available":
        return {"reason": "policy requires the record of its own adoption before use, and it is not available"}
    seen = (at_approval or {}).get("record")
    if seen and seen["digest"] != now["record"]["digest"]:
        return {"reason": "the policy's adoption record is not the one on file at approval: "
                          "a person must say whether its basis changed", "needs_new_approval": True}
    late = rule.get("late_adoption_record")
    if seen or late == "accept":
        return None
    return {
        "reason": "the policy's adoption record arrived after this approval: " + (
            "policy requires a new approval" if late == "reapproval" else "policy does not say whether it counts"),
        "needs_new_approval": True,
        "question": None if late == "reapproval" else "late_adoption_record",
    }


def authority_hash(bundle: dict | None, req: dict) -> str | None:
    snapshot = authority_snapshot(bundle, req)
    if snapshot is None or snapshot.get("revoked") or _expired(snapshot):
        return None
    return sha256_of(snapshot)


def resolved_authority_path(bundle: dict | None, req: dict) -> dict | None:
    """Resolve one deterministic authority path for the exact action."""
    if bundle is None or bundle.get("version") is None:
        return None
    matches = _exact_rules(bundle, req)
    if len(matches) != 1:
        return None
    rule = matches[0]
    workflow = bundle.get("workflow", req["workflow"])
    version = bundle.get("version")
    basis = rule.get("basis", "unspecified")
    evidence_refs = sorted(set(req.get("context_refs", [])) | set(rule.get("required_evidence", [])))
    edges = [
        {"subject": f"actor:{req['actor']}", "relationship": "may_execute", "object": f"action:{req['action']}"},
        {"subject": f"action:{req['action']}", "relationship": "governed_by", "object": f"policy:{basis}"},
        *(
            {"subject": f"action:{req['action']}", "relationship": "requires", "object": f"evidence:{ref}"}
            for ref in evidence_refs
        ),
    ]
    path = {
        "resolver_version": "1",
        "bundle": workflow,
        "bundle_version": version,
        "actor": req["actor"],
        "risk_class": req.get("risk_class", "high"),
        "action": req["action"],
        "requires_human": rule.get("requires_human", True),
        "expires_at": rule.get("expires_at"),
        "edges": sorted(edges, key=lambda edge: (edge["subject"], edge["relationship"], edge["object"])),
        "dependency_ids": sorted([
            f"authority-rule:{workflow}:{version}",
            *(f"evidence:{ref}" for ref in evidence_refs),
        ]),
    }
    return path | {"path_hash": sha256_of(path)}


# ---------------------------------------------------------------- receipt store

class ReceiptStore:
    """Append-only evidence plane. Flat JSON files; VPS version is a table.

    Sealed receipts are appended to a tamper-evident hash chain.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        from .chain import ReceiptChain
        self.chain = ReceiptChain(self.root)

    def save(self, r: Receipt) -> Path:
        path = self.root / f"{r.decision_id}.json"
        if path.exists():
            existing = Receipt(**json.loads(path.read_text()))
            if existing.status in (SEALED, REVOKED) and existing.to_dict() != r.to_dict():
                raise ValueError(f"authorization '{r.decision_id}' already {existing.status}")
        path.write_text(json.dumps(r.to_dict(), indent=2))
        if r.status == SEALED and r.receipt.get("integrity_hash") and not self.chain.has(r.decision_id):
            self.chain.append(r.decision_id, r.receipt["integrity_hash"])
        return path

    def load(self, decision_id: str) -> Receipt:
        data = json.loads((self.root / f"{decision_id}.json").read_text())
        return Receipt(**data)

    def all(self) -> list[Receipt]:
        return [Receipt(**json.loads(p.read_text())) for p in sorted(self.root.glob("*.json"))]

    def save_event(self, event: dict) -> Path:
        path = self.root / "events" / f"{event['event_id']}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(event, indent=2))
        return path

    def events(self) -> list[dict]:
        return [json.loads(path.read_text()) for path in sorted((self.root / "events").glob("*.json"))]

    def events_for(self, parent_receipt_id: str) -> list[dict]:
        return [event for event in self.events() if event.get("parent_receipt_id") == parent_receipt_id]


# ---------------------------------------------------------------- core verbs

def verify_action(
    req: dict,
    bundles: BundleStore,
    observations: ObservationsStore | None = None,
    evaluated_at: str | None = None,
) -> Receipt:
    """The BEFORE tense. Returns a receipt in one of:
    authorized | denied | needs_human_review | unknown."""
    requested_action = canonical_action(req["workflow"], req["action"], req.get("params"))
    r = Receipt(
        decision_id=f"DR-{now_iso()[:10]}-{uuid.uuid4().hex[:6]}",
        workflow=req["workflow"],
        decision_type=req["action"],
        risk_class=req.get("risk_class", "high"),
        request={
            "requester": req["actor"],
            "requester_authority": req.get("actor_authority", "unresolved"),
            "requested_action": req["action"],
            "requested_at": now_iso(),
            "params": req.get("params", {}),
            "canonical_action": requested_action,
            "action_hash": sha256_of(requested_action),
        },
    )

    # 1. Authority bundle must exist. Absence is UNKNOWN, never open.
    bundle = bundles.resolve(req["workflow"])
    if bundle is None:
        r.status = UNKNOWN
        r.flag(f"no authority bundle for workflow '{req['workflow']}' - fail closed")
        return r
    if bundle.get("version") is None:
        r.status = UNKNOWN
        r.flag("authority bundle has no version - fail closed")
        return r

    # 2. Find the rule governing this actor + risk class.
    applicable_rules = [
        rule for rule in bundle.get("authority_rules", [])
        if _applies(rule, req)
    ]
    denial = _denial(bundle, req)
    if denial:
        r.status = DENIED
        r.flag(f"{denial} - denied")
        return r
    exact_rules = _exact_rules(bundle, req)
    if len(exact_rules) > 1:
        r.status = DENIED
        r.flag("ambiguous authority: multiple rules permit this exact actor/risk/action - fail closed")
        return r
    rule = exact_rules[0] if exact_rules else (applicable_rules[0] if applicable_rules else None)
    if rule is None:
        r.status = DENIED
        r.flag("no authority rule matches this actor/risk class - denied by default")
        return r
    if rule.get("revoked", False):
        r.status = DENIED
        r.flag("authority rule revoked - denied")
        return r
    if _expired(rule):
        r.status = DENIED
        r.flag("authority rule expired - denied")
        return r

    r.request["requester_authority"] = rule.get("basis", "unspecified")
    r.check["authority_snapshot"] = authority_snapshot(bundle, req)
    r.check["authority_hash_at_check"] = authority_hash(bundle, req)
    r.check["policy_adoption"] = policy_adoption(bundle)
    r.boundary = {
        "allowed_actions": rule.get("allowed_actions", []),
        "denied_actions": rule.get("denied_actions", []),
        "failure_mode": "fail_closed",
    }

    # 3. Action must be inside the allowed set. Downstream structured-output
    # or runtime-control layers can consume this boundary.
    if req["action"] in _names(r.boundary["denied_actions"]) or \
       req["action"] not in _names(r.boundary["allowed_actions"]):
        r.status = DENIED
        r.flag(f"action '{req['action']}' outside allowed set {r.boundary['allowed_actions']}")
        return r

    # 3.5 Compensation is refused by default. Default is strict conjunction; a
    # k_of_n tolerance is honored only when the authority rule itself binds one.
    # A mere 'approved_by' string never grants compensation.
    if compensation_refused(
        req.get("compensation"), rule, bundle.get("conditions") or []
    ):
        r.status = DENIED
        r.flag("compensation refused: no bound k_of_n tolerance in authority rule - default conjunction")
        return r

    # 4. Evidence: attach and freeze check-time context.
    refs = sorted(set(req.get("context_refs", [])) | set(rule.get("required_evidence", [])))
    path = resolved_authority_path(bundle, req | {"context_refs": refs})
    if path:
        r.authority["resolved_path"] = path
    evidence, missing = bundles.evidence_for(req["workflow"], refs)
    r.check |= {
        "checked_by": "dam.verify_action",
        "checked_at": now_iso(),
        "evidence_refs": refs,
        "evidence_seen": evidence,
        "context_hash_at_check": context_hash(evidence),
    }
    if missing:
        r.status = NEEDS_HUMAN_REVIEW
        r.check["missing"] = missing
        r.flag(f"missing evidence: {missing}")
        return r

    # 4.5 Conditions (optional, additive): when the bundle binds per-condition
    # evidence freshness, evaluate against current observation snapshots.
    # Default conjunction; any non-holding condition pauses for revalidation.
    if bundle.get("conditions"):
        cond = evaluate_conditions(
            bundle["conditions"],
            observations.observations_for(req["workflow"], condition_refs(bundle["conditions"])) if observations else {},
            evaluated_at or now_iso(),
            compensation=rule.get("compensation"),
            authority_hash=r.check["authority_hash_at_check"],
        )
        r.check["conditions"] = cond
        r.check["failed_conditions"] = failed_conditions(cond)
        r.check["still_holding"] = holding_condition_ids(cond)
        if not cond["holds"]:
            r.status = NEEDS_HUMAN_REVIEW
            r.check["revalidation_scope"] = sorted(
                item["condition_id"] for item in r.check["failed_conditions"]
            )
            r.flag(f"condition not holding at check ({cond['aggregate']}) - paused for revalidation")
            return r

    # 5. Human gate: default for high-risk. A bundle can pre-authorize only
    # a deliberately bounded policy action by setting requires_human: false.
    if rule.get("requires_human", True):
        r.status = NEEDS_HUMAN_REVIEW
        r.flag("human approval required before authorization (by rule)")
        return r

    r.status = AUTHORIZED
    r.authority |= {
        "approver": "policy",
        "approval_method": "policy",
        "approved_at": now_iso(),
        "authority_basis": rule.get("basis", "unspecified"),
        "approval_scope": req["action"],
        "action_hash": r.request["action_hash"],
        "separation_of_duties_ok": True,
        "authorization_use": "single_use",
        "consumed_at": None,
        "consumed_by_execution_hash": None,
    }
    return r


def _historical_review(receipt: Receipt) -> bool:
    return "late_finding" in receipt.check or bool(
        receipt.parent_receipt_id and "revalidation_scope" in receipt.check
    )


def approve(
    r: Receipt,
    approver: str,
    bundles: BundleStore,
    approver_role: str,
    scope: str | None = None,
    approval_ttl_seconds: int = 300,
    resolves_hold: dict | None = None,
) -> Receipt:
    """The human signs. Presence becomes authorship.

    ``resolves_hold`` is the PreCommitCheckEvent this approver looked at. It settles that one
    case. Nothing here can make a rule: a standing rule is a policy change, adopted by its owner.
    """
    if r.status != NEEDS_HUMAN_REVIEW:
        raise ValueError(f"cannot approve receipt in status '{r.status}'")
    if r.check.get("missing"):
        raise ValueError(f"cannot approve with missing evidence: {r.check['missing']}")
    if _historical_review(r):
        raise ValueError("historical review requires a fresh decision for execution")
    # A policy may state that k of n conditions are enough. What still failed stays on the receipt.
    checked = [r.check.get("conditions"), r.check.get("conditions_at_execution")]
    enough = checked[0] and all(result.get("holds") is True for result in checked if result)
    if r.check.get("failed_conditions") and not enough:
        raise ValueError("cannot approve failed conditions directly; scoped revalidation is required")
    if r.authority.get("consumed_at"):
        raise ValueError("cannot approve consumed authority; reconciliation and a new decision are required")
    if not r.request.get("action_hash"):
        raise ValueError("cannot approve without an action commitment")
    if resolves_hold is not None:
        if resolves_hold.get("event_type") != "PreCommitCheckEvent" or resolves_hold.get("result") != "hold":
            raise ValueError("resolves_hold is not a hold")
        if resolves_hold.get("action_hash") != r.request["action_hash"]:
            raise ValueError("resolves_hold is about another action")
    approver_snapshot = approver_authority_snapshot(
        bundles.resolve(r.workflow), approver, approver_role
    )
    if approver_snapshot is None:
        raise PermissionError(f"role '{approver_role}' is not authorized to approve this workflow")
    r.authority |= {
        "approver": approver,
        "approver_role": approver_role,
        "approval_method": "explicit",
        "approved_at": now_iso(),
        "authority_basis": r.request.get("requester_authority", "unspecified"),
        "approval_scope": scope or r.request["requested_action"],
        "action_hash": r.request["action_hash"],
        "approver_authority_snapshot": approver_snapshot,
        "approver_authority_hash": sha256_of(approver_snapshot),
        "approval_expires_at": (
            datetime.now(timezone.utc) + timedelta(seconds=approval_ttl_seconds)
        ).isoformat(),
        "separation_of_duties_ok": approver != r.request["requester"],
        "authorization_use": "single_use",
        "consumed_at": None,
        "consumed_by_execution_hash": None,
    }
    if resolves_hold is not None:
        r.authority["resolves_hold"] = {
            "event_id": resolves_hold["event_id"],
            "parent_receipt_id": resolves_hold["parent_receipt_id"],
            "reasons": resolves_hold["reasons"],
            "questions": [item["question"] for item in resolves_hold.get("open_decisions") or []],
            "settles": "this_case_only",
        }
    if not r.authority["separation_of_duties_ok"]:
        r.flag("SoD violation: approver is the requester")
    r.status = AUTHORIZED
    return r


def revoke_approval(
    store: ReceiptStore, decision_id: str, bundles: BundleStore, revoked_by: str, role: str, reason: str
) -> Receipt:
    """Authorized -> Revoked, for this one unspent approval and for good.

    Revoking a rule stops every approval under it, but only while the rule stays
    revoked. This ends one approval; no later check, policy or observation revives it.
    """
    r = store.load(decision_id)
    if r.status != AUTHORIZED or r.authority.get("consumed_at"):
        raise ValueError(f"cannot revoke receipt in status '{r.status}'")
    if approver_authority_snapshot(bundles.resolve(r.workflow), revoked_by, role) is None:
        raise PermissionError(f"role '{role}' is not authorized to end approvals in this workflow")
    if not reason:
        raise ValueError("a revocation needs a reason")
    ended = {"revoked_by": revoked_by, "revoked_role": role, "revoked_at": now_iso(), "reason": reason}
    r.status = REVOKED
    r.authority["revocation"] = ended
    r.flag(f"approval revoked by {revoked_by}: {reason}")
    store.save(r)
    store.save_event({"event_id": f"RV-{uuid.uuid4().hex[:12]}", "event_type": "ApprovalRevokedEvent",
                      "parent_receipt_id": decision_id, **ended})
    return r


def seal(
    r: Receipt,
    execution_record: dict,
    bundles: BundleStore,
    observations: ObservationsStore | None = None,
    evaluated_at: str | None = None,
) -> Receipt:
    """The AFTER tense - but only if the world held still.
    Hash divergence between check and execution = TOCTOU: refuse to seal."""
    if r.authority.get("consumed_at"):
        raise ValueError("cannot reuse consumed single-use authority")
    if _historical_review(r):
        raise ValueError("historical review cannot seal another execution")
    if r.status != AUTHORIZED:
        raise ValueError(f"cannot seal receipt in status '{r.status}'")

    bundle_now = bundles.resolve(r.workflow)
    evidence_now, missing = bundles.evidence_for(r.workflow, r.check.get("evidence_refs", []))
    ctx_now = context_hash(evidence_now)
    authority_now = authority_hash(bundle_now, {
        "actor": r.request.get("requester"),
        "risk_class": r.risk_class,
        "action": r.request.get("requested_action"),
    })
    path_now = resolved_authority_path(bundle_now, {
        "workflow": r.workflow,
        "actor": r.request.get("requester"),
        "risk_class": r.risk_class,
        "action": r.request.get("requested_action"),
        "context_refs": r.check.get("evidence_refs", []),
    })

    executed_at = now_iso()
    execution_action = execution_record.get("canonical_action")
    try:
        execution_action_hash = sha256_of(execution_action) if isinstance(execution_action, dict) else None
        r.execution = dict(execution_record) | {
            "executed_at": executed_at,
            "context_hash_at_execution": ctx_now,
            "action_hash": execution_action_hash,
            "execution_attempted": True,
            "outcome_state": "indeterminate",
            "reconciliation_required": True,
        }
        execution_hash = sha256_of(r.execution)
    except (TypeError, ValueError) as exc:
        execution_action_hash = None
        r.execution = {
            "executed_at": executed_at,
            "execution_attempted": True,
            "outcome_state": "indeterminate",
            "reconciliation_required": True,
            "execution_record_invalid": type(exc).__name__,
        }
        execution_hash = sha256_of(r.execution)
    r.authority["consumed_at"] = now_iso()
    r.authority["consumed_by_execution_hash"] = execution_hash

    if r.execution.get("execution_record_invalid"):
        r.status = NEEDS_HUMAN_REVIEW
        r.flag("execution record was not canonical JSON - reconciliation required")
        return r

    if r.authority.get("approval_method") == "explicit":
        binding_fields = (
            "approver_role",
            "approver_authority_snapshot",
            "approver_authority_hash",
            "approval_expires_at",
        )
        if any(not r.authority.get(field) for field in binding_fields):
            r.status = NEEDS_HUMAN_REVIEW
            r.flag("explicit approval is unbound - reconciliation required")
            return r
        try:
            approval_expired = _expired({"expires_at": r.authority["approval_expires_at"]})
        except (TypeError, ValueError):
            approval_expired = True
        if approval_expired:
            r.status = NEEDS_HUMAN_REVIEW
            r.flag("approval expired before execution - reconciliation required")
            return r
        approver_snapshot_now = approver_authority_snapshot(
            bundle_now,
            r.authority.get("approver", ""),
            r.authority.get("approver_role", ""),
        )
        approver_hash_now = sha256_of(approver_snapshot_now) if approver_snapshot_now else None
        if approver_hash_now != r.authority.get("approver_authority_hash"):
            r.status = NEEDS_HUMAN_REVIEW
            r.flag("approver authority changed before execution - reconciliation required")
            return r

    if r.authority.get("action_hash") is None or execution_action_hash != r.authority["action_hash"]:
        r.status = NEEDS_HUMAN_REVIEW
        r.flag("action commitment changed between approval and execution - sealing refused, re-verification required")
        return r

    if missing or ctx_now != r.check.get("context_hash_at_check"):
        r.status = NEEDS_HUMAN_REVIEW
        r.flag("TOCTOU: context changed between check and use - sealing refused, re-verification required")
        return r

    if authority_now is None or authority_now != r.check.get("authority_hash_at_check"):
        r.status = NEEDS_HUMAN_REVIEW
        r.flag("authority changed between check and consequence - sealing refused, re-verification required")
        return r

    previous_path = r.authority.get("resolved_path")
    if previous_path and (path_now is None or path_now.get("path_hash") != previous_path.get("path_hash")):
        r.status = NEEDS_HUMAN_REVIEW
        r.flag("authority path changed between check and consequence - sealing refused, re-verification required")
        return r

    rules_now = _exact_rules(bundle_now or {}, {
        "actor": r.request.get("requester"),
        "risk_class": r.risk_class,
        "action": r.request.get("requested_action"),
    })
    rule_now = rules_now[0] if len(rules_now) == 1 else {}
    r.check["policy_adoption_at_execution"] = policy_adoption(bundle_now)

    # Condition re-check at execution (optional, additive): if the workflow
    # binds conditions, they must still all hold or sealing is refused. Condition
    # drift between check and use is treated like TOCTOU.
    if bundle_now and bundle_now.get("conditions"):
        cond_now = evaluate_conditions(
            bundle_now["conditions"],
            observations.observations_for(r.workflow, condition_refs(bundle_now["conditions"])) if observations else {},
            evaluated_at or now_iso(),
            compensation=rule_now.get("compensation"),
            authority_hash=authority_now,
        )
        r.check["conditions_at_execution"] = cond_now
        if not cond_now["holds"]:
            r.status = NEEDS_HUMAN_REVIEW
            r.check["failed_conditions"] = failed_conditions(cond_now)
            r.check["still_holding"] = holding_condition_ids(cond_now)
            r.check["revalidation_scope"] = sorted(
                item["condition_id"] for item in r.check["failed_conditions"]
            )
            r.flag(f"condition not holding at execution ({cond_now['aggregate']}) - sealing refused, re-validation required")
            return r

    concern = _adoption_concern(rule_now, r.check.get("policy_adoption"), r.check["policy_adoption_at_execution"])
    if concern:
        r.status = NEEDS_HUMAN_REVIEW
        r.flag(f"{concern['reason']} - sealing refused, reconciliation required")
        return r

    # Sealing closes the record. It does not confirm the effect: the only voice here
    # is the executor's own, so outcome_state stays "indeterminate".
    r.status = SEALED
    r.execution["reconciliation_required"] = False
    r.authority["consumed_by_execution_hash"] = sha256_of(r.execution)
    r.receipt = {
        "replayable": True,
        "sealed_at": now_iso(),
    }
    r.receipt["integrity_hash"] = r.seal_hash()
    return r


def pre_commit_check(
    store: ReceiptStore,
    decision_id: str,
    bundles: BundleStore,
    observations: ObservationsStore | None = None,
    evaluated_at: str | None = None,
) -> dict:
    """PreCommitVerified: can this unspent authorization be relied on now?

    Spends nothing and changes no receipt. Appends one PreCommitCheckEvent, so a
    hold leaves a record and later checks can see it. ``usable`` is not permission
    to skip the resource's own check: the world can still move before the commit.
    """
    evaluated_at = evaluated_at or now_iso()
    r = store.load(decision_id)
    reasons = []
    # Ask seal() itself, on a copy that is thrown away: one gate, not two that drift apart.
    trial = copy.deepcopy(r)
    try:
        seal(trial, {"canonical_action": r.request.get("canonical_action")}, bundles, observations, evaluated_at)
        if trial.status != SEALED:
            reasons.append(trial.findings[-1]["finding"])
    except ValueError as exc:
        reasons.append(str(exc))
    current = trial.check.get("conditions_at_execution") if trial.execution != r.execution else None

    rules = _exact_rules(bundles.resolve(r.workflow) or {}, {
        "actor": r.request.get("requester"),
        "risk_class": r.risk_class,
        "action": r.request.get("requested_action"),
    })
    rule = rules[0] if len(rules) == 1 else {}
    after_failure = rule.get("after_condition_failure")
    bundle = bundles.resolve(r.workflow) or {}
    adoption = policy_adoption(bundle)
    concern = _adoption_concern(rule, r.check.get("policy_adoption"), adoption) or {}
    if concern and not any(concern["reason"] in reason for reason in reasons):
        reasons.append(concern["reason"])
    recorded = _recorded_condition_results(store, r.workflow)
    for cid, now in ((current or {}).get("conditions") or {}).items():
        seen = _utc(now["last_validated_at"])
        earlier = [then for result in recorded for then in result["conditions"].values()
                   if then["source_ref"] == now["source_ref"]]
        redated = [then for then in earlier if now.get("observation_id") is not None
                   and then.get("observation_id") == now["observation_id"]
                   and _utc(then["last_validated_at"]) != seen]
        if redated:
            reasons.append(
                f"{cid}: observation {now['observation_id']} is on record as made at "
                f"{redated[0]['last_validated_at']}, not {now['last_validated_at']}"
            )
        contrary = [
            then for then in earlier if then["observed_value"] != now["observed_value"]
            and seen and (then_at := _utc(then["last_validated_at"])) and then_at >= seen
        ]
        if contrary:
            latest = max(contrary, key=lambda then: _utc(then["last_validated_at"]))
            reasons.append(
                f"{cid}: this observation ({now['last_validated_at']}) is not newer than one already on record "
                f"that says {latest['observed_value']!r} ({latest['last_validated_at']})"
            )
    # A value the policy calls final ends the thing observed. Neither a later reading nor a new approval revives it.
    ended = ended_conditions(bundle.get("conditions") or [], [*_recorded_condition_results(store), current])
    reasons += [f"{cid}: {seen['observed_value']!r} was seen ({seen['last_validated_at']}) and the policy calls it final: "
                "no later reading and no new approval changes that" for cid, seen in ended.items()]
    approved_at = _utc(r.authority.get("approved_at"))
    failed_since = sorted({
        cid for result in recorded if result.get("holds") is False
        for cid, then in result["conditions"].items()
        # An alert happened even if the reading that showed it had gone stale when we looked.
        if _contradicts(then) and approved_at and (seen := _utc(then["last_validated_at"])) and seen >= approved_at
    })
    # What a cleared alert means is a question only once it has cleared, and only for an approval still in use.
    in_use = r.status == AUTHORIZED and not r.authority.get("consumed_at")
    cleared = [cid for cid in failed_since if in_use and cid not in ended
               and not _contradicts(((current or {}).get("conditions") or {}).get(cid) or {})]
    if cleared and after_failure != "recheck":
        reasons.append(
            f"{', '.join(cleared)} failed after this approval: " + (
                "policy requires a new approval" if after_failure == "reapproval"
                else "policy does not say whether an unspent approval survives that"
            )
        )
    reasons += [f"this same action was already {'done' if other.status == SEALED else 'attempted'} "
                f"under another approval ({other.decision_id})" for other in store.all()
                if other.decision_id != decision_id and other.execution.get("execution_attempted")
                and other.request.get("action_hash") == r.request.get("action_hash")]
    not_on_record, unmentioned = _unseen_holds(store, r)
    if not_on_record:
        reasons.append(f"this approval names a hold that is not on record as described ({not_on_record})")
    reasons += [f"an earlier approval of this same action was held ({event_id}), "
                "and this approval does not say its approver saw that" for event_id in unmentioned]
    # A question the policy leaves open is named, with who may settle this case and who may change the rule.
    silent = [("after_condition_failure", cleared)] if (
        cleared and after_failure not in ("recheck", "reapproval")) else []
    if in_use and concern.get("question"):
        silent.append((concern["question"], []))
    event = {
        "event_id": f"PC-{uuid.uuid4().hex[:12]}",
        "event_type": "PreCommitCheckEvent",
        "parent_receipt_id": decision_id,
        "workflow": r.workflow,
        "action_hash": r.request.get("action_hash"),
        "checked_at": now_iso(),
        "evaluated_at": evaluated_at,
        "result": "hold" if reasons else "usable",
        "reasons": reasons,
        # Three separate things: the policy, the original approval and this check.
        "policy": {"basis": r.request.get("requester_authority"), "after_condition_failure": after_failure,
                   "adoption": adoption},
        "approval": {key: r.authority.get(key) for key in ("approver", "approval_method", "approved_at")},
        "failed_since_approval": failed_since,
        "final_conditions": sorted(ended),
        "needs_new_approval": not ended and (bool(cleared and after_failure != "recheck") or bool(
            in_use and concern.get("needs_new_approval"))),
        # Whoever approves next can name this hold and has then seen these too.
        "unmentioned_holds": unmentioned,
        "open_decisions": [{
            "question": question, "conditions": conditions,
            "case_roles": sorted((bundle.get("human_gate") or {}).get("allowed_roles") or []),
            # Who adopted the rule is history. Who may change it today is known only if the policy says so.
            "rule_adopted_by": adoption["adopted_by"],
            "rule_owner": (bundle or {}).get("policy_owner"),
        } for question, conditions in silent],
        "conditions": current,
    }
    store.save_event(event)
    return event


def _contradicts(detail: dict) -> bool:
    """The source gave a value, and it is not the one the policy expects."""
    return detail.get("observed_value") is not None and detail["observed_value"] != detail.get("expected_value")


def answered_holds(store: ReceiptStore, r: Receipt, events: dict[str, dict]) -> list[dict] | None:
    """The recorded holds this approver has seen, or None if the one named is not on record as described.

    That is the hold the approval names, the unmentioned ones it lists, and what the held approval had
    itself answered. ``events`` maps the id of each PreCommitCheckEvent to the event.
    """
    answered, seen, answer, asking = [], {r.decision_id}, r.authority.get("resolves_hold"), r
    while answer:
        held = events.get(answer["event_id"])
        if (held is None or held["reasons"] != answer["reasons"] or held["parent_receipt_id"] != answer["parent_receipt_id"]
                or held["action_hash"] != asking.request.get("action_hash")):
            return answered if answered else None  # a false reference further back is not this approver's
        answered += [held, *(events[key] for key in held.get("unmentioned_holds") or [] if key in events)]
        if held["parent_receipt_id"] in seen:
            break
        seen.add(held["parent_receipt_id"])
        asking = store.load(held["parent_receipt_id"])
        answer = asking.authority.get("resolves_hold")
    return answered


def covers(answered: list[dict], hold: dict) -> bool:
    """Seeing a hold includes what was held before it on the same approval, and nothing that came later."""
    return any(item["parent_receipt_id"] == hold["parent_receipt_id"]
               and _utc(item["checked_at"]) >= _utc(hold["checked_at"]) for item in answered)


def _unseen_holds(store: ReceiptStore, r: Receipt) -> tuple[str | None, list[str]]:
    """The hold this approval wrongly names, and the holds on the same action it doesn't mention."""
    events = {event["event_id"]: event for event in store.events() if event.get("event_type") == "PreCommitCheckEvent"}
    answered = answered_holds(store, r, events)
    if answered is None:
        return r.authority["resolves_hold"]["event_id"], []
    approved_at = _utc(r.authority.get("approved_at"))
    latest = {}
    for event in sorted(events.values(), key=lambda item: item["checked_at"]):
        if (event.get("needs_new_approval") and event.get("action_hash") == r.request.get("action_hash")
                and event["parent_receipt_id"] != r.decision_id and approved_at
                and _utc(event["checked_at"]) <= approved_at and not covers(answered, event)):
            latest[event["parent_receipt_id"]] = event["event_id"]
    return None, list(latest.values())


def _recorded_condition_results(store: ReceiptStore, workflow: str | None = None) -> list[dict]:
    """Every condition result this store already holds, for one workflow or for all of them."""
    results = []
    for receipt in store.all():
        if workflow in (None, receipt.workflow):
            results += [receipt.check.get("conditions"), receipt.check.get("conditions_at_execution")]
            results += [event.get("conditions") for event in store.events_for(receipt.decision_id)
                        if event.get("event_type") == "PreCommitCheckEvent"]
    return [result for result in results if result]


def watch(store: ReceiptStore, bundles: BundleStore) -> list[Receipt]:
    """Append a ReopenEvent and child lifecycle when a sealed basis drifts.

    The sealed parent is never mutated. Repeated watches of the same changed
    context are idempotent.
    """
    children = []
    for r in store.all():
        if r.status != SEALED:
            continue
        evidence_now, missing = bundles.evidence_for(r.workflow, r.check.get("evidence_refs", []))
        current_hash = context_hash(evidence_now)
        authority_now = authority_hash(bundles.resolve(r.workflow), {
            "actor": r.request.get("requester"),
            "risk_class": r.risk_class,
            "action": r.request.get("requested_action"),
        })
        previous_path = r.authority.get("resolved_path")
        # Legacy receipts have no path to replay; their authority hash remains authoritative.
        path_now = resolved_authority_path(bundles.resolve(r.workflow), {
            "workflow": r.workflow,
            "actor": r.request.get("requester"),
            "risk_class": r.risk_class,
            "action": r.request.get("requested_action"),
            "context_refs": r.check.get("evidence_refs", []),
        }) if previous_path else None
        evidence_drift = bool(missing) or current_hash != r.check.get("context_hash_at_check")
        previous_authority_hash = r.check.get("authority_hash_at_check")
        authority_drift = previous_authority_hash is not None and authority_now != previous_authority_hash
        previous_path_hash = previous_path.get("path_hash") if previous_path else None
        current_path_hash = path_now.get("path_hash") if path_now else None
        authority_path_drift = previous_path is not None and current_path_hash != previous_path_hash
        previous_dependencies = {
            dependency for dependency in (previous_path or {}).get("dependency_ids", [])
            if dependency.startswith("authority-rule:")
        }
        current_dependencies = {
            dependency for dependency in (path_now or {}).get("dependency_ids", [])
            if dependency.startswith("authority-rule:")
        }
        changed_dependencies = previous_dependencies ^ current_dependencies
        if authority_path_drift and not changed_dependencies:
            changed_dependencies = previous_dependencies & current_dependencies
        # Only a rule that requires its adoption record rests on it after the seal.
        rests_on_adoption = (r.check.get("authority_snapshot") or {}).get("requires_adoption_record")
        sealed_with = r.check.get("policy_adoption_at_execution") or r.check.get("policy_adoption") or {}
        adoption_digests = {
            "previous_adoption_digest": (sealed_with.get("record") or {}).get("digest"),
            "current_adoption_digest": (policy_adoption(bundles.resolve(r.workflow))["record"] or {}).get("digest"),
        } if rests_on_adoption else {}
        adoption_drift = len(set(adoption_digests.values())) > 1
        if not evidence_drift and not authority_drift and not authority_path_drift and not adoption_drift:
            continue
        if any(
            event.get("current_context_hash") == current_hash
            and event.get("current_authority_hash") == authority_now
            and event.get("current_authority_path_hash") == current_path_hash
            and event.get("current_adoption_digest") == adoption_digests.get("current_adoption_digest")
            for event in store.events_for(r.decision_id)
        ):
            continue

        event_id = f"RE-{uuid.uuid4().hex[:12]}"
        child = Receipt(
            decision_id=f"{r.decision_id}-child-{uuid.uuid4().hex[:6]}",
            workflow=r.workflow,
            decision_type=r.decision_type,
            risk_class=r.risk_class,
            status=NEEDS_HUMAN_REVIEW,
            parent_receipt_id=r.decision_id,
            reopen_event_id=event_id,
            request=dict(r.request),
        )
        drift_types = [
            kind for kind, changed in (
                ("evidence", evidence_drift),
                ("authority", authority_drift),
                ("authority_path", authority_path_drift),
                ("policy_adoption", adoption_drift),
            ) if changed
        ]
        drift_label = "+".join(drift_types)
        child.flag(f"{drift_label} drift detected by watcher - re-verification required")
        event = {
            "event_id": event_id,
            "event_type": "ReopenEvent",
            "parent_receipt_id": r.decision_id,
            "child_decision_id": child.decision_id,
            "detected_at": now_iso(),
            "reason": f"{drift_label} drift detected by watcher",
            "previous_context_hash": r.check.get("context_hash_at_check"),
            "current_context_hash": current_hash,
            "missing_evidence_refs": missing,
            "previous_authority_hash": previous_authority_hash,
            "current_authority_hash": authority_now,
            "previous_authority_path_hash": previous_path_hash,
            "current_authority_path_hash": current_path_hash,
            "changed_dependencies": sorted(changed_dependencies) if authority_path_drift else [],
            "drift_types": drift_types,
            **adoption_digests,
        }
        store.save_event(event)
        store.save(child)
        children.append(child)
    return children


def _already_paused(store: ReceiptStore, parent_id: str, current: dict) -> bool:
    """True when an open (needs_human_review) child already captured this state."""
    for child in store.all():
        if child.parent_receipt_id != parent_id or child.status != NEEDS_HUMAN_REVIEW:
            continue
        prior = child.check.get("conditions") or {}
        if prior.get("definition_hash") == current.get("definition_hash") \
           and _observed(prior) == _observed(current):
            return True
    return False


def _observed(result: dict) -> dict:
    """What was observed, without when it was fetched: fetching again is not news."""
    return {cid: {key: value for key, value in detail.items() if key != "retrieved_at"}
            for cid, detail in (result.get("conditions") or {}).items()}


def late_finding(parent: Receipt, current: dict, evaluated_at: str) -> dict:
    """Place each failed condition relative to the parent's execution.

    Two different facts must not collapse into one: a condition that stopped
    holding after the action ran (the basis held at execution) and a condition
    that had already stopped holding when the action ran but was learned later.
    Only a source-asserted ``effective_at`` on a breached observation can separate
    them. Without it, or for stale or unknown states, the relation is unknown:
    unknown is reported as unknown, never as held.
    """
    executed_at = (parent.execution or {}).get("executed_at")
    executed = _utc(executed_at)
    evaluated = _utc(evaluated_at)
    execution_check = parent.check.get("conditions_at_execution") or {}
    recorded = execution_check.get("conditions", {})
    per = {}
    for item in failed_conditions(current):
        cid = item["condition_id"]
        effective_at = item.get("effective_at")
        effective = _utc(effective_at)
        if (
            item["state"] != BREACHED
            or executed is None
            or effective is None
            or evaluated is None
            or effective > evaluated
        ):
            relation = RELATION_UNKNOWN
        elif effective <= executed:
            relation = NOT_HOLDING_AT_EXECUTION
        else:
            relation = CHANGED_AFTER_EXECUTION
        at_execution = recorded.get(cid) or {}
        per[cid] = {
            "state": item["state"],
            "effective_at": effective_at,
            "relation": relation,
            "observed_at_execution": at_execution.get("observed_value"),
            "validated_at_execution": at_execution.get("last_validated_at"),
        }
    current_ids = set(current["conditions"])
    policy = execution_check.get("compensation") or {}
    mode = policy.get("mode")
    k = policy.get("k") if mode == "k_of_n" else len(current_ids) if mode == "none" else None
    basis = "unknown"
    if (
        executed is not None
        and current_ids and current_ids == set(recorded)
        and execution_check.get("definition_hash")
        and execution_check["definition_hash"] == current.get("definition_hash")
        and type(k) is int and 1 <= k <= len(current_ids)
        and (mode != "k_of_n" or (policy.get("valid") is True and policy.get("members") == sorted(current_ids)))
    ):
        held = failed = 0
        for cid in current_ids:
            relation = per.get(cid, {}).get("relation")
            if relation == NOT_HOLDING_AT_EXECUTION:
                failed += 1
            elif (
                (relation == CHANGED_AFTER_EXECUTION or current["conditions"][cid]["state"] == HOLDING)
                and execution_check.get("holds") is True
                and recorded[cid].get("state") == HOLDING
                and _utc(recorded[cid].get("last_validated_at")) is not None
            ):
                held += 1
        if held >= k:
            basis = "held"
        elif len(current_ids) - failed < k:  # even if all unknowns held
            basis = "not_holding"
        # The threshold cannot outvote a final value: it had come before the act, after it, or nobody can say.
        final = {per[cid]["relation"] for cid in per if current["conditions"][cid].get("final")}
        if NOT_HOLDING_AT_EXECUTION in final:
            basis = "not_holding"
        elif RELATION_UNKNOWN in final and basis == "held":
            basis = "unknown"
    return {
        "executed_at": executed_at,
        "discovered_at": evaluated_at,
        "basis_at_execution": basis,
        "conditions": per,
    }


def check_conditions(
    store: ReceiptStore,
    bundles: BundleStore,
    observations: ObservationsStore | None,
    evaluated_at: str | None = None,
) -> list[Receipt]:
    """Post-seal condition freshness watch.

    For each sealed top-level receipt whose workflow binds conditions, evaluate
    them against current observation snapshots. When the aggregate is no longer
    holding (breach or staleness), append a linked child in needs_human_review
    recording failed_conditions and revalidation_scope. The sealed parent is
    never mutated.
    """
    evaluated_at = evaluated_at or now_iso()
    children = []
    for r in store.all():
        if r.status != SEALED or r.parent_receipt_id:
            continue  # only watch root sealed receipts
        previous = r.check.get("conditions")
        bundle = bundles.resolve(r.workflow)
        if not previous or not (bundle and bundle.get("conditions")):
            continue  # legacy receipt without bound conditions - unchanged
        obs = observations.observations_for(r.workflow, condition_refs(bundle["conditions"])) if observations else {}
        rules = _exact_rules(bundle, {
            "actor": r.request.get("requester"),
            "risk_class": r.risk_class,
            "action": r.request.get("requested_action"),
        })
        current_authority_hash = authority_hash(bundle, {
            "actor": r.request.get("requester"),
            "risk_class": r.risk_class,
            "action": r.request.get("requested_action"),
        })
        current = evaluate_conditions(
            bundle["conditions"], obs, evaluated_at,
            compensation=(rules[0].get("compensation") if len(rules) == 1 else None),
            authority_hash=current_authority_hash,
        )
        if current["holds"]:
            continue
        if _already_paused(store, r.decision_id, current):
            continue
        event_id = f"CE-{uuid.uuid4().hex[:12]}"
        child = Receipt(
            decision_id=f"{r.decision_id}-reval-{uuid.uuid4().hex[:6]}",
            workflow=r.workflow,
            decision_type=r.decision_type,
            risk_class=r.risk_class,
            status=NEEDS_HUMAN_REVIEW,
            parent_receipt_id=r.decision_id,
            reopen_event_id=event_id,
            request=dict(r.request),
        )
        # Carry the parent's check-time context so a later seal of this child can
        # confirm the evidence basis still held (TOCTOU) under revalidation.
        child.check = dict(r.check)
        child.check["conditions"] = current
        child.check["failed_conditions"] = failed_conditions(current)
        child.check["still_holding"] = holding_condition_ids(current)
        child.check["revalidation_scope"] = sorted(
            item["condition_id"] for item in child.check["failed_conditions"]
        )
        child.flag(f"condition no longer holding ({current['aggregate']}) - paused for scoped revalidation")
        finding = late_finding(r, current, evaluated_at)
        child.check["late_finding"] = finding
        if finding["basis_at_execution"] == "not_holding":
            child.flag(
                f"late finding: condition already not holding when the parent executed at "
                f"{finding['executed_at']} - learned at {evaluated_at}; human disposition required"
            )
        elif finding["basis_at_execution"] == "held":
            child.flag(f"historical conditions satisfy the recorded policy at execution {finding['executed_at']}")
        else:
            child.flag("historical evidence or policy is insufficient - cannot tell whether the basis held at execution")
        event = {
            "event_id": event_id,
            "event_type": "ConditionCheckEvent",
            "parent_receipt_id": r.decision_id,
            "child_decision_id": child.decision_id,
            "detected_at": now_iso(),
            "reason": f"condition {current['aggregate']}",
            "condition_definition_hash": current["definition_hash"],
            "aggregate": current["aggregate"],
            "evaluated_at": evaluated_at,
            "parent_executed_at": finding["executed_at"],
            "basis_at_execution": finding["basis_at_execution"],
        }
        store.save_event(event)
        store.save(child)
        children.append(child)
    return children


def revalidate(
    receipt: Receipt,
    bundles: BundleStore,
    observations: ObservationsStore | None,
    evaluated_at: str | None = None,
    approver: str | None = None,
    approver_role: str | None = None,
    condition_ids: list[str] | None = None,
    store: ReceiptStore | None = None,
) -> Receipt:
    """Revalidate exactly the failed-condition scope on an immutable-parent child.

    Pass ``store`` so that a final value read by another check counts here too.
    """
    if receipt.status != NEEDS_HUMAN_REVIEW:
        raise ValueError(f"cannot revalidate receipt in status '{receipt.status}'")
    bundle = bundles.resolve(receipt.workflow)
    definitions = (bundle or {}).get("conditions")
    if not definitions:
        raise ValueError("workflow has no bound conditions to revalidate")

    if receipt.check.get("missing"):
        receipt.flag("scoped revalidation refused: required evidence is still unresolved")
        return receipt
    if receipt.authority.get("consumed_at"):
        receipt.flag("scoped revalidation refused: consumed authority cannot be reset")
        return receipt
    if (receipt.check.get("late_finding") or {}).get("basis_at_execution") == "not_holding":
        # A condition that holds again now says nothing about the action that already
        # ran on a broken basis. Re-authorizing the same action here would record it
        # as validated (and, for a non-idempotent action, a second execution).
        receipt.flag(
            "scoped revalidation refused: the basis was not holding when the parent executed; "
            "a condition holding now cannot validate that execution - record a human disposition"
        )
        return receipt
    ended = ended_conditions(definitions, [
        receipt.check.get("conditions"), receipt.check.get("conditions_at_execution"),
        *(_recorded_condition_results(store) if store is not None else []),
    ])
    if ended:
        # Checked before anything below overwrites the reading that shows it.
        receipt.flag(f"scoped revalidation refused: {', '.join(sorted(ended))} reached a value the policy calls final")
        return receipt
    required_scope = sorted(receipt.check.get("revalidation_scope") or [])
    if not required_scope:
        receipt.flag("scoped revalidation refused: receipt has no failed-condition scope")
        return receipt
    attempted_scope = sorted(condition_ids if condition_ids is not None else required_scope)
    if attempted_scope != required_scope:
        receipt.flag("scoped revalidation refused: attempted conditions do not match failed-condition scope")
        return receipt

    rules = _exact_rules(bundle, {
        "actor": receipt.request.get("requester"),
        "risk_class": receipt.risk_class,
        "action": receipt.request.get("requested_action"),
    })
    if len(rules) != 1:
        receipt.flag("scoped revalidation refused: authority rule is no longer exact")
        return receipt
    rule = rules[0]
    evaluated_at = evaluated_at or now_iso()
    obs = observations.observations_for(receipt.workflow, condition_refs(definitions)) if observations else {}
    current_authority_hash = authority_hash(bundle, {
        "actor": receipt.request.get("requester"),
        "risk_class": receipt.risk_class,
        "action": receipt.request.get("requested_action"),
    })
    if current_authority_hash != receipt.check.get("authority_hash_at_check"):
        receipt.flag("scoped revalidation refused: authority contract changed")
        return receipt
    current = evaluate_conditions(
        definitions, obs, evaluated_at,
        compensation=rule.get("compensation"),
        authority_hash=current_authority_hash,
    )
    receipt.check["conditions"] = current
    receipt.check["failed_conditions"] = failed_conditions(current)
    receipt.check["still_holding"] = holding_condition_ids(current)
    if not current["holds"]:
        receipt.check["revalidation_scope"] = sorted(
            item["condition_id"] for item in receipt.check["failed_conditions"]
        )
        receipt.flag(f"revalidation not cleared ({current['aggregate']}) - still paused")
        return receipt

    receipt.check["revalidated_at"] = evaluated_at
    if _historical_review(receipt):
        receipt.flag("current conditions hold; historical review grants no execution authority")
        return receipt
    if rule.get("requires_human", True):
        if not (approver and approver_role):
            receipt.flag("human approval still required after condition revalidation")
            return receipt
        try:
            receipt = approve(
                receipt,
                approver=approver,
                bundles=bundles,
                approver_role=approver_role,
                scope=",".join(required_scope),
            )
        except PermissionError:
            receipt.flag("scoped revalidation refused: approver lacks authority")
            return receipt
    else:
        receipt.status = AUTHORIZED
        receipt.authority |= {
            "approver": "policy",
            "approval_method": "policy",
            "approved_at": now_iso(),
            "authority_basis": f"revalidation:{current['definition_hash'][:16]}",
            "approval_scope": ",".join(required_scope),
            "action_hash": receipt.request.get("action_hash"),
            "authorization_use": "single_use",
            "consumed_at": None,
            "consumed_by_execution_hash": None,
        }
    receipt.flag(f"scoped revalidation cleared ({current['aggregate']}) - ready to seal via linked child")
    return receipt


def _match_rule(bundle: dict, req: dict) -> dict | None:
    """Legacy action-less snapshot lookup; exact action paths use _exact_rules."""
    for rule in bundle.get("authority_rules", []):
        if _applies(rule, req):
            return rule
    return None


def _expired(rule: dict) -> bool:
    value = rule.get("expires_at")
    if not value:
        return False
    return datetime.fromisoformat(value.replace("Z", "+00:00")) <= datetime.now(timezone.utc)
