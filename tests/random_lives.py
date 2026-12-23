"""Random lives: run the ODR engine next to a small model written from docs/lifecycle.md, and compare.

  python3 random_lives.py PATH_TO_ODR [--lives 20000] [--seed 1]

Synthetic. A life is a seeded series of events on one simulated clock: alerts, frozen sources,
approvals, revocations, policy changes, checks, payments. After each step engine and model must
agree. Each kind of disagreement is cut down to the shortest series that still shows it.

The engine and this model have the same author, so agreement shows that code and text match. It
doesn't show that the text is right. A question the lives never reach is not tested: read "seen".
"""
from __future__ import annotations

import argparse
import copy
import json
import random
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = datetime.now(timezone.utc).replace(microsecond=0)
FLOW, ROLE, PERSON, MAX_AGE = "supplier_payment", "ap_approver", "approver_1", 60
SOURCES = {"no_alert": "fraud_desk", "no_dispute": "dispute_desk"}
AFTER = (None, "recheck", "reapproval")
RECORDS = (None, ("m1", "here"), ("m1", "moved"), ("m2", "here"))
CLOCK = [0]  # minutes since BASE; the engine's own clock is patched to it


def at(minute):
    return (BASE + timedelta(minutes=minute)).isoformat()


# ---------------------------------------------------------------- the model, from the text

class Model:
    def __init__(self, required, late):
        self.required, self.late = required, late
        self.rule, self.record = None, RECORDS[1] if required else None
        self.reading, self.known, self.approvals, self.holds = {}, [], [], []

    def state(self, cid, now):
        value, seen, expires, _ = self.reading[cid]
        if seen > now:
            return "unknown"
        if (expires is not None and now >= expires) or now - seen > MAX_AGE:
            return "stale"
        return "holding" if value == "none" else "breached"

    def look(self, now):
        """A check, an approval request or a seal leaves what it saw on record."""
        states = {cid: self.state(cid, now) for cid in SOURCES}
        self.known += [(cid, *self.reading[cid], states[cid]) for cid in SOURCES]
        return states

    def failed_since(self, approval, states):
        """An alert on record, seen by its source after the approval, and gone now."""
        failed = set()
        for cid, value, seen, *_ in self.known:
            if value != "none" and seen >= approval["at"]:
                failed.add(cid)
        if approval["rule"] == self.rule:
            failed = {cid for cid in failed if self.reading[cid][0] == "none"}
        return tuple(sorted(failed))

    def approve(self, action, now, named):
        states = self.look(now)
        if set(states.values()) != {"holding"}:
            return None
        self.approvals.append({"n": len(self.approvals), "action": action, "at": now, "rule": self.rule,
                               "record": self.record, "named": named, "status": "live"})
        return self.approvals[-1]

    def on_record(self, named):
        return named and named["true"]

    def answered(self, approval):
        """Holds the approver named, those that hold lists, and those the held approval had itself answered."""
        out, walked = [], {approval["n"]}
        while self.on_record(approval["named"]):
            hold = self.holds[approval["named"]["hold"]]
            if hold["approval"] in walked:
                break
            walked.add(hold["approval"])
            out += [hold, *(self.holds[n] for n in hold["lists"])]
            approval = self.approvals[hold["approval"]]
        return out

    def covers(self, answer, hold):
        """Naming a hold answers that hold and what was held before it on the same approval."""
        return answer["approval"] == hold["approval"] and answer["n"] >= hold["n"]

    def check(self, n, now, record=True):
        approval, why = self.approvals[n], []
        over = approval["status"] != "live"
        if over:
            why.append(approval["status"])
        if approval["rule"] != self.rule:
            why.append("rule changed")
        # what earlier looks left on record, before this one
        states = {cid: self.state(cid, now) for cid in SOURCES}
        why += [f"{cid} {state}" for cid, state in states.items() if state != "holding"]
        if not over:
            for cid, (value, seen, _, ident) in self.reading.items():
                for known_cid, then, then_seen, _, then_ident, _ in self.known:
                    if known_cid == cid and then != value and then_seen >= seen:
                        why.append(f"{cid} older than a reading on record")
                    if known_cid == cid and ident is not None and ident == then_ident and then_seen != seen:
                        why.append(f"{cid} redated")
        if any(other["action"] == approval["action"] and other["status"] == "spent" for other in self.approvals
               if other["n"] != n):
            why.append("done or attempted already")
        failed, questions, needs = self.failed_since(approval, states), [], False
        if failed and self.rule != "recheck":
            why.append("failed since approval")
            needs = True
            if self.rule is None:
                questions.append(("after_condition_failure", failed))
        if self.required:
            if self.record is None:
                why.append("no adoption record")
            elif approval["record"] is None:
                if self.late != "accept":
                    why.append("adoption record came late")
                    needs = True
                    if self.late is None:
                        questions.append(("late_adoption_record", ()))
            elif approval["record"][0] != self.record[0]:
                why.append("another adoption record")
                needs = True
        if over:
            questions, needs = [], False
        lists = []
        if approval["named"] and not approval["named"]["true"]:
            why.append("names a hold that is not on record")
        else:
            mine = self.answered(approval)
            lists = [hold["n"] for hold in self.holds
                     if hold["needs"] and hold["action"] == approval["action"] and hold["approval"] != n
                     and hold["at"] <= approval["at"] and not any(self.covers(answer, hold) for answer in mine)]
            if lists:
                why.append("an earlier hold is not mentioned")
        if record:
            if not over and approval["rule"] == self.rule:  # otherwise the check stops before it reads the sources
                self.look(now)
            if why:
                self.holds.append({"n": len(self.holds), "approval": n, "action": approval["action"], "at": now,
                                   "needs": needs, "questions": questions, "lists": lists})
        return sorted(set(why)), sorted(questions), needs

    def register(self):
        rows = {}
        for hold in self.holds:
            for question in hold["questions"]:
                rows.setdefault(question, {}).setdefault(hold["approval"], []).append(hold)
        out = {}
        for question, cases in rows.items():
            settled = 0
            for holds in cases.values():
                for approval in self.approvals:
                    if approval["status"] == "revoked":
                        continue
                    before, mine = [hold for hold in holds if hold["at"] <= approval["at"]], self.answered(approval)
                    if before and all(any(self.covers(answer, hold) for answer in mine) for hold in before):
                        settled += 1
                        break
            out[question] = (len(cases), settled, len(cases) - settled)
        return out


# ---------------------------------------------------------------- the engine, on the same clock

class Engine:
    def __init__(self, odr, required, late):
        self.odr, self.required, self.late = odr, required, late
        self.rule, self.record, self.reading, self.now = None, RECORDS[1] if required else None, {}, 0
        self.ids, self.holds = [], []
        world = self

        class Store(odr.ReceiptStore):
            """The real store's rules without the disk."""
            def __init__(self):
                self.receipts, self.log = {}, {}

            def save(self, r):
                old = self.receipts.get(r.decision_id)
                if old and old["status"] in (odr.SEALED, odr.REVOKED) and old != r.to_dict():
                    raise ValueError("already final")
                self.receipts[r.decision_id] = json.loads(json.dumps(r.to_dict()))

            def load(self, key):
                return odr.Receipt(**copy.deepcopy(self.receipts[key]))

            def all(self):
                return [self.load(key) for key in sorted(self.receipts)]

            def save_event(self, event):
                self.log[event["event_id"]] = json.loads(json.dumps(event))

            def events(self):
                return copy.deepcopy([self.log[key] for key in sorted(self.log)])

        class Bundles:
            def resolve(self, _):
                return world.bundle()

            def evidence_for(self, _, refs):
                return {}, list(refs)

        class Observations:
            def observations_for(self, _, refs):
                found = {}
                for cid, ref in SOURCES.items():
                    value, seen, expires, ident = world.reading[cid]
                    found[ref] = {"observed_value": value, "last_validated_at": at(seen)}
                    if expires is not None:
                        found[ref]["expires_at"] = at(expires)
                    if ident is not None:
                        found[ref]["observation_id"] = ident
                return {ref: found[ref] for ref in refs}

        self.store, self.bundles, self.observations = Store(), Bundles(), Observations()

    @property
    def now(self):
        return CLOCK[0]

    @now.setter
    def now(self, minute):
        CLOCK[0] = minute

    def bundle(self):
        rule = {"actors": ["agent"], "risk_classes": ["high"], "allowed_actions": ["pay"], "requires_human": True,
                "basis": "policy://payments"}
        if self.rule:
            rule["after_condition_failure"] = self.rule
        if self.required:
            rule["requires_adoption_record"] = True
        if self.late:
            rule["late_adoption_record"] = self.late
        adoption = {"adopted_by": "cfo", "effective_at": None}
        if self.record:
            adoption["record"] = {"digest": self.record[0], "ref": self.record[1]}
        return {"workflow": FLOW, "version": 1, "adoption": adoption, "authority_rules": [rule],
                "human_gate": {"allowed_roles": [ROLE], "role_assignments": {ROLE: [PERSON]}},
                "conditions": [{"condition_id": cid, "source_ref": ref, "operator": "eq", "expected_value": "none",
                                "max_age_seconds": MAX_AGE * 60} for cid, ref in SOURCES.items()]}

    def approve(self, action, named):
        request = {"workflow": FLOW, "actor": "agent", "action": "pay", "risk_class": "high", "params": {"invoice": action}}
        receipt = self.odr.verify_action(request, self.bundles, self.observations, at(self.now))
        try:
            self.odr.approve(receipt, PERSON, self.bundles, ROLE, approval_ttl_seconds=10 ** 8, resolves_hold=named)
        except ValueError:
            self.store.save(receipt)
            return None
        self.store.save(receipt)
        self.ids.append(receipt.decision_id)
        return receipt.decision_id

    def check(self, n):
        return self.odr.pre_commit_check(self.store, self.ids[n], self.bundles, self.observations, at(self.now))

    def seal(self, n):
        receipt = self.store.load(self.ids[n])
        receipt = self.odr.seal(receipt, {"canonical_action": receipt.request["canonical_action"]}, self.bundles,
                                self.observations, at(self.now))
        self.store.save(receipt)
        return receipt.status

    def register(self):
        return {(row["question"], tuple(row["conditions"])):
                (row["cases_held"], sum(row["settled_by_role"].values()), row["still_open"])
                for row in self.odr.open_decisions(self.store)}


# ---------------------------------------------------------------- one life

class Differs(Exception):
    """args: signature, detail"""


def life(odr, setup, series, seen=None):
    seen = seen if seen is not None else Counter()
    required, late = setup
    model, engine = Model(required, late), Engine(odr, required, late)
    now, idents, sealed = 0, 0, Counter()
    history = {cid: [] for cid in SOURCES}

    def read(cid, value, when, expires=None, ident=None):
        history[cid].append((value, when, expires, ident))
        model.reading[cid] = engine.reading[cid] = history[cid][-1]

    for cid in SOURCES:
        read(cid, "none", 0)

    def ask(n, tag=""):
        before = copy.deepcopy(engine.store.receipts)
        got = engine.check(n)
        if engine.store.receipts != before:
            raise Differs("rule 1: a check changed a receipt", "")
        why, questions, needs = model.check(n, now)
        asked = sorted((item["question"], tuple(item["conditions"])) for item in got["open_decisions"])
        seen[f"answer {got['result']}"] += 1
        for question, _ in asked:
            seen[f"question {question}"] += 1
        if (got["result"] == "hold") != bool(why):
            raise Differs(f"check{tag}: engine {got['result']}, model {'hold' if why else 'usable'}: "
                          + ", ".join(sorted({' '.join(w.split()[-4:]) for w in why})), {"engine": got["reasons"], "model": why})
        if got["result"] == "hold":
            engine.holds.append(got)
        if asked != questions:
            extra = "more" if len(asked) > len(questions) or any(
                set(a[1]) > set(q[1]) for a, q in zip(asked, questions)) else "fewer"
            raise Differs(f"questions: engine asks {extra} than the text ({model.approvals[n]['status']})",
                          {"engine": asked, "model": questions})
        if got["needs_new_approval"] != needs:
            raise Differs(f"needs a new approval: engine {got['needs_new_approval']}, model {needs}", {"model": why})
        if any(value in json.dumps(odr.open_decisions(engine.store)) for value in (PERSON,)):
            raise Differs("rule 6: a name in the register", "")
        return got

    def compare_register():
        got, want = engine.register(), model.register()
        for question in sorted(set(got) | set(want)):
            if got.get(question) != want.get(question):
                a, b = got.get(question, (0, 0, 0)), want.get(question, (0, 0, 0))
                gone = any(approval["status"] == "revoked" and approval["named"] and approval["named"]["true"]
                           for approval in model.approvals)
                word = f"settled, model open ({'answer revoked' if gone else 'answer not on record'})" if a[1] > b[1] else "open, model settled" if a[1] < b[1] else f"counts {a[0]} cases, model {b[0]}"
                raise Differs(f"register: {question[0]}: engine {word}", {"engine (held, settled, open)": a, "model": b})
            if got[question][0] != got[question][1] + got[question][2]:
                raise Differs("rule 4: held is not settled + open", got[question])

    for step in series:
        now += 1
        engine.now = now
        op, args = step[0], step[1:]
        live = len(model.approvals)
        done = True
        if op in ("open", "close"):
            idents += 1
            read(args[0], "open" if op == "open" else "none", now, now + args[1] if args[1] else None, f"o{idents}")
        elif op == "refresh":
            for cid in SOURCES:
                idents += 1
                read(cid, model.reading[cid][0], now, None, f"o{idents}")
        elif op == "older":
            done = len(history[args[0]]) > 1
            if done:
                read(args[0], *history[args[0]][-2])
        elif op == "redate":
            value, _, expires, ident = model.reading[args[0]]
            done = ident is not None
            if done:
                read(args[0], value, now, None, ident)
        elif op == "wait":
            now += args[0]
        elif op == "rule":
            model.rule = engine.rule = args[0]
        elif op == "record":
            model.record = engine.record = args[0]
        elif op == "approve":
            action, way, back = args
            holds = [n for n, hold in enumerate(model.holds) if hold["action"] == action]
            named = given = None
            if way != "none" and holds:
                n = holds[-1] if way in ("last", "ghost", "altered") else holds[-1 - back % len(holds)]
                named, given = {"hold": n, "true": True}, copy.deepcopy(engine.holds[n])
                if way == "ghost":
                    named["true"], given["event_id"] = False, "PC-not-on-record"
                elif way == "altered":
                    named["true"], given["reasons"] = False, ["something else"]
            ours, theirs = model.approve(action, now, named), engine.approve(action, given)
            if (ours is None) != (theirs is None):
                raise Differs("approve: one accepts, the other refuses", "")
            seen["approval refused" if ours is None else f"approval names {way if named else 'none'}"] += 1
        elif not live:
            done = False
        else:
            n = live - 1 - args[0] % live
            if op == "check":
                ask(n)
            elif op == "revoke":
                done = model.approvals[n]["status"] == "live"
                if done:
                    odr.revoke_approval(engine.store, engine.ids[n], engine.bundles, PERSON, ROLE, "wrong supplier")
                    model.approvals[n]["status"] = "revoked"
            elif op == "pay":
                if ask(n)["result"] == "usable":
                    if engine.seal(n) != odr.SEALED:
                        raise Differs("rule 3: usable, then not sealed at the same moment", "")
                    model.look(now)
                    sealed[n] += 1
                    model.approvals[n]["status"] = "spent"
                    left = [hold for hold in model.holds if hold["action"] == model.approvals[n]["action"] and hold["questions"]]
                    seen["paid after a named question" if left else "paid"] += 1
            elif op == "blind":  # an act without asking first
                was = model.approvals[n]["status"]
                try:
                    status = engine.seal(n)
                except ValueError:
                    status = None
                if was != "live" and status is not None:
                    raise Differs(f"rule 2: a {was} approval sealed or was accepted again", status)
                if was == "live":
                    if model.approvals[n]["rule"] == model.rule:
                        model.look(now)
                    model.approvals[n]["status"] = "spent"
        if done:
            seen[f"event {op}"] += 1
        compare_register()

    # Rule 7: once the world is fine, some approval must be able to go through.
    now += 200
    for cid in SOURCES:
        idents += 1
        read(cid, "none", now, None, f"o{idents}")
    if required and not model.record:
        model.record = engine.record = RECORDS[1]
    used = {approval["action"] for approval in model.approvals if approval["status"] == "spent"}
    for action in sorted({approval["action"] for approval in model.approvals} - used):
        ways = [None] + [hold for hold in engine.holds if engine.store.load(hold["parent_receipt_id"]).request["params"]["invoice"] == action]
        ok = False
        for given in reversed(ways):
            trial, kept = copy.copy(engine), engine.store
            trial.store, trial.ids = copy.deepcopy(kept), list(engine.ids)
            for later in range(1, 4):  # an approver may be held again, and then name that hold
                trial.now = now + later
                if not trial.approve(action, given):
                    break
                given = trial.check(len(trial.ids) - 1)
                ok = given["result"] == "usable"
                if ok:
                    break
            if ok:
                break
        seen["way out found" if ok else "stuck"] += 1
        if not ok:
            raise Differs("rule 7: the world is fine and no approval can pass", {"tried": len(ways)})


def new_life(rng):
    cid = lambda: rng.choice(list(SOURCES))
    makers = [
        (6, lambda: ("open", cid(), rng.choice((None, None, None, 5)))), (8, lambda: ("close", cid(), rng.choice((None, None, None, 5)))),
        (3, lambda: ("refresh",)), (2, lambda: ("older", cid())), (1, lambda: ("redate", cid())),
        (2, lambda: ("wait", rng.choice((5, 70)))), (1, lambda: ("rule", rng.choice(AFTER))),
        (2, lambda: ("record", rng.choice(RECORDS))),
        (9, lambda: ("approve", rng.choice("AAB"), rng.choice(("none", "last", "last", "last", "older", "ghost", "altered")), rng.randrange(1, 4))),
        (2, lambda: ("revoke", rng.randrange(3))), (12, lambda: ("check", rng.choice((0, 0, 1, 2)))),
        (4, lambda: ("pay", rng.choice((0, 0, 1)))), (1, lambda: ("blind", rng.randrange(3)))]
    weights = [weight for weight, _ in makers]
    setup = rng.choice(((False, None), (False, None), (True, None), (True, "accept"), (True, "reapproval")))
    series = [("rule", rng.choice((None, None, "recheck", "reapproval"))), ("approve", "A", "none", 1)]
    way = lambda: ("approve", "A", rng.choice(("last", "last", "last", "last", "older", "ghost", "altered", "none")), rng.randrange(1, 4))

    def alarm():
        one, two = rng.sample(list(SOURCES), 2)
        return [("open", one, rng.choice((None, None, 5))), ("check", 0), ("close", one, None), ("check", 0),
                *([("open", two, None), ("close", two, None), ("check", 0)] if rng.random() < .4 else []),
                way(), ("check", 0), rng.choice((("pay", 0), ("revoke", 0), ("check", 1)))]

    def late_record():
        return [("record", None), ("approve", "A", "none", 1), ("record", RECORDS[1]), ("check", 0), way(), ("pay", 0)]

    while len(series) < 5:  # ordinary stories with steps missing and noise between them
        for step in rng.choices(([], alarm(), late_record()), (3, 5, 1 + setup[0]))[0] or [
                rng.choices(makers, weights)[0][1]() for _ in range(rng.randrange(3, 10))]:
            if rng.random() < .85:
                series.append(step)
            if rng.random() < .15:
                series.append(rng.choices(makers, weights)[0][1]())
    return setup, series[:17]


def signature(odr, setup, series):
    try:
        life(odr, setup, series)
    except Differs as found:
        return found.args
    return None


def shorten(odr, setup, series, want):
    changed = True
    while changed:
        changed = False
        for i in range(len(series) - 1, -1, -1):
            shorter = series[:i] + series[i + 1:]
            got = signature(odr, setup, shorter)
            if got and got[0] == want:
                series, changed = shorter, True
    return series


def load(path):
    sys.path.insert(0, str(path))
    import dam_verify.engine as engine
    from dam_verify.open_decisions import open_decisions
    from dam_verify.receipt import REVOKED, SEALED, Receipt
    engine.now_iso = lambda: at(CLOCK[0])
    engine.open_decisions, engine.REVOKED, engine.SEALED, engine.Receipt = open_decisions, REVOKED, SEALED, Receipt
    return engine


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("odr", type=Path)
    ap.add_argument("--lives", type=int, default=20000)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    odr, seen, found, times = load(args.odr), Counter(), {}, Counter()
    for number in range(args.lives):
        setup, series = new_life(random.Random(f"{args.seed}:{number}"))
        try:
            life(odr, setup, series, seen)
        except Differs as differs:
            times[differs.args[0]] += 1
            best = found.get(differs.args[0])
            if best is None or (times[differs.args[0]] <= 25 and len(series) < len(best[2]) + 6):
                short = shorten(odr, setup, series, differs.args[0])
                if best is None or len(short) < len(best[2]):
                    found[differs.args[0]] = (f"{args.seed}:{number}", setup, short, signature(odr, setup, short)[1])
    print(json.dumps({"lives": args.lives, "seed": args.seed, "seen": dict(sorted(seen.items()))}, indent=1))
    for name, count in times.most_common():
        life_id, setup, series, detail = found[name]
        print(f"\n## {name}\n   {count} lives · shortest from {life_id} · needs record, late rule: {setup}")
        for step in series:
            print("     ", *step)
        print("  ", detail)
    print(f"\n{len(times)} kinds of disagreement")
    return 1 if times else 0


if __name__ == "__main__":
    sys.exit(main())
