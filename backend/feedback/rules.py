"""Loop B — recurring engineer corrections become approved routing rules.

No LLM anywhere in this module. A correction is grouped by a deterministic
key: (part family, operation type). The operation type comes from a controlled
catalogue the engineer picks from when adding an operation — the same idea as
workcenter master data in an ERP — so "MPI crack test" and "magnetic particle
inspection" land in the same group without anyone guessing at meaning.

Lifecycle:  engineer adds op  ->  candidate (>= THRESHOLD quotes)  ->  a named
person approves, optionally narrowing the scope  ->  rule is applied to every
later routing draft as plain code, labelled with its id and origin  ->  can be
revoked; an engineer striking a rule-added op is counted against the rule.

Model weights and prompts are never touched: the governance position in
docs/solution-design.md §3.4 ("no online learning") stays intact.
"""

import re
from collections import Counter
from statistics import median

from pipeline.retrieval import _material_class
from pipeline.vocab import OP_TYPES

from . import store

THRESHOLD = 2  # distinct quotes carrying the same correction before it is proposed

_ORDER = {k: o for k, _, o, _ in OP_TYPES}
_LABEL = {k: l for k, l, _, _ in OP_TYPES}

TAG_LABELS = {
    "induction_hardened": "induction hardened",
    "case_hardened": "case hardened",
    "spline": "has spline",
    "keyway": "has keyway",
    "thread": "has thread",
    "ground_seats": "ground fits (h5–h7 / Ra ≤ 0.8)",
}


def catalogue() -> list[dict]:
    return [{"key": k, "label": l, "order": o} for k, l, o, _ in OP_TYPES]


def _strip_context(text: str) -> str:
    """'Post-hardening runout check … before grinding' is not a hardening or a
    grinding op: drop references to neighbouring ops before classifying."""
    return re.sub(r"\b(post-|after |before |prior to |pre-)\s*[a-z-]+", " ", text.lower())


def op_types_in(operation: str) -> set[str]:
    text = _strip_context(operation or "")
    return {k for k, _, _, kws in OP_TYPES if any(kw in text for kw in kws)}


def primary_type(op: dict) -> str:
    """The type an operation was given (by the model or by the engineer, both
    from the catalogue); keyword classification only when it carries none."""
    for key in ("_op_type", "op_type"):
        if op.get(key) in _ORDER and op[key] != "other":
            return op[key]
    text = _strip_context(op.get("operation") or "")
    best, pos = "other", len(text) + 1
    for k, _, _, kws in OP_TYPES:
        for kw in kws:
            i = text.find(kw)
            if 0 <= i < pos:
                best, pos = k, i
    return best


def has_type(ops: list[dict], op_type: str) -> dict | None:
    """First op in a routing that performs `op_type`. A final-inspection or
    packing line that merely names the spline or the thread does not count."""
    for o in ops:
        prim = primary_type(o)
        if prim == op_type:
            return o
        if o.get("op_type") in _ORDER or o.get("_op_type") in _ORDER:
            continue      # typed from the catalogue: its type is its type, wording is not evidence
        if prim in ("inspection", "in_process_inspection", "packing"):
            continue
        if op_type in op_types_in(o.get("operation")):
            return o
    return None


def card_tags(card: dict) -> set[str]:
    text = " ".join(
        [str(card.get("material") or "")]
        + [f"{f.get('feature', '')} {f.get('spec', '')}" for f in card.get("features") or []]
        + [str(x) for x in card.get("critical_requirements") or []]
    ).lower()
    tags = set()
    if "induction" in text:
        tags.add("induction_hardened")
    if "case harden" in text or "carburi" in text:
        tags.add("case_hardened")
    if "spline" in text or "din 5480" in text:
        tags.add("spline")
    if "keyway" in text:
        tags.add("keyway")
    if "thread" in text or re.search(r"\bm\d{1,2}\s*x\s*\d", text):
        tags.add("thread")
    if re.search(r"\bh[5-7]\b", text) or "ground" in text:
        tags.add("ground_seats")
    cls = _material_class(card.get("material"))
    if cls:
        tags.add(f"mat:{cls}")
    return tags


def tag_label(tag: str) -> str:
    if tag.startswith("mat:"):
        return "material class " + tag[4:].replace("_", " ")
    return TAG_LABELS.get(tag, tag)


def _matches(rule: dict, card: dict) -> bool:
    return card.get("part_type") == rule["family"] and set(rule["tags"]) <= card_tags(card)


# ------------------------------------------------------------- archive view --

def _archive() -> list[dict]:
    """One record per *released* quote. An open quote is unfinished work, not
    evidence: it neither supports a rule candidate nor counts in a backtest."""
    quotes = {q["id"]: q for q in store.list_quotes() if q["status"] == "released"}
    runs: dict[str, dict] = {}
    for r in store.stage_runs():
        runs.setdefault(r["quote_id"], {})[r["stage"]] = r
    evs: dict[str, list] = {}
    for e in store.events():
        evs.setdefault(e["quote_id"], []).append(e)
    out = []
    for qid, st in sorted(runs.items()):
        if qid not in quotes or "drawing" not in st or "bom_routing" not in st:
            continue
        card = st["drawing"]["final_output"] or {}
        ai_routing = ((st["bom_routing"]["ai_output"] or {}).get("routing") or {}).get("routing") or []
        out.append({
            "quote_id": qid, "released_at": quotes[qid]["released_at"], "card": card, "tags": card_tags(card),
            "ai_ops": [o for o in ai_routing if not o.get("_rule")],
            "rule_ops": [o for o in ai_routing if o.get("_rule")],
            "events": evs.get(qid, []),
        })
    return out


def backtest(family: str, tags: list[str], op_type: str, archive: list[dict] | None = None) -> dict:
    """Replay a (candidate) rule over the archive: where would it have fired,
    and did the engineer's own decisions agree with it?"""
    archive = archive if archive is not None else _archive()
    rule = {"family": family, "tags": tags}
    res = {"quotes_checked": len(archive), "matched": [], "ai_already_had": [],
           "engineer_added": [], "engineer_removed": []}
    for q in archive:
        if not _matches(rule, q["card"]):
            continue
        res["matched"].append(q["quote_id"])
        if has_type(q["ai_ops"], op_type):
            res["ai_already_had"].append(q["quote_id"])
        for e in q["events"]:
            p = e["payload"] or {}
            if e["type"] == "add_line" and p.get("kind") == "rt" and p.get("op_type") == op_type:
                res["engineer_added"].append(q["quote_id"])
            if (e["type"] == "remove_line" and p.get("kind") == "rt" and not p.get("rule_id")
                    and op_type in op_types_in(p.get("label"))):
                res["engineer_removed"].append(q["quote_id"])
    for k in ("matched", "ai_already_had", "engineer_added", "engineer_removed"):
        res[k] = sorted(set(res[k]))
    return res


def candidates() -> list[dict]:
    archive = _archive()
    active = {(r["family"], r["op_type"]) for r in store.rules("active")}
    # A revoked rule does not come straight back: only corrections made after
    # the revocation count as new evidence for the same (family, operation type).
    revoked: dict[tuple, dict] = {}
    for r in store.rules("revoked"):
        key = (r["family"], r["op_type"])
        if key not in revoked or r["revoked_at"] > revoked[key]["revoked_at"]:
            revoked[key] = r
    groups: dict[tuple, list] = {}
    for q in archive:
        for e in q["events"]:
            p = e["payload"] or {}
            if e["type"] != "add_line" or p.get("kind") != "rt":
                continue
            ot = p.get("op_type")
            if not ot or ot == "other":
                continue
            key = (q["card"].get("part_type"), ot)
            if key in revoked and (q["released_at"] or "") <= revoked[key]["revoked_at"]:
                continue
            groups.setdefault(key, []).append((q, p))
    out = []
    for (family, ot), items in sorted(groups.items(), key=lambda kv: str(kv[0])):
        if (family, ot) in active:
            continue
        quotes = sorted({q["quote_id"] for q, _ in items})
        common = set.intersection(*[q["tags"] for q, _ in items])
        latest = items[-1][1]
        wcs = Counter((p.get("workcenter") or "").strip() for _, p in items if (p.get("workcenter") or "").strip())
        template = {
            "operation": latest.get("label") or _LABEL.get(ot, ot),
            "workcenter": wcs.most_common(1)[0][0] if wcs else "",
            "setup_min": round(median([float(p.get("setup_min") or 0) for _, p in items]), 1),
            "cycle_min_per_pc": round(median([float(p.get("cycle_min_per_pc") or 0) for _, p in items]), 2),
        }
        tags = sorted(common)
        out.append({
            "key": f"{family}|{ot}", "family": family, "op_type": ot, "op_label": _LABEL.get(ot, ot),
            "support": quotes, "threshold": THRESHOLD,
            "status": "ready" if len(quotes) >= THRESHOLD else "emerging",
            "tags": [{"tag": t, "label": tag_label(t)} for t in tags],
            "template": template,
            "observations": [{"quote_id": q["quote_id"], "operation": p.get("label"),
                              "workcenter": p.get("workcenter"), "setup_min": p.get("setup_min"),
                              "cycle_min_per_pc": p.get("cycle_min_per_pc")} for q, p in items],
            "backtest": backtest(family, tags, ot, archive),
            "previously_revoked": ({k: revoked[(family, ot)][k] for k in
                                    ("id", "revoked_by", "revoked_at", "revoke_reason")}
                                   if (family, ot) in revoked else None),
        })
    return out


def backtest_candidate(key: str, tags: list[str]) -> dict:
    """Backtest a candidate with the conditions the approver has ticked, so a
    widened scope is checked against the archive before it is approved."""
    cand = next((c for c in candidates() if c["key"] == key), None)
    if not cand:
        raise KeyError(key)
    allowed = {t["tag"] for t in cand["tags"]}
    return backtest(cand["family"], [t for t in tags if t in allowed], cand["op_type"])


def approve(key: str, tags: list[str], template: dict, approved_by: str) -> str:
    cand = next((c for c in candidates() if c["key"] == key), None)
    if not cand:
        raise KeyError(key)
    if cand["status"] != "ready":
        raise LookupError(f"needs {THRESHOLD} supporting quotes, has {len(cand['support'])}")
    # Conditions are AND-ed. The candidate offers exactly those every supporting
    # quote shares — the narrowest scope the evidence covers. The approver may
    # drop conditions (a wider rule, on their judgement) but cannot add any.
    allowed = {t["tag"] for t in cand["tags"]}
    scope = [t for t in tags if t in allowed]
    tpl = dict(cand["template"])
    for k, v in (template or {}).items():
        if k in ("setup_min", "cycle_min_per_pc"):
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{k} must be a number")
            if v < 0:
                raise ValueError(f"{k} must not be negative")
            tpl[k] = v
        elif k in ("operation", "workcenter"):
            v = str(v).strip()
            if k == "operation" and not v:
                raise ValueError("operation text must not be empty")
            tpl[k] = v
    return store.add_rule(cand["family"], cand["op_type"], scope, tpl, cand["support"], approved_by)


def describe_rules() -> list[dict]:
    archive = _archive()
    all_events = [e for q in archive for e in q["events"]]
    out = []
    for r in store.rules():
        applied = sorted({q["quote_id"] for q in archive if any(o.get("_rule") == r["id"] for o in q["rule_ops"])})
        overridden = sorted({e["quote_id"] for e in all_events
                             if e["type"] == "remove_line" and (e["payload"] or {}).get("rule_id") == r["id"]})
        out.append({**r, "op_label": _LABEL.get(r["op_type"], r["op_type"]),
                    "tags": [{"tag": t, "label": tag_label(t)} for t in r["tags"]],
                    "applied_on": applied, "overridden_on": overridden,
                    "backtest": backtest(r["family"], r["tags"], r["op_type"], archive)})
    return out


# ------------------------------------------------------------------ apply --

def apply(card: dict, routing: dict) -> dict:
    """Apply active rules to a routing draft, in place. Deterministic code:
    an op is inserted at its canonical position unless the draft already
    contains one of that type. Every outcome is reported, including no-ops."""
    ops = routing.get("routing") or []
    report = []
    for r in store.rules("active"):
        if not _matches(r, card):
            continue
        present = has_type(ops, r["op_type"])
        if present:
            report.append({"rule_id": r["id"], "result": "already_present", "op": present.get("op")})
            continue
        order = _ORDER.get(r["op_type"], 999)
        idx = 0
        for i, o in enumerate(ops):
            if _ORDER.get(primary_type(o), 999) <= order:
                idx = i + 1
        prev_no = int(ops[idx - 1]["op"]) if idx else 0
        next_no = int(ops[idx]["op"]) if idx < len(ops) else prev_no + 10
        op_no = prev_no + max(1, (next_no - prev_no) // 2)
        while any(int(o["op"]) == op_no for o in ops):
            op_no += 1
        t = r["template"]
        n = len(r["support"])
        ops.insert(idx, {
            "op": op_no, "operation": t["operation"], "workcenter": t.get("workcenter", ""),
            "setup_min": t.get("setup_min", 0), "cycle_min_per_pc": t.get("cycle_min_per_pc", 0),
            "basis": f"Rule {r['id']} — approved by {r['approved_by']} on {r['approved_at'][:10]}, "
                     f"derived from engineer corrections on {n} quote{'s' if n != 1 else ''} "
                     f"({', '.join(r['support'])})",
            "confidence": "rule", "_rule": r["id"], "_op_type": r["op_type"],
        })
        report.append({"rule_id": r["id"], "result": "added", "op": op_no})
    routing["routing"] = ops
    routing["rules_report"] = report
    return routing
