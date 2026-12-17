"""Self-check for the feedback loops — runs on a throwaway database.

    python scripts/check_feedback.py

Takes one part through three consecutive quotes, without a browser and
without a model call, and asserts what the loops promise:

  A  a reference excluded with a standing note is held back on the next quote
  B  the same operation added by hand on two quotes becomes a rule candidate;
     once approved, the third draft contains it, labelled with the rule id;
     revoking the rule stops it, and it does not return without new evidence
  C  post-calculation actuals produce an estimate error and a new reference part
  +  a quote cannot be released while a stage lacks an engineer approval
"""

import copy
import json
import os
import sys
import tempfile
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
os.environ["QUOTEMIND_DB"] = str(Path(tempfile.mkdtemp()) / "check.db")

from feedback import api, metrics, rules, store  # noqa: E402
from pipeline import retrieval  # noqa: E402
from pipeline.llm import CACHE_DIR, DEFAULT_RFQ  # noqa: E402

snap = lambda name: json.loads((CACHE_DIR / DEFAULT_RFQ / f"{name}.json").read_text())
CARD, PROC, QUOTE = snap("drawing"), snap("process"), snap("quote")
MPI = {"type": "add_line", "kind": "rt", "key": 130, "label": "100% MPI crack detection",
       "op_type": "crack_detection", "workcenter": "NDT bench", "setup_min": 10, "cycle_min_per_pc": 1.5}
passed = 0


def ok(cond, what):
    global passed
    if not cond:
        raise SystemExit(f"FAILED: {what}")
    passed += 1
    print(f"  ok  {what}")


def take_quote(decisions_retrieve=(), decisions_routing=()):
    qid = store.create_quote(DEFAULT_RFQ, "check", "demo", "demo")
    matches = retrieval.find_similar(CARD, notes=store.notes(active_only=True),
                                     extra_parts=store.library_parts())
    routing = rules.apply(CARD, copy.deepcopy(PROC))
    store.save_stage(qid, "intake", {"review_ms": 20_000})
    store.save_stage(qid, "drawing", {"ai_output": CARD, "final_output": CARD, "review_ms": 120_000,
                                      "shown_fields": 20, "edited_fields": 0})
    store.save_stage(qid, "retrieve", {"ai_output": matches, "review_ms": 60_000, "shown_fields": 5,
                                       "decisions": list(decisions_retrieve)})
    store.sync_notes(qid, "check", [d for d in decisions_retrieve if d.get("scope") == "standing"])
    store.save_stage(qid, "bom_routing", {"ai_output": {"routing": routing}, "final_output": {"routing": routing},
                                          "review_ms": 200_000, "shown_fields": 60,
                                          "decisions": list(decisions_routing)})
    return qid, matches, routing


def release(qid):
    store.save_stage(qid, "quote", {"ai_output": QUOTE, "final_output": QUOTE, "review_ms": 60_000})
    return store.release_quote(qid, 120, "estimate")


print("control")
q1, m1, r1 = take_quote(
    [{"type": "exclude_ref", "part_no": m["part"]["part_no"], "reason": "old induction cell, 11 % scrap",
      "scope": "standing"} for m in retrieval.find_similar(CARD)["matches"][:1]],
    [MPI])
ok(store.release_quote(q1, 120, "estimate") == ["quote"], "release refused while the quotation stage has no approval")
ok(release(q1) == [], "released once every stage is approved")

print("loop A — standing note")
noted = store.notes(active_only=True)[0]["part_no"]
q2, m2, r2 = take_quote(decisions_routing=[MPI])
held = [m for m in m2["matches"] if m.get("standing_note")]
ok(len(held) == 1 and held[0]["part"]["part_no"] == noted, f"{noted} comes back carrying its note")
ok(sum(1 for m in m2["matches"] if m["cost_transferable"] and not m.get("standing_note")) >= 5
   or len(m2["matches"]) > 5, "the held-back part does not use up a reference slot")
release(q2)

print("loop B — rule candidate, approval, application, revocation")
ok(not r1["rules_report"] and not r2["rules_report"], "no rule existed for the first two drafts")
cand = [c for c in rules.candidates() if c["op_type"] == "crack_detection"][0]
ok(cand["status"] == "ready" and cand["support"] == [q1, q2], "two quotes with the same added operation -> candidate")
ok(cand["backtest"]["engineer_added"] == [q1, q2] and not cand["backtest"]["ai_already_had"],
   "backtest: engineer added it on both, the model on neither")
rid = rules.approve(cand["key"], ["induction_hardened"], {}, "Lead PE")
q3, m3, r3 = take_quote()
added = [o for o in r3["routing"] if o.get("_rule") == rid]
ok(len(added) == 1 and rid in added[0]["basis"], f"third draft contains the operation, labelled {rid}")
nums = [o["op"] for o in r3["routing"]]
ok(nums == sorted(nums), "rule-added operation sits at its place in the sequence")
ok(rules.apply(CARD, copy.deepcopy(r3))["rules_report"][0]["result"] == "already_present", "a rule never adds the same operation twice")
release(q3)
store.revoke_rule(rid, "Lead PE", "customer dropped the requirement")
ok(not rules.apply(CARD, copy.deepcopy(PROC))["rules_report"], "a revoked rule no longer applies")
ok(not [c for c in rules.candidates() if c["op_type"] == "crack_detection"],
   "a revoked rule does not come straight back as a candidate")
time.sleep(1.1)   # archive timestamps have one-second resolution
q_open, _, _ = take_quote(decisions_routing=[MPI])
ok(not [c for c in rules.candidates() if c["op_type"] == "crack_detection"],
   "an open (unreleased) quote is not evidence")
release(q_open)
again = [c for c in rules.candidates() if c["op_type"] == "crack_detection"]
ok(len(again) == 1 and again[0]["status"] == "emerging" and again[0]["previously_revoked"]["id"] == rid,
   "a correction made after the revocation starts a new candidate, marked as previously revoked")

print("loop C — post-calculation")
res = api.record_outcome(q1, api.OutcomeIn(outcome="won", qty=250, add_to_library=True, actual={
    "material": 12.0, "machining": 40.0, "heat_treatment": 8.0, "grinding": 12.0, "overhead": 8.0}))
ok(res["cost_error"]["actual_total"] == 80.0 and res["cost_error"]["error_pct"] is not None, "estimate error computed against actuals")
m4 = retrieval.find_similar(CARD, extra_parts=store.library_parts())
ok(m4["matches"][0]["part"]["part_no"] == res["library_part_no"], "the finished job is now the top reference")

print("scoreboard")
sb = metrics.scoreboard()
ok(sb["summary"]["released"] == 4 and sb["control"]["released_without_full_signoff"] == 0, "4 released, 0 without full sign-off")
ok(sb["control"]["release_refused"] == 1, "the refused release was counted")
ok(sb["summary"]["mape_n"] == 1 and sb["summary"]["added_lines"] == 3, "error and missing-information counts match the run")
print(f"\nall {passed} checks passed")
