"""dam verify-action CLI - the cert-drift demo surface.

Usage:
    python -m dam_verify.cli validate <your-receipt.yaml>
    python -m dam_verify.cli verify   examples/verify-action-deploy.json
    python -m dam_verify.cli approve  <decision_id> --approver operator --approver-role change_authority
    python -m dam_verify.cli pre-commit <decision_id>            (ask before acting; exit 1 means hold)
    python -m dam_verify.cli seal     <decision_id> --result success
    python -m dam_verify.cli open-decisions                      (what the policies leave open)
    python -m dam_verify.cli stop-drill <policy.yaml>            (does a stop stop it? exit 1 means no)
    python -m dam_verify.cli replay   <decision_id>
    python -m dam_verify.cli grammar  <decision_id>
    python -m dam_verify.cli chain

Global options such as --receipts-dir come before the subcommand:
    python -m dam_verify.cli --receipts-dir /tmp/receipts verify examples/verify-action-deploy.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from . import stop_drill
from .engine import BundleStore, ReceiptStore, verify_action, approve, pre_commit_check, seal, watch
from .okf import promote_receipt_bundle
from .open_decisions import open_decisions

PROJECT = Path(__file__).resolve().parent.parent
_RESOURCE_ROOT = Path(__file__).resolve().parent / "_resources"
RECEIPT_SCHEMA = _RESOURCE_ROOT / "schemas" / "decision-receipt.schema.json"
if not RECEIPT_SCHEMA.is_file():
    RECEIPT_SCHEMA = PROJECT / "schemas" / "decision-receipt.schema.json"
DEFAULT_BUNDLES_DIR = _RESOURCE_ROOT / "action_bundles"
if not DEFAULT_BUNDLES_DIR.is_dir():
    DEFAULT_BUNDLES_DIR = PROJECT / "dam" / "action_bundles"
DEFAULT_RECEIPTS_DIR = Path.cwd() / "data" / "action_receipts"
DEFAULT_OKF_BUNDLES_DIR = Path.cwd() / "dam" / "bundles"


def _print(r):
    print(json.dumps({
        "decision_id": r.decision_id,
        "status": r.status,
        "workflow": r.workflow,
        "action": r.decision_type,
        "boundary": r.boundary,
        "check": {k: v for k, v in r.check.items() if k != "evidence_seen"},
        "authority": r.authority,
        "findings": r.findings,
    }, indent=2))


def main(argv=None):
    p = argparse.ArgumentParser(prog="dam verify-action")
    p.add_argument(
        "--bundles-dir",
        default=str(DEFAULT_BUNDLES_DIR),
        help="Authority bundle directory (default: dam/action_bundles)",
    )
    p.add_argument(
        "--receipts-dir",
        default=str(DEFAULT_RECEIPTS_DIR),
        help="Receipt store directory (default: data/action_receipts)",
    )
    p.add_argument(
        "--okf-bundles-dir",
        default=str(DEFAULT_OKF_BUNDLES_DIR),
        help="OKF/DAM bundle output directory for promote (default: dam/bundles)",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    vl = sub.add_parser("validate"); vl.add_argument("receipt_file")
    v = sub.add_parser("verify");  v.add_argument("action_file")
    a = sub.add_parser("approve"); a.add_argument("decision_id"); a.add_argument("--approver", required=True); a.add_argument("--approver-role", required=True); a.add_argument("--resolves-hold", metavar="EVENT_ID")
    pc = sub.add_parser("pre-commit"); pc.add_argument("decision_id")
    sub.add_parser("open-decisions")
    sd = sub.add_parser("stop-drill"); sd.add_argument("policy_file"); sd.add_argument("--json", action="store_true")
    s = sub.add_parser("seal");    s.add_argument("decision_id"); s.add_argument("--result", default="success")
    sub.add_parser("watch")
    sh = sub.add_parser("show");   sh.add_argument("decision_id")
    rp = sub.add_parser("replay"); rp.add_argument("decision_id")
    g = sub.add_parser("grammar"); g.add_argument("decision_id")
    sub.add_parser("chain")
    pr = sub.add_parser("promote"); pr.add_argument("decision_id"); pr.add_argument("--title", default=None); pr.add_argument("--approve", action="store_true")

    args = p.parse_args(argv)
    bundles = BundleStore(Path(args.bundles_dir))
    receipts = ReceiptStore(Path(args.receipts_dir))

    if args.cmd == "validate":
        return _validate(args.receipt_file)
    elif args.cmd == "stop-drill":
        report = stop_drill.drill(stop_drill.load(args.policy_file))
        print(json.dumps(report, indent=2) if args.json else stop_drill.render(report))
        return 0 if report["results"] and not report["failed"] else 1
    elif args.cmd == "verify":
        req = json.loads(Path(args.action_file).read_text())
        r = verify_action(req, bundles)
        receipts.save(r)
        _print(r)
    elif args.cmd == "approve":
        r = receipts.load(args.decision_id)
        hold = next((event for event in receipts.events() if event["event_id"] == args.resolves_hold), {}) \
            if args.resolves_hold else None
        r = approve(r, approver=args.approver, bundles=bundles, approver_role=args.approver_role, resolves_hold=hold)
        receipts.save(r)
        _print(r)
    elif args.cmd == "pre-commit":
        answer = pre_commit_check(receipts, args.decision_id, bundles)
        print(json.dumps(answer, indent=2))
        return 0 if answer["result"] == "usable" else 1
    elif args.cmd == "open-decisions":
        print(json.dumps(open_decisions(receipts), indent=2))
    elif args.cmd == "seal":
        r = receipts.load(args.decision_id)
        r = seal(r, {"executed_by": "workflow", "execution_result": args.result, "canonical_action": r.request["canonical_action"]}, bundles)
        receipts.save(r)
        _print(r)
    elif args.cmd == "watch":
        children = watch(receipts, bundles)
        print(f"reopen_events: {len(children)}")
        for child in children:
            print(
                f"  {child.reopen_event_id}  parent={child.parent_receipt_id}  "
                f"child={child.decision_id}"
            )
    elif args.cmd == "show":
        r = receipts.load(args.decision_id)
        print(json.dumps(r.to_dict(), indent=2))
    elif args.cmd == "replay":
        print(replay(receipts.load(args.decision_id)))
    elif args.cmd == "grammar":
        from .grammar import compile_action_schema
        print(json.dumps(compile_action_schema(receipts.load(args.decision_id)), indent=2))
    elif args.cmd == "chain":
        ok, broken = receipts.chain.verify()
        print(f"chain intact: {ok}" + ("" if ok else f" - broken at entry {broken}"))
    elif args.cmd == "promote":
        r = receipts.load(args.decision_id)
        out = promote_receipt_bundle(
            r,
            Path(args.okf_bundles_dir),
            approve=args.approve,
            title=args.title,
        )
        if not out["approved"]:
            print("DRY RUN - nothing written. Receipt bundle promotion is human-gated.")
            print(f"Would write: {out['path']}\n")
            print(out["content"])
            print("\nRe-run with promote <decision_id> --approve to write this OKF bundle.")
        else:
            print(f"Promoted receipt {r.decision_id} -> {out['path']}")
            print("  state: verified | verification: dam=verified user=approved")
    return 0


def _validate(receipt_path: str) -> int:
    """Validate a receipt file against the schema and report conformance.

    Returns exit code 0 when the file passes schema validation;
    non-zero (2) when there are validation errors.  Named gaps are
    printed so the caller can see exactly what is missing.

    The receipt file may be YAML or JSON.
    """
    path = Path(receipt_path)
    if not path.exists():
        print(f"not found: {receipt_path}")
        return 1

    raw = path.read_text()
    try:
        doc = yaml.safe_load(raw)
    except Exception:
        try:
            doc = json.loads(raw)
        except Exception:
            print(f"cannot parse as YAML or JSON: {receipt_path}")
            return 1

    schema = json.loads(RECEIPT_SCHEMA.read_text())
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(doc), key=lambda e: str(e.path))

    if not errors:
        hashes_ok = _report_conformance(doc)
        print("PASS: schema valid")
        if hashes_ok:
            print("conformance: L2 Bound  (hashes present)")
        else:
            print("conformance: L1 Documented  (schema-valid, hashes absent or unverified)")
        return 0

    print(f"FAIL: {len(errors)} validation error(s)")
    for e in errors:
        path_str = " -> ".join(str(p) for p in e.path) if e.path else "(root)"
        print(f"  {path_str}: {e.message}")
    print("conformance: below L1  (schema validation failed)")
    return 2


def _report_conformance(doc: dict) -> bool:
    """Return True when check-time and execution-time hashes are present."""
    chk = doc.get("check", {})
    exe = doc.get("execution", {})
    return bool(chk.get("context_hash_at_check") and exe.get("context_hash_at_execution"))


def replay(r) -> str:
    """Render a receipt as the decision story. This is the auditor view."""
    req, chk, auth, exe = r.request, r.check, r.authority, r.execution
    lines = [
        f"DECISION {r.decision_id}  [{r.status.upper()}]",
        f"  workflow   : {r.workflow}  (risk: {r.risk_class})",
        f"  requested  : '{req.get('requested_action')}' by {req.get('requester')} at {req.get('requested_at')}",
        f"  checked    : {chk.get('checked_at', 'never')} against {len(chk.get('evidence_seen', {}))} evidence sources",
        f"               context hash at check: {chk.get('context_hash_at_check', 'n/a')}",
        f"  authority  : {auth.get('approver', 'NONE')} via {auth.get('approval_method', 'n/a')}"
        f" | scope: {auth.get('approval_scope', 'n/a')}",
        f"               basis: {auth.get('authority_basis', 'n/a')} | SoD ok: {auth.get('separation_of_duties_ok', 'n/a')}",
        f"  boundary   : allowed {r.boundary.get('allowed_actions', [])} | {r.boundary.get('failure_mode', 'n/a')}",
        f"  executed   : {exe.get('executed_at', 'not executed')}"
        + (f" | context hash at use: {exe.get('context_hash_at_execution')}" if exe else ""),
        f"  replayable : {r.replayable} | integrity: {r.receipt.get('integrity_hash', 'unsealed')}",
    ]
    if chk.get("context_hash_at_check") and exe.get("context_hash_at_execution"):
        match = chk["context_hash_at_check"] == exe["context_hash_at_execution"]
        lines.append(f"  check==use : {match}" + ("" if match else "  << TOCTOU: world changed between approval and action"))
    for finding in r.findings:
        lines.append(f"  finding    : {finding['finding']}")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
