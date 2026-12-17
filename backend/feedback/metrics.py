"""Pilot scoreboard — computed from the archive, never pre-filled.

The measures follow the question "how do we know it helped?": time saved net
of the engineer's own checking time, how much of the draft the engineer still
had to change, what the draft was missing, whether the model's confidence
means anything, and — once actuals come back — how far the estimate was off.

Touch time is the engineer's *active* review time (the tab visible, the stage
on screen), including rework after going back to an approved stage. Model wait
time is reported separately; it is elapsed time, not engineer time.
"""

import re
from collections import defaultdict

from . import rules, store

COST_KEYS = ("material", "machining", "heat_treatment", "grinding", "overhead")


def _min(ms) -> float:
    return round((ms or 0) / 60000, 2)


def _rate(a, b):
    return round(a / b, 3) if b else None


def estimate_for(final_quote: dict, qty: int | None) -> dict | None:
    scen = (final_quote or {}).get("scenarios") or []
    if not scen:
        return None
    s = min(scen, key=lambda x: abs((x.get("qty") or 0) - (qty or scen[0].get("qty") or 0)))
    return {"qty": s.get("qty"), "unit_cost_eur": s.get("unit_cost_eur"),
            "breakdown": s.get("cost_breakdown_eur") or {}}


def cost_error(estimate: dict | None, actual: dict | None) -> dict | None:
    if not estimate or not actual:
        return None
    act_total = sum(float(actual.get(k) or 0) for k in COST_KEYS)
    if act_total <= 0:
        return None
    est_total = float(estimate.get("unit_cost_eur") or 0)
    by = {}
    for k in COST_KEYS:
        a, e = float(actual.get(k) or 0), float((estimate.get("breakdown") or {}).get(k) or 0)
        by[k] = {"estimate": e, "actual": a, "error_pct": round((e - a) / a * 100, 1) if a else None}
    return {"estimate_total": round(est_total, 2), "actual_total": round(act_total, 2),
            "error_pct": round((est_total - act_total) / act_total * 100, 1), "by_element": by}


def scoreboard() -> dict:
    quotes = store.list_quotes()
    runs = defaultdict(dict)
    for r in store.stage_runs():
        runs[r["quote_id"]][r["stage"]] = r
    evs = defaultdict(list)
    for e in store.events():
        evs[e["quote_id"]].append(e)
    outs = store.outcomes()

    rows, calib = [], defaultdict(lambda: {"n": 0, "changed": 0})
    recurring, bias = defaultdict(lambda: {"n": 0, "quotes": set()}), defaultdict(list)
    for q in quotes:
        st, ev = runs.get(q["id"], {}), evs.get(q["id"], [])
        counted = q["status"] == "released"   # every aggregate below is over released quotes only
        card = (st.get("drawing") or {}).get("final_output") or {}
        stages, touch, rework, wait, shown, edited = {}, 0, 0, 0, 0, 0
        for name in store.STAGES:
            r = st.get(name)
            if not r:
                continue
            stages[name] = {
                "review_min": _min(r["review_ms"]), "rework_min": _min(r["rework_ms"]),
                "ai_wait_s": round((r["ai_wait_ms"] or 0) / 1000, 1),
                "shown": r["shown_fields"], "edited": r["edited_fields"],
                "edit_rate": _rate(r["edited_fields"], r["shown_fields"]),
                "approvals": r["approvals"],
            }
            touch += r["review_ms"] or 0
            rework += r["rework_ms"] or 0
            wait += r["ai_wait_ms"] or 0
            shown += r["shown_fields"] or 0
            edited += r["edited_fields"] or 0
            for c in (r["confidence"] or []) if counted else []:
                lv = c.get("level")
                if lv in ("high", "medium", "low"):
                    calib[lv]["n"] += 1
                    calib[lv]["changed"] += 1 if c.get("changed") else 0
        count = lambda t, **kw: sum(1 for e in ev if e["type"] == t and all((e["payload"] or {}).get(k) == v for k, v in kw.items()))
        for e in ev if counted else []:
            p = e["payload"] or {}
            if e["type"] == "edit":
                key = "edit · " + re.sub(r"\.\d+(?=\.|$)", ".*", p.get("path", ""))
                recurring[key]["n"] += 1; recurring[key]["quotes"].add(q["id"])
                m = re.search(r"routing\.routing\.\d+\.(cycle_min_per_pc|setup_min)$", p.get("path", ""))
                if m and p.get("label"):
                    try:
                        a, b = float(p["from"]), float(p["to"])
                        if a > 0:
                            bias[(rules.primary_type({"operation": p["label"]}), m.group(1))].append((b - a) / a * 100)
                    except (TypeError, ValueError):
                        pass
            elif e["type"] == "add_line":
                key = f"added · {'routing op' if p.get('kind') == 'rt' else 'BOM line'} · {p.get('op_type') or p.get('label') or '?'}"
                recurring[key]["n"] += 1; recurring[key]["quotes"].add(q["id"])
            elif e["type"] == "remove_line":
                key = f"removed · {'routing op' if p.get('kind') == 'rt' else 'BOM line'} · " + (
                    rules.primary_type({"operation": p.get("label")}) if p.get("kind") == "rt" else (p.get("label") or "?"))
                recurring[key]["n"] += 1; recurring[key]["quotes"].add(q["id"])
            elif e["type"] == "exclude_ref":
                key = f"excluded reference · {p.get('part_no')}"
                recurring[key]["n"] += 1; recurring[key]["quotes"].add(q["id"])

        released = q["status"] == "released"
        base = q.get("baseline_min")
        out = outs.get(q["id"])
        err = cost_error(out.get("estimate"), out.get("actual")) if out and out.get("outcome") == "won" else None
        rt_ai = ((st.get("bom_routing") or {}).get("ai_output") or {}).get("routing") or {}
        rows.append({
            "id": q["id"], "rfq_id": q["rfq_id"], "drawing_no": card.get("drawing_no"),
            "part_name": card.get("part_name"), "reviewer": q["reviewer"],
            "backend": q["backend"], "model": q["model"], "status": q["status"],
            "created_at": q["created_at"], "released_at": q["released_at"],
            "stages": stages, "stages_approved": [s for s in store.STAGES if s in st],
            "touch_min": _min(touch), "rework_min": _min(rework), "ai_wait_min": _min(wait),
            "baseline_min": base, "baseline_source": q.get("baseline_source"),
            "net_saving_min": round(base - _min(touch), 2) if released and base is not None else None,
            "shown": shown, "edited": edited, "edit_rate": _rate(edited, shown),
            "added_lines": count("add_line"), "removed_lines": count("remove_line"),
            "excluded_refs": count("exclude_ref"), "notes_applied": count("note_applied"),
            "notes_overridden": count("note_override"),
            "rules_applied": sum(1 for x in rt_ai.get("rules_report") or [] if x.get("result") == "added"),
            "rule_ops_removed": sum(1 for e in ev if e["type"] == "remove_line" and (e["payload"] or {}).get("rule_id")),
            "gate_blocks": count("gate_block"),
            "estimate": estimate_for((st.get("quote") or {}).get("final_output"), (out or {}).get("qty")),
            "outcome": out, "cost_error": err,
        })

    rel = [r for r in rows if r["status"] == "released"]
    errs = [r["cost_error"] for r in rel if r["cost_error"]]
    by_el = {}
    for k in COST_KEYS:
        vals = [abs(e["by_element"][k]["error_pct"]) for e in errs if e["by_element"][k]["error_pct"] is not None]
        by_el[k] = round(sum(vals) / len(vals), 1) if vals else None
    full = [r for r in rel if set(r["stages_approved"]) >= set(store.STAGES)]
    with_base = [r for r in rel if r["net_saving_min"] is not None]
    return {
        "quotes": rows,
        "summary": {
            "released": len(rel), "open": len(rows) - len(rel),
            "touch_min_total": round(sum(r["touch_min"] for r in rel), 2),
            # net saving is only defined where a baseline was entered: same subset for all three
            "baseline_n": len(with_base),
            "touch_min_with_baseline": round(sum(r["touch_min"] for r in with_base), 2) if with_base else None,
            "baseline_min_total": round(sum(r["baseline_min"] for r in with_base), 2) if with_base else None,
            "net_saving_min_total": round(sum(r["net_saving_min"] for r in with_base), 2) if with_base else None,
            "edit_rate": _rate(sum(r["edited"] for r in rel), sum(r["shown"] for r in rel)),
            "added_lines": sum(r["added_lines"] for r in rel),
            "mape_pct": round(sum(abs(e["error_pct"]) for e in errs) / len(errs), 1) if errs else None,
            "mape_n": len(errs), "mape_by_element": by_el,
        },
        "calibration": {lv: {**calib[lv], "rate": _rate(calib[lv]["changed"], calib[lv]["n"])}
                        for lv in ("high", "medium", "low")},
        "recurring": sorted(
            [{"what": k, "n": v["n"], "quotes": sorted(v["quotes"])} for k, v in recurring.items()
             if len(v["quotes"]) >= 2], key=lambda x: -len(x["quotes"]))[:12],
        "time_bias": [{"op_type": k[0], "field": k[1], "n": len(v), "mean_pct": round(sum(v) / len(v), 1)}
                      for k, v in sorted(bias.items()) if len(v) >= 2],
        "control": {
            "released_without_full_signoff": len(rel) - len(full),
            "release_refused": sum(1 for q in rows for e in evs.get(q["id"], []) if e["type"] == "release_refused"),
        },
        "provenance": {
            "reviewers": sorted({r["reviewer"] for r in rel if r["reviewer"]}),
            "backends": sorted({f"{r['backend']} · {r['model']}" for r in rel}),
            "baseline_sources": sorted({r["baseline_source"] for r in rel if r["baseline_source"]}),
            "history_data": "synthetic (hand-built part history, see README)",
        },
    }
