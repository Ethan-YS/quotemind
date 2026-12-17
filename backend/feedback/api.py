"""HTTP surface of the feedback loops (mounted under /api by app.py)."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from pipeline.llm import backend, backend_label

from . import metrics, rules, store

router = APIRouter()


class QuoteIn(BaseModel):
    rfq_id: str
    reviewer: str = "engineer"


class StageIn(BaseModel):
    stage: str
    reviewer: str | None = None
    ai_output: dict | None = None
    final_output: dict | None = None
    review_ms: int = 0
    rework_ms: int = 0
    ai_wait_ms: int = 0
    shown_fields: int = 0
    edited_fields: int = 0
    decisions: list[dict] = []
    confidence: list[dict] = []


class GateIn(BaseModel):
    stage: str
    gate: str
    detail: str | None = None


class ReleaseIn(BaseModel):
    baseline_min: float | None = None
    baseline_source: str | None = None   # "estimate" | "measured"


class ApproveIn(BaseModel):
    key: str
    tags: list[str] = []
    template: dict = {}
    approved_by: str


class BacktestIn(BaseModel):
    key: str
    tags: list[str] = []


class RevokeIn(BaseModel):
    by: str
    reason: str


class RetireIn(BaseModel):
    by: str


class OutcomeIn(BaseModel):
    outcome: str                    # "won" | "lost"
    qty: int | None = None
    actual: dict[str, float] | None = None   # post-calculation, EUR per piece by cost element
    recorded_by: str = "engineer"
    add_to_library: bool = False


def _need_quote(qid: str) -> dict:
    q = store.get_quote(qid)
    if not q:
        raise HTTPException(404, "unknown quote")
    return q


@router.post("/quotes")
def create_quote(body: QuoteIn):
    b = backend()
    return {"quote_id": store.create_quote(body.rfq_id, body.reviewer.strip() or "engineer", b, backend_label())}


@router.post("/quotes/{qid}/stage")
def save_stage(qid: str, body: StageIn):
    q = _need_quote(qid)
    if body.stage not in store.STAGES:
        raise HTTPException(400, f"unknown stage '{body.stage}'")
    if q["status"] == "released":
        raise HTTPException(409, "quote already released — the archive is read-only")
    store.save_stage(qid, body.stage, body.model_dump())
    if body.stage == "retrieve":
        standing = [d for d in body.decisions if d.get("type") == "exclude_ref" and d.get("scope") == "standing"]
        store.sync_notes(qid, body.reviewer or q["reviewer"], standing)
    return {"ok": True}


@router.post("/quotes/{qid}/gate")
def gate_block(qid: str, body: GateIn):
    """A gate refused an approval. Counted, so 'the gates exist' is a number."""
    _need_quote(qid)
    store.add_event(qid, body.stage, "gate_block", {"gate": body.gate, "detail": body.detail})
    return {"ok": True}


@router.post("/quotes/{qid}/release")
def release(qid: str, body: ReleaseIn):
    _need_quote(qid)
    missing = store.release_quote(qid, body.baseline_min, body.baseline_source)
    if missing:
        raise HTTPException(409, f"not released — no engineer approval on: {', '.join(missing)}")
    return {"ok": True, "quote_id": qid}


@router.get("/quotes/{qid}")
def quote_detail(qid: str):
    q = _need_quote(qid)
    return {**q, "stages": store.stage_runs(qid), "events": store.events(qid)}


@router.post("/quotes/{qid}/outcome")
def record_outcome(qid: str, body: OutcomeIn):
    q = _need_quote(qid)
    if q["status"] != "released":
        raise HTTPException(409, "outcome can only be recorded for a released quote")
    if body.outcome not in ("won", "lost"):
        raise HTTPException(400, "outcome must be 'won' or 'lost'")
    runs = {r["stage"]: r for r in store.stage_runs(qid)}
    final_quote = runs["quote"]["final_output"]
    estimate = metrics.estimate_for(final_quote, body.qty)
    actual = None
    if body.outcome == "won" and body.actual:
        missing = [k for k in metrics.COST_KEYS if k not in body.actual]
        if missing:
            raise HTTPException(400, f"actual cost is missing: {', '.join(missing)} (enter 0 if an element does not apply)")
        actual = {k: float(body.actual[k]) for k in metrics.COST_KEYS}
        if min(actual.values()) < 0 or sum(actual.values()) <= 0:
            raise HTTPException(400, "actual cost must be non-negative per element and greater than zero in total")
    store.remove_library_part(qid)
    part_no = None
    if body.add_to_library and actual:
        part = _library_part(qid, runs, actual, body.qty or (estimate or {}).get("qty"))
        store.save_library_part(part, qid)
        part_no = part["part_no"]
    store.save_outcome(qid, body.outcome, body.qty, actual, estimate, body.recorded_by, part_no)
    # The outcomes table holds the current entry; the event log keeps every entry made.
    store.add_event(qid, "quote", "outcome_recorded", {"outcome": body.outcome, "qty": body.qty,
                                                       "actual": actual, "by": body.recorded_by})
    return {"ok": True, "cost_error": metrics.cost_error(estimate, actual), "library_part_no": part_no}


def _library_part(qid: str, runs: dict, actual: dict, qty: int | None) -> dict:
    """A finished job becomes a reference part: the next similar RFQ is
    calibrated against what this one really cost, not what was quoted."""
    card = runs["drawing"]["final_output"] or {}
    routing = (runs["bom_routing"]["final_output"] or {}).get("routing") or {}
    specs = card.get("features") or []

    def find(*words):
        for f in specs:
            text = f"{f.get('feature', '')} {f.get('spec', '')}".lower()
            if all(w in text for w in words):
                return f.get("spec")
        return None

    hard = find("induction") or find("harden")
    total = round(sum(actual.values()), 2)
    return {
        "part_no": f"PM-{card.get('drawing_no', qid)}",
        "name": (card.get("part_name") or "").capitalize(),
        "family": card.get("part_type"), "material": card.get("material"),
        "features": {
            "max_dia_mm": card.get("max_dia_mm"), "length_mm": card.get("length_mm"),
            "bearing_seats": find("bearing seat"), "spline": find("spline"),
            "keyway": find("keyway"), "thread": find("thread"),
            "hardening": hard,
            "grinding": bool(find("ground") or find("grind")),
        },
        "plant": (routing.get("recommended_plant") or {}).get("plant", "—"),
        "qty_produced_total": qty or 0,
        "last_order": {"year": int(store.now()[:4]), "qty": qty or 0, "unit_cost_eur": total},
        "cost_breakdown_eur": actual,
        "routing_summary": [o.get("operation", "")[:60] for o in routing.get("routing") or []],
        "quote_outcome": "won",
        "notes": f"Added from post-calculation of quote {qid}.",
        "source": {"kind": "post_calculation", "quote_id": qid},
    }


@router.get("/scoreboard")
def scoreboard():
    return metrics.scoreboard()


@router.get("/op-types")
def op_types():
    return rules.catalogue()


@router.get("/rules")
def list_rules():
    return {"threshold": rules.THRESHOLD, "candidates": rules.candidates(), "rules": rules.describe_rules()}


@router.post("/rules/approve")
def approve_rule(body: ApproveIn):
    if not body.approved_by.strip():
        raise HTTPException(400, "a rule needs a named approver")
    try:
        rid = rules.approve(body.key, body.tags, body.template, body.approved_by.strip())
    except KeyError:
        raise HTTPException(404, "unknown candidate")
    except LookupError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "rule_id": rid}


@router.post("/rules/backtest")
def backtest_rule(body: BacktestIn):
    try:
        return rules.backtest_candidate(body.key, body.tags)
    except KeyError:
        raise HTTPException(404, "unknown candidate")


@router.post("/rules/{rid}/revoke")
def revoke_rule(rid: str, body: RevokeIn):
    if not body.reason.strip():
        raise HTTPException(400, "revoking a rule needs a reason")
    if not store.revoke_rule(rid, body.by.strip() or "engineer", body.reason.strip()):
        raise HTTPException(404, "no active rule with that id")
    return {"ok": True}


@router.get("/notes")
def list_notes():
    evs = store.events()
    out = []
    for n in store.notes():
        applied = sorted({e["quote_id"] for e in evs if e["type"] == "note_applied" and (e["payload"] or {}).get("note_id") == n["id"]})
        overridden = sorted({e["quote_id"] for e in evs if e["type"] == "note_override" and (e["payload"] or {}).get("note_id") == n["id"]})
        out.append({**n, "applied_on": applied, "overridden_on": overridden})
    return out


@router.post("/notes/{note_id}/retire")
def retire_note(note_id: int, body: RetireIn):
    if not store.retire_note(note_id, body.by.strip() or "engineer"):
        raise HTTPException(404, "no active note with that id")
    return {"ok": True}
