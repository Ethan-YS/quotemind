"""QuoteMind API — five pipeline stages, each behind a human-in-the-loop gate.

Each stage is a separate endpoint on purpose: the frontend passes the
*human-reviewed* (possibly edited) output of stage N into stage N+1, so the
edit-then-continue loop is enforced by the API shape itself, not by UI
goodwill. See docs/solution-design.md §3.4.
"""

import json
import uuid
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from feedback import rules, store
from feedback.api import router as feedback_router
from pipeline import bom_agent, drawing_agent, process_agent, quote_agent, retrieval
from pipeline.llm import DEFAULT_RFQ, backend, backend_label, demo_ready
from pipeline.vocab import FAMILIES

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
UPLOADS = Path(__file__).resolve().parent / "data" / "uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)
UPLOAD_EXTS = {".png", ".jpg", ".jpeg"}
UPLOAD_MAX_BYTES = 10 * 1024 * 1024

app = FastAPI(title="QuoteMind", version="0.2.0")
app.include_router(feedback_router, prefix="/api")


def _rfqs() -> list[dict]:
    reg = SAMPLES / "rfqs.json"
    if reg.exists():
        return json.loads(reg.read_text())
    return [{"id": DEFAULT_RFQ, "rfq_file": "rfq_email.txt", "drawing_png": "GS-4032_RevB.png",
             "drawing_svg": "GS-4032_RevB.svg", "drawing_no": "GS-4032", "revision": "B",
             "customer": "Nordwind Antriebstechnik GmbH", "title": "Gear shaft, NW-350 conveyor drive"}]


def _rfq(rfq_id: str | None) -> dict:
    items = _rfqs()
    if not rfq_id:
        return items[0]
    for r in items:
        if r["id"] == rfq_id:
            return r
    raise HTTPException(404, f"unknown rfq_id '{rfq_id}'")


class DrawingIn(BaseModel):
    rfq_text: str
    upload_id: str | None = None  # id returned by /api/upload; None = bundled sample
    rfq_id: str | None = None     # which bundled sample (also selects the demo snapshot)


class RetrieveIn(BaseModel):
    card: dict


class BomIn(BaseModel):
    card: dict
    matches: dict
    rfq_id: str | None = None


class ProcessIn(BaseModel):
    card: dict
    bom: dict
    matches: dict
    rfq_id: str | None = None


class QuoteIn(BaseModel):
    rfq_text: str
    card: dict
    bom: dict
    routing: dict
    matches: dict
    rfq_id: str | None = None


@app.get("/api/status")
def status():
    b = backend()
    return {"mode": "demo" if b == "demo" else "live", "backend": b, "model": backend_label(),
            "today": date.today().isoformat()}


@app.get("/api/vocab")
def vocab():
    """The two controlled vocabularies the UI offers to the engineer."""
    return {"families": [{"key": k, "label": v} for k, v in FAMILIES.items()],
            "op_types": rules.catalogue()}


@app.get("/api/rfqs")
def rfqs():
    """Bundled sample RFQs. `demo_ready` = a real-model snapshot exists for replay."""
    return [{**r, "demo_ready": demo_ready(r["id"])} for r in _rfqs()]


@app.get("/api/sample")
def sample(rfq_id: str | None = None):
    r = _rfq(rfq_id)
    return {
        **r,
        "rfq_text": (SAMPLES / r["rfq_file"]).read_text(),
        "drawing_url": f"/samples/{r['drawing_png']}",
        "drawing_svg_url": f"/samples/{r['drawing_svg']}",
        "demo_ready": demo_ready(r["id"]),
    }


@app.post("/api/upload")
async def upload(file: UploadFile):
    """Accept a customer drawing for live-mode analysis (demo mode replays the sample)."""
    ext = Path(file.filename or "").suffix.lower()
    if ext not in UPLOAD_EXTS:
        raise HTTPException(400, f"unsupported file type '{ext}' — use PNG or JPG")
    data = await file.read()
    if len(data) > UPLOAD_MAX_BYTES:
        raise HTTPException(400, "file exceeds 10 MB limit")
    upload_id = f"{uuid.uuid4().hex}{ext}"
    (UPLOADS / upload_id).write_bytes(data)
    return {"upload_id": upload_id, "url": f"/uploads/{upload_id}"}


def _resolve_drawing(upload_id: str | None, rfq_id: str | None = None) -> Path:
    if not upload_id:
        return SAMPLES / _rfq(rfq_id)["drawing_png"]
    # basename-only lookup inside the uploads dir — no client-controlled paths
    path = UPLOADS / Path(upload_id).name
    if not path.is_file():
        raise HTTPException(404, "unknown upload_id")
    return path


@app.post("/api/stage/drawing")
def stage_drawing(body: DrawingIn):
    return drawing_agent.run(body.rfq_text, str(_resolve_drawing(body.upload_id, body.rfq_id)),
                             cache_key=body.rfq_id)


@app.post("/api/stage/retrieve")
def stage_retrieve(body: RetrieveIn):
    # Feedback loops A and C enter here: standing notes from earlier quotes and
    # finished jobs added back from post-calculation.
    return retrieval.find_similar(body.card, notes=store.notes(active_only=True),
                                  extra_parts=store.library_parts())


@app.post("/api/stage/bom")
def stage_bom(body: BomIn):
    return bom_agent.run(body.card, body.matches, cache_key=body.rfq_id)


@app.post("/api/stage/process")
def stage_process(body: ProcessIn):
    routing = process_agent.run(body.card, body.bom, body.matches, cache_key=body.rfq_id)
    # Feedback loop B: approved rules are applied to the draft as plain code,
    # after the model, and every rule-added operation carries its rule id.
    return rules.apply(body.card, routing)


@app.post("/api/stage/quote")
def stage_quote(body: QuoteIn):
    return quote_agent.run(body.rfq_text, body.card, body.bom, body.routing, body.matches,
                           cache_key=body.rfq_id)


app.mount("/samples", StaticFiles(directory=SAMPLES), name="samples")
app.mount("/uploads", StaticFiles(directory=UPLOADS), name="uploads")
app.mount("/", StaticFiles(directory=ROOT / "frontend", html=True), name="frontend")
