# QuoteMind — a quoting agent that learns from corrections, and asks first

> Working prototype on synthetic data; PrecisionMotion GmbH and its customers are fictional · [MIT licence](LICENSE)
> Design notes: [docs/solution-design.md](docs/solution-design.md)
> 中文版：[README.zh.md](README.zh.md)

**Correct it twice and it asks: "should I always do this?" Say yes and it becomes a rule, with your name on it, that you can revoke at any time.** No model training, no prompt edits.

QuoteMind drafts quotations for machined parts. One decision, taken end to end: **what do we quote for this RFQ, and against which past jobs?** Customer RFQ + engineering drawing → part feature card → comparable-part retrieval → BOM draft → routing draft → cost breakdown + quotation letter. Every stage is a human-in-the-loop gate: the next stage only runs on what the engineer has reviewed — including their corrections.

**The engineer's feedback comes back.** A correction that lives in a browser tab is gone on reload. QuoteMind keeps it and closes three loops, none of which touches model weights or prompts:

| Loop | The engineer does this once | What the next RFQ sees |
|---|---|---|
| **A · Standing notes** | Excludes a reference part, states why, marks it as applying to future quotes | The part comes back carrying the note — who, when, which quote — and is held back by default. Never silently dropped; one click re-includes it, and the override is counted against the note |
| **B · Rules from recurring corrections** | Adds the same type of operation by hand on two quotes | A rule candidate appears with its evidence and a backtest against the archive. A named person approves it and decides its conditions. From then on the operation is added to every matching draft by plain code, labelled with the rule id; it can be revoked — after which only new corrections can bring it back — and an engineer striking it counts against the rule |
| **C · Post-calculation** (Nachkalkulation) | Records won/lost and, for won jobs, the actual cost per element | Estimate error by cost element; the finished job joins the part history and is retrieved as a reference with real cost, not quoted cost |

And one place to read whether any of it helps — the **pilot scoreboard** (`/feedback.html`): net time saved after the engineer's own review time is subtracted, how much of each draft the engineer still had to change, what the draft was missing, whether the model's confidence labels mean anything, estimate error once actuals exist, and a control item that must stay at zero (quotes released without a sign-off on every stage). Every figure shows its n. **Nothing on the board is pre-filled**: it reports what happened on this machine, so on first run it is empty. With a handful of quotes over synthetic part history it demonstrates the measuring instrument, not a proven effect — the board says so itself.

Three minutes, three RFQs: run `2026-0847`, exclude a reference with a standing note and add an operation the draft missed; run `2026-0861`, watch the note come back, add the same operation again; approve the rule candidate on the scoreboard page; run `2026-0873` and find the operation already in the draft, labelled with its rule. Then record the first job's actual cost.

## Use the pattern in your own agent

The idea does not need this codebase. Paste this into the instructions you give Claude, Codex or any other agent that keeps notes between sessions:

```text
When I correct your work, save the correction together with the reason.
When I make the same correction a second time, ask me: "Should I always do this?"
Only if I say yes, write it down as a rule: when it applies, who approved it, and when.
Tell me whenever a rule was used. If I revoke one, stop using it.
```

Why the second time: one correction may be a one-off; two of the same kind are worth a question.

## Quick start

```bash
cd backend
pip install -r requirements.txt
uvicorn app:app --port 8000
# open http://localhost:8000
```

**No API key or model configuration required.** Once the dependencies are installed and the server is running, with no backend configured the app enters **demo mode** and replays a real-model snapshot for each of the three bundled RFQs, so a reviewer can walk the whole flow — including the feedback loops across consecutive RFQs — with zero setup. The scoreboard is at `/feedback.html`; engineer feedback is stored in `backend/data/quotemind.db` (created on first use, not in the repo — delete the file to start over). `python scripts/check_feedback.py` self-checks the loops on a throwaway database.

**Live backends (any one of three):**

| Backend | How to enable | Notes |
|---|---|---|
| Gemini API | `export GEMINI_API_KEY=...` | Defaults to `gemini-2.5-pro`; override with `QUOTEMIND_MODEL` |
| Claude CLI | `QUOTEMIND_BACKEND=claude-cli` | Shells out to a locally authenticated Claude Code (`claude -p`, headless) — **no API key ever touches this codebase**; `QUOTEMIND_CLAUDE_MODEL` pins the model |
| Codex CLI | `QUOTEMIND_BACKEND=codex-cli` | Same idea via `codex exec` (with `-i` for drawing vision); model set by `QUOTEMIND_CODEX_MODEL` |

Regenerate the demo cache: `QUOTEMIND_BACKEND=claude-cli QUOTEMIND_CLAUDE_MODEL=claude-sonnet-5-5 python scripts/regen_demo_cache.py [rfq id]` — one snapshot per sample RFQ, all four stages schema-validated (including the two controlled vocabularies) before anything is written; a failed run leaves that RFQ's existing cache intact.

## Architecture decisions (and why)

1. **One endpoint per stage, rather than one call that runs the whole chain.** The frontend passes the *human-reviewed* (possibly edited) output of stage N into stage N+1, so human-in-the-loop is enforced by the shape of the API and not by UI goodwill. This is the precondition for a manufacturer trusting AI at all: the judgement stays with the engineer.

2. **Comparable-part retrieval deliberately does not use an LLM.** Engineering similarity is constraint satisfaction plus proximity, and structured feature matching is the channel of hybrid retrieval that most needs to be right first: deterministic, explainable (every match carries its reasons), and runnable offline. A production system layers dense/sparse semantic channels on top (see solution design §3.3).

3. **An explicit "geometry twin" exclusion list.** Retrieval surfaces parts that are geometrically near-identical but of a different material class (a titanium prototype shaft, for instance): usable as a routing reference, useless for cost. This is the classic estimating trap, and the system turns it into an explicit output instead of silently getting it right or silently getting it wrong.

4. **The engineer can overrule retrieval — the hardest edge of HITL.** The algorithm knows whether features match; it does not know that "that batch had a furnace problem" or "we quoted that one below cost to win the account". Those live only in people's heads. So every match can be excluded, **with a mandatory stated reason**; excluded references never reach cost calibration in OP 40, and the reason is archived with the quotation (the "Engineer decisions" panel on OP 50). This step is not about editing numbers — it is about **overruling the evidence base the AI reasoned from**. Retrieval is precisely where domain knowledge beats the algorithm.

5. **The feature card is rule-checked, not merely eyeballed.** Material grades must be self-consistent within the card: change the material field and forget the line in "critical requirements", and the system names the contradictory entry and **blocks release**. But it does not pretend to be sure — a legitimate difference (a mating part, a coating, a supplier note) can be released by the engineer confirming it is deliberate, and that confirmation joins the decision archive. The "rule validation" node in the architecture diagram has an implementation behind it.

6. **OP 40 lets the engineer change the plan, not just its numbers.** BOM lines and operations can be added or removed (strike what the AI over-specified, add what it missed; removed lines never reach costing), and totals recalculate as you edit, so the consequence of a change is visible immediately. **Low-confidence operations must be signed off individually before release** — solution design §3.4 states "low confidence → mandatory human intervention", and this is its implementation rather than its promise. Every addition, removal and sign-off enters the "Engineer decisions" archive on OP 50.

7. **OP 50 is a commercial decision, not a read-only summary.** Margin and unit price are **linked in both directions** (edit either and the other follows; unit cost is carried over from OP 40 and stays read-only) — a shop needs both cost-plus quoting and target-price-backwards quoting. Tooling, lead time, assumptions and risks are all editable and extendable. **A disagreement between the quotation letter and the cost sheet hard-blocks sign-off** and offers one-click sync: a quotation whose letter says €98.69 while the cost sheet says €90.56 must never leave the company.

8. **Every AI output carries its basis and its confidence — and both are now checked rather than trusted.** Which historical part a BOM line was derived from, which line the cycle times were calibrated against, which fields need human confirmation — traceability ahead of fluency. Every engineer correction is recorded and counted (the approval bar shows "N values corrected" live) and flows into the next stage — the seed of a production system's "human corrections feed the evaluation set".

   *Basis*: in OP 20 the drawing stays on screen next to the feature card; hovering a value zooms the sheet to the callout it came from. A deterministic text match marks each extracted value as found on the drawing, found only in the e-mail, or **not found in either source** — the last group is listed for the engineer before approval. No second model call is involved. *Confidence*: the scoreboard reports, per label, how often the engineer changed the item; if "high" is corrected as often as "low", the label carries no information and the number shows it.

9. **A provider-agnostic model layer.** The pipeline does not know whether it is live or replaying; switching between Gemini, Claude and a self-hosted open model touches one file, `llm.py`. For German customers, "can be switched to an EU region or on-prem deployment" is a precondition for signing, so this abstraction is a first-class concern rather than a nicety.

10. **The demo cache is a snapshot of real model output**, one per sample RFQ, generated by running the actual pipeline through a live backend via `scripts/regen_demo_cache.py` (the bundled snapshots: claude-cli, `claude-sonnet-5-5`; each folder's `meta.json` records backend, model, date and the reference set used). The snapshot is the model's *unaided* draft — no standing notes, no rules, no post-calculation parts — which is what the feedback loops are then measured against. Every cost is anchored to a reference part's actuals (the `basis` field can be checked line by line); these are not hand-written demo numbers.

11. **Feedback changes the system through assets a person approved, not through the model.** Standing notes, approved rules and post-calculation parts are versioned records with an author, a date and an off-switch; each is applied by ordinary code and labelled where it acts. This is the "what we do instead" behind the design document's "no online learning" position (§3.4): customer engineering data never becomes training data by being used, and nothing about the system's behaviour changes without a named approval.

12. **Part family and operation type are controlled vocabularies, and recurring corrections are grouped by them — not by a model's reading of free text.** The first real-model run of the second sample RFQ called the part a `splined_stepped_drive_shaft`; nothing in the history is filed under that, and retrieval scored 25 points low without saying why. So the two values everything downstream keys on are chosen from a list (`pipeline/vocab.py`): by the model (the prompt carries the list and the snapshot is validated against it), by the engineer (the same list in the UI; a card with an unknown family cannot be approved), and by history records (one outside the list is reported). An engineer who adds an operation picks its type from the catalogue — the workcenter-master-data idea — and (part family, operation type) is the key a rule candidate forms on. The approver sees the supporting quotes, the conditions all of them share (dropping one widens the rule, and the backtest is re-run for the conditions chosen), and that backtest: on how many archived quotes the rule would have applied, where the draft already had the operation, where the engineer added it by hand, where they removed one.

13. **Every approved stage is an evaluation case.** Only released quotes count as evidence — for candidates, backtests and the scoreboard alike. The archive keeps the AI draft exactly as received, the engineer's final version, each typed decision and the active review time. Changing a prompt, a model or a rule can be replayed against it before it reaches an engineer. `scripts/check_feedback.py` runs the three loops and the release control on a throwaway database with no browser and no model call.

14. **What the search could not use is reported, not hidden.** History records without an actual cost, with a cost older than three years, from a lost quote (an estimate, never produced), or filed outside the controlled vocabulary by another plant are flagged where they appear, kept out of the cost basis, and summarised in a data-quality box. The sample history contains one of each on purpose.

15. **The release control lives on the server.** A quote is released only if every stage carries an engineer approval in the archive; a refused release is recorded. Gates that block an approval (contradictory material, unconfirmed low-confidence operation, letter/cost-sheet mismatch) are counted too, so "the gates exist" is a number.

## Sample input / output

Three RFQs for the same part family from three customers, so that feedback given on one can be seen acting on the next. Figures are from the bundled real-model snapshots and will differ on a live run.

| RFQ | Input | Model draft (before any engineer feedback) |
|---|---|---|
| `2026-0847` | [rfq_email.txt](samples/rfq_email.txt) + [GS-4032 Rev. B](samples/GS-4032_RevB.svg) — gear shaft, 42CrMo4 +QT, 250 + 500 pcs/yr | 9 features, 8 review flags · best reference PM-SH-1998 at 99.4 · 7 BOM lines · 16 operations, 9 rated low-confidence · €81.82 / €79.91, 8 weeks, €5,500 tooling flagged as a placeholder |
| `2026-0861` | [rfq_2026-0861.txt](samples/rfq_2026-0861.txt) + [DS-2290 Rev. A](samples/DS-2290_RevA.svg) — drive shaft, 150 + 600 pcs/yr | 8 features, 7 flags · best match PM-SH-2466 at 98.2, **which has no actual cost on record** and is kept out of the cost basis · 11 BOM lines · 16 operations, 11 low-confidence · €109.33 / €104.19 |
| `2026-0873` | [rfq_2026-0873.txt](samples/rfq_2026-0873.txt) + [PS-3105 Rev. C](samples/PS-3105_RevC.svg) — pinion shaft, 400 + 1000 pcs/yr; the e-mail says "approx. 55 HRC", the drawing 54–58 HRC | 9 features, 8 flags (the hardness mismatch is the first) · best reference PM-SH-2350 at 98.8 · 7 BOM lines · 16 operations, 5 low-confidence · €80.74 / €79.78, 9 weeks |

Two things the model did unprompted and the gates are built for: on all three drawings it noticed that the runout frame points at the hub seat while the e-mail ties the tolerance to the bearing seats, and raised it as a review flag; and it rated between 5 and 11 of 16 operations as weakly grounded, each of which the engineer must confirm or strike before release. One thing it did not do on any of the three: plan a crack test after induction hardening — the kind of plant practice that is in no reference routing, and a natural first rule.

## What's real vs what's replayed

| Component | Demo mode | Live mode (any backend) |
|---|---|---|
| Comparable-part retrieval + geometry-twin exclusion | ✅ Runs for real (deterministic code, never replayed) | ✅ Runs for real |
| The four LLM stages (drawing / BOM / routing / quotation) | Replays the cache (which is itself a snapshot of a real live run) | ✅ Real model calls |
| HITL data flow (reviewed JSON passed into the next stage) | ✅ Genuinely passed on, but a replayed answer does not recompute from it | ✅ Corrections genuinely change downstream results |
| Feedback store, standing notes, rule candidates / approval / application, post-calculation, scoreboard | ✅ Real — SQLite on disk (`backend/data/quotemind.db`, not in the repo), plain code, no model | ✅ Real |
| Review time, edit counts, gate blocks on the scoreboard | ✅ Measured from your own session; never pre-filled | ✅ Measured |
| Effect of a rule-added operation on the quoted cost | Shown in the routing; the replayed quotation does not re-cost it | ✅ Costed by the quotation stage |
| Part history (16 records) and cost rates | Hand-built demonstration data in both modes | Hand-built demonstration data |
| Production models and systems | — | See solution design §3.2 (swappable models, EU region / on-prem) |

## Repository layout

```
backend/
  app.py                  # FastAPI — five stage endpoints + feedback API + static files
  feedback/
    store.py              # SQLite archive: quotes, stage runs (AI draft + final), decisions, notes, rules, outcomes
    rules.py              # loop B: operation catalogue, candidates, backtest, approval, deterministic application
    metrics.py            # pilot scoreboard, computed from the archive
    api.py                # /api/quotes, /api/rules, /api/notes, /api/scoreboard …
  pipeline/
    llm.py                # model abstraction (gemini / claude-cli / codex-cli / demo cache)
    drawing_agent.py      # ① drawing understanding → feature card
    retrieval.py          # ② comparable-part retrieval (structured matching, no LLM)
    bom_agent.py          # ③ BOM draft
    process_agent.py      # ④ routing draft
    quote_agent.py        # ⑤ cost roll-up + quotation letter
  data/
    parts_db.json         # 16 historical parts with cost and routing actuals (3 deliberately flawed)
    demo_cache/<rfq id>/  # one real-model snapshot per sample RFQ, replayed in demo mode
  scripts/regen_demo_cache.py  # run the real pipeline on a live backend, validate, then write the cache
  scripts/check_feedback.py    # self-check of the three loops and the release control
frontend/
  index.html              # review workbench (English UI, switchable to Chinese)
  feedback.html           # feedback loops & pilot scoreboard
samples/                  # three sample RFQs + engineering drawings (rfqs.json is the registry)
docs/solution-design.md   # full Part 1–5 solution design
```

## Known boundaries (the prototype's honest list)

- Drawing understanding handles a single-view drawing only; multi-page PDFs, assembly drawings and scanned hand sketches are production engineering work
- In demo mode, editing a blue value genuinely travels into the next stage's request, but the replayed LLM answer does not recompute from it — **the interface says so explicitly on those three stages**. Retrieval is deterministic and always computes for real, so corrections show up immediately in scores and cost-transferability
- OP 10 supports uploading your own drawing (PNG/JPG) and editing the RFQ text directly; this requires a live backend, and demo mode locks to the bundled sample and states why
- An undo stack, a change-history panel and field-level schema validation are production work; the prototype only reverts invalid input on numeric fields
- The 16-part library is hand-built demonstration data; a production system syncs it from PLM/ERP and applies hybrid retrieval
- **The scoreboard measures this prototype on synthetic history with whoever sat in front of it.** Small n, one reviewer, a manual baseline that is an estimate unless you time it: it shows how the effect would be measured in a pilot, not that there is one
- Rules cover one kind of correction so far — an operation the draft was missing. Recurring removals and time-estimate bias are reported on the scoreboard but not yet turned into candidates
- Locating a value on the drawing works on the vector sample drawings (text elements); for an uploaded raster drawing the check falls back to the RFQ text only
- The reviewer name and the rule approver are self-declared — there is no role check behind "a named person approves"
- Cost rates and assumptions are hard-coded in the prompts; a production system reads them from ERP master data
- No authentication, no concurrency control — this is a prototype, not a product
