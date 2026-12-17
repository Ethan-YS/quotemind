"""Persistent store for engineer feedback — SQLite, one file, no server.

Before this module the "engineer decisions" lived only in the browser tab:
reload and they were gone, and the next RFQ never saw them. Everything the
feedback loops need is kept here:

  quotes         one row per RFQ taken through the workbench
  stage_runs     per stage: the AI draft as received, the engineer's final
                 version, active review time, edit counts   (= one eval case)
  events         every engineer decision, typed (edit / exclude_ref / add_line …)
  ref_notes      loop A — standing notes on reference parts
  rules          loop B — approved routing rules (candidates are derived, not stored)
  outcomes       loop C — won/lost and post-calculation actuals
  library_parts  loop C — finished jobs added back as reference parts

Nothing here changes model weights or prompts. See docs/solution-design.md §3.4.
"""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
STAGES = ("intake", "drawing", "retrieve", "bom_routing", "quote")

SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
  id TEXT PRIMARY KEY, rfq_id TEXT, reviewer TEXT, backend TEXT, model TEXT,
  created_at TEXT, released_at TEXT, status TEXT DEFAULT 'open',
  baseline_min REAL, baseline_source TEXT
);
CREATE TABLE IF NOT EXISTS stage_runs (
  quote_id TEXT, stage TEXT, ai_output TEXT, final_output TEXT,
  review_ms INTEGER DEFAULT 0, rework_ms INTEGER DEFAULT 0, ai_wait_ms INTEGER DEFAULT 0,
  shown_fields INTEGER DEFAULT 0, edited_fields INTEGER DEFAULT 0,
  confidence TEXT, approved_at TEXT, approvals INTEGER DEFAULT 0,
  PRIMARY KEY (quote_id, stage)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, quote_id TEXT, stage TEXT, type TEXT,
  payload TEXT, at TEXT
);
CREATE TABLE IF NOT EXISTS ref_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, part_no TEXT, reason TEXT,
  valid_until TEXT, author TEXT, quote_id TEXT, created_at TEXT,
  status TEXT DEFAULT 'active', retired_at TEXT, retired_by TEXT
);
CREATE TABLE IF NOT EXISTS rules (
  id TEXT PRIMARY KEY, family TEXT, op_type TEXT, tags TEXT, template TEXT,
  support TEXT, status TEXT DEFAULT 'active', approved_by TEXT, approved_at TEXT,
  revoked_by TEXT, revoked_at TEXT, revoke_reason TEXT
);
CREATE TABLE IF NOT EXISTS outcomes (
  quote_id TEXT PRIMARY KEY, outcome TEXT, qty INTEGER, actual TEXT,
  estimate TEXT, recorded_by TEXT, recorded_at TEXT, library_part_no TEXT
);
CREATE TABLE IF NOT EXISTS library_parts (
  part_no TEXT PRIMARY KEY, data TEXT, quote_id TEXT, created_at TEXT
);
"""


def db_path() -> Path:
    return Path(os.getenv("QUOTEMIND_DB") or DATA_DIR / "quotemind.db")


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


@contextmanager
def connect():
    con = sqlite3.connect(db_path())
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    try:
        yield con
        con.commit()
    finally:
        con.close()


def _j(v):
    return json.dumps(v, ensure_ascii=False) if v is not None else None


def _row(r) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in ("ai_output", "final_output", "confidence", "payload", "tags", "template",
              "support", "actual", "estimate", "data"):
        if k in d and isinstance(d[k], str):
            d[k] = json.loads(d[k])
    return d


# ------------------------------------------------------------------ quotes --

def create_quote(rfq_id: str, reviewer: str, backend: str, model: str) -> str:
    with connect() as con:
        n = con.execute("SELECT COUNT(*) FROM quotes").fetchone()[0]
        qid = f"Q-{n + 1:04d}"
        con.execute(
            "INSERT INTO quotes (id, rfq_id, reviewer, backend, model, created_at) VALUES (?,?,?,?,?,?)",
            (qid, rfq_id, reviewer, backend, model, now()),
        )
    return qid


def get_quote(qid: str) -> dict | None:
    with connect() as con:
        return _row(con.execute("SELECT * FROM quotes WHERE id=?", (qid,)).fetchone())


def list_quotes() -> list[dict]:
    with connect() as con:
        return [_row(r) for r in con.execute("SELECT * FROM quotes ORDER BY id")]


def save_stage(qid: str, stage: str, body: dict) -> None:
    """Upsert one approved stage and replace its decision events.

    Re-approving a stage after going back overwrites the earlier record, so the
    archive always holds the version that was actually released downstream.
    """
    with connect() as con:
        prev = con.execute(
            "SELECT approvals FROM stage_runs WHERE quote_id=? AND stage=?", (qid, stage)
        ).fetchone()
        approvals = (prev["approvals"] if prev else 0) + 1
        con.execute("DELETE FROM stage_runs WHERE quote_id=? AND stage=?", (qid, stage))
        con.execute(
            "INSERT INTO stage_runs (quote_id, stage, ai_output, final_output, review_ms, rework_ms,"
            " ai_wait_ms, shown_fields, edited_fields, confidence, approved_at, approvals)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (qid, stage, _j(body.get("ai_output")), _j(body.get("final_output")),
             int(body.get("review_ms") or 0), int(body.get("rework_ms") or 0),
             int(body.get("ai_wait_ms") or 0), int(body.get("shown_fields") or 0),
             int(body.get("edited_fields") or 0), _j(body.get("confidence") or []),
             now(), approvals),
        )
        # gate_block / release_refused events accumulate (each one is a real
        # refusal); the rest are the current decision set of this stage and are
        # replaced wholesale.
        con.execute(
            "DELETE FROM events WHERE quote_id=? AND stage=?"
            " AND type NOT IN ('gate_block', 'release_refused')", (qid, stage)
        )
        for ev in body.get("decisions") or []:
            ev = dict(ev)
            etype = ev.pop("type", "unknown")
            con.execute(
                "INSERT INTO events (quote_id, stage, type, payload, at) VALUES (?,?,?,?,?)",
                (qid, stage, etype, _j(ev), now()),
            )


def add_event(qid: str, stage: str, etype: str, payload: dict) -> None:
    with connect() as con:
        con.execute(
            "INSERT INTO events (quote_id, stage, type, payload, at) VALUES (?,?,?,?,?)",
            (qid, stage, etype, _j(payload), now()),
        )


def stage_runs(qid: str | None = None) -> list[dict]:
    with connect() as con:
        if qid:
            rows = con.execute("SELECT * FROM stage_runs WHERE quote_id=?", (qid,))
        else:
            rows = con.execute("SELECT * FROM stage_runs ORDER BY quote_id")
        return [_row(r) for r in rows]


def events(qid: str | None = None, etype: str | None = None) -> list[dict]:
    q, args = "SELECT * FROM events WHERE 1=1", []
    if qid:
        q += " AND quote_id=?"; args.append(qid)
    if etype:
        q += " AND type=?"; args.append(etype)
    with connect() as con:
        return [_row(r) for r in con.execute(q + " ORDER BY id", args)]


def release_quote(qid: str, baseline_min: float | None, baseline_source: str | None) -> list[str]:
    """Release only if every stage carries an engineer approval. Returns the
    list of missing stages (empty = released). The check lives on the server
    so the control metric cannot be satisfied by the UI alone."""
    with connect() as con:
        have = {r["stage"] for r in con.execute(
            "SELECT stage FROM stage_runs WHERE quote_id=? AND approved_at IS NOT NULL", (qid,))}
        missing = [s for s in STAGES if s not in have]
        if missing:
            con.execute(
                "INSERT INTO events (quote_id, stage, type, payload, at) VALUES (?,?,?,?,?)",
                (qid, "quote", "release_refused", _j({"missing": missing}), now()),
            )
            return missing
        con.execute(
            "UPDATE quotes SET status='released', released_at=?, baseline_min=?, baseline_source=? WHERE id=?",
            (now(), baseline_min, baseline_source, qid),
        )
    return []


# ------------------------------------------------------- loop A: ref notes --

def sync_notes(qid: str, author: str, standing: list[dict]) -> None:
    """Standing notes written by this quote's OP 30 review (replace on re-approval)."""
    with connect() as con:
        con.execute("DELETE FROM ref_notes WHERE quote_id=? AND status='active'", (qid,))
        for n in standing:
            con.execute(
                "INSERT INTO ref_notes (part_no, reason, valid_until, author, quote_id, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (n["part_no"], n["reason"], n.get("valid_until") or None, author, qid, now()),
            )


def notes(active_only: bool = False) -> list[dict]:
    q = "SELECT * FROM ref_notes"
    if active_only:
        q += " WHERE status='active'"
    with connect() as con:
        return [_row(r) for r in con.execute(q + " ORDER BY id")]


def retire_note(note_id: int, by: str) -> bool:
    with connect() as con:
        cur = con.execute(
            "UPDATE ref_notes SET status='retired', retired_at=?, retired_by=? WHERE id=? AND status='active'",
            (now(), by, note_id),
        )
        return cur.rowcount > 0


# ----------------------------------------------------------- loop B: rules --

def rules(status: str | None = None) -> list[dict]:
    q, args = "SELECT * FROM rules", []
    if status:
        q += " WHERE status=?"; args.append(status)
    with connect() as con:
        return [_row(r) for r in con.execute(q + " ORDER BY id", args)]


def add_rule(family: str, op_type: str, tags: list[str], template: dict,
             support: list[str], approved_by: str) -> str:
    with connect() as con:
        n = con.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
        rid = f"R-{n + 1:03d}"
        con.execute(
            "INSERT INTO rules (id, family, op_type, tags, template, support, approved_by, approved_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (rid, family, op_type, _j(sorted(tags)), _j(template), _j(support), approved_by, now()),
        )
    return rid


def revoke_rule(rid: str, by: str, reason: str) -> bool:
    with connect() as con:
        cur = con.execute(
            "UPDATE rules SET status='revoked', revoked_by=?, revoked_at=?, revoke_reason=?"
            " WHERE id=? AND status='active'", (by, now(), reason, rid),
        )
        return cur.rowcount > 0


# -------------------------------------------------------- loop C: outcomes --

def save_outcome(qid: str, outcome: str, qty: int | None, actual: dict | None,
                 estimate: dict | None, by: str, library_part_no: str | None) -> None:
    with connect() as con:
        con.execute("DELETE FROM outcomes WHERE quote_id=?", (qid,))
        con.execute(
            "INSERT INTO outcomes (quote_id, outcome, qty, actual, estimate, recorded_by, recorded_at,"
            " library_part_no) VALUES (?,?,?,?,?,?,?,?)",
            (qid, outcome, qty, _j(actual), _j(estimate), by, now(), library_part_no),
        )


def outcomes() -> dict[str, dict]:
    with connect() as con:
        return {r["quote_id"]: _row(r) for r in con.execute("SELECT * FROM outcomes")}


def save_library_part(part: dict, qid: str) -> None:
    with connect() as con:
        con.execute("DELETE FROM library_parts WHERE part_no=?", (part["part_no"],))
        con.execute(
            "INSERT INTO library_parts (part_no, data, quote_id, created_at) VALUES (?,?,?,?)",
            (part["part_no"], _j(part), qid, now()),
        )


def remove_library_part(qid: str) -> None:
    with connect() as con:
        con.execute("DELETE FROM library_parts WHERE quote_id=?", (qid,))


def library_parts() -> list[dict]:
    with connect() as con:
        return [json.loads(r["data"]) for r in con.execute("SELECT data FROM library_parts ORDER BY created_at")]
