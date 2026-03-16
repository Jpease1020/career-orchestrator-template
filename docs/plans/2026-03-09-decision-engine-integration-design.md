# Design: Builder / Advisor Decision Engine Integration
> Date: 2026-03-09
> Status: Approved
> Branch: codex/resume-tailor-pipeline (Phase 1 target)

---

## Goal

Wire the existing `services/decision_engine.py` and `services/advisor_service.py` into the live
scoring pipeline, add a golden-dataset eval harness, and produce a clean architecture case study
artifact. The result serves two purposes:

1. **Practical** — jobs start flowing through the real multi-model system (APPLY / SELECTIVE
   decisions backed by both Claude + GPT-4o advisory where warranted).
2. **Portfolio** — a measurable, auditable AI orchestration system that demonstrates multi-model
   routing, bounded autonomy, and evaluation-driven development.

---

## Sequencing

### Phase 1a — Wire-up (Days 1–3)
Get jobs flowing through the real system.

### Phase 1b — Eval Harness (Days 4–10)
Add the "Science" — precision/recall numbers that make the architecture credible.

### Phase 2 — Extract to FastAPI (post-job-search)
Extract `services/` into a standalone `intelligence-orchestrator` Python FastAPI service.
Phase 1 is written clean enough that this is near-copy-paste.

---

## Architecture

```
Job Ingestor
    │
    ▼
Stage 1: Hard Gates (scorer.py — deterministic, unchanged)
    │ pass
    ▼
Stage 2: Builder (Claude Sonnet)
    │ returns BuilderOutput (Pydantic)
    ▼
DecisionEngine.should_escalate()
    │
    ├── No → adjudicate(builder_only) → FinalDecision
    │
    └── Yes → AdvisorService (GPT-4o) → AdvisorReview (Pydantic)
                  │
                  └── adjudicate(builder + advisor) → FinalDecision
                              │
                              ▼
                    log_decision_trace() → data/audit_logs/
                              │
                              ▼
                    ApplyPlanner + Notion Sync (unchanged)
```

---

## Canonical Label Set

One label set used across the entire system — scorer output, Notion CRM, SQLite, reports.

| Label | Meaning |
|-------|---------|
| `APPLY` | High-confidence, pursue immediately |
| `SELECTIVE` | Good fit but needs tailoring or has risks |
| `NEEDS_REVIEW` | Insufficient confidence — human decides |
| `SKIP` | Not worth pursuing |

### Advisor Label Mapping
Advisor returns its own labels; adjudication normalizes them:

| Advisor output | Canonical |
|----------------|-----------|
| `AUTO-APPLY` | `APPLY` |
| `SELECTIVE` | `SELECTIVE` |
| `TAILOR_HEAVILY` | `SELECTIVE` |
| `REJECT` | `SKIP` |
| `HOLD_FOR_HUMAN_REVIEW` | `NEEDS_REVIEW` |

---

## Escalation Logic

GPT-4o advisor fires only when ANY condition is true. Expected rate: 10–20% of scored jobs.

```
fit_score >= 75 AND salary_max >= 180,000   # high-value role
confidence_score < 70                        # builder is uncertain
"title_inflation" in ambiguity_flags         # common false positive
"compensation_mismatch" in ambiguity_flags   # comp risk on otherwise strong role
```

This is a concrete cost-control design decision (talking point in interviews).

---

## Adjudication Rules

| Condition | Final Decision |
|-----------|---------------|
| No escalation | Builder label → canonical |
| Advisor confirms builder | Advisor recommendation |
| Hard requirement mismatch | `SKIP` |
| Major credibility risk | `SELECTIVE` |
| Strong builder/advisor disagreement | `NEEDS_REVIEW` |
| Minor downgrade | `SELECTIVE` |

---

## Pydantic Schemas

Defined in `packages/schemas/` (shared; maps to FastAPI request/response bodies in Phase 2).

### BuilderOutput
```python
class BuilderOutput(BaseModel):
    fit_score: int                    # 0-100
    confidence_score: int             # 0-100
    ambiguity_flags: list[str]        # e.g. ["title_inflation", "vague_stack"]
    matched_requirements: list[str]
    missing_requirements: list[str]
    rationale: str
    proposed_label: str               # APPLY | SELECTIVE | NEEDS_REVIEW | SKIP
    risks: list[str]
    best_angles: list[str]
```

### AdvisorReview
```python
class AdvisorReview(BaseModel):
    recommended_label: str            # canonical label
    critique_summary: str
    disagreement_type: str | None     # NONE | REQUIREMENT_MISMATCH | TITLE_INFLATION | etc.
    risk_notes: list[str]
    suggested_pivots: list[str]
    adjusted_score: int
```

### FinalDecision
```python
class FinalDecision(BaseModel):
    canonical_label: str
    escalated: bool
    builder_label: str
    advisor_label: str | None
    adjudication_reason: str
    policy_version: str
    decision_trace_id: str
    # downstream fields preserved for apply planner
    fit_score: int
    best_angles: list[str]
    risks: list[str]
    reasoning: str
```

---

## Reconciliation Points (existing code vs. this design)

These are places where existing code diverges from the design and must be updated:

1. **`advisor_service.py` schema fields** — currently returns `consensus`/`overrule_rationale`.
   Update prompt + parse to return `recommended_label`/`critique_summary` per `AdvisorReview`.

2. **`BuilderOutput` new fields** — `matched_requirements` and `missing_requirements` are not
   currently produced by the scorer prompt. The builder system prompt must be updated to output them.

3. **Prompt extraction** — builder and advisor system prompts currently live inline in `.py` files.
   Extract to `prompts/builder_prompt.md` and `prompts/advisor_prompt.md`.

4. **`scorer.py` entry point** — replace the final `run_prompt()` call (Stage 2) with
   `DecisionEngine.run(job)`. Hard gates (Stage 1) remain unchanged in `scorer.py`.

5. **`DecisionEngine.run(job)`** — add a single entry-point method that orchestrates the full
   flow. Currently the class has `should_escalate()`, `adjudicate()`, `log_decision_trace()`
   as separate methods but no unified `run()`.

---

## Eval Harness

**Goal:** Prove the advisor layer improves decision quality. Produces numbers for the portfolio.

### Directory: `eval/`
```
eval/
  golden_dataset.jsonl    # 30-50 manually labeled job descriptions
  runner.py               # runs builder-only vs builder+advisor, computes metrics
  results/                # output JSONs with precision/recall/cost per run
```

### Dataset format (`golden_dataset.jsonl`)
```jsonl
{"job_id": "...", "title": "...", "company": "...", "raw": "...", "salary_max": 180000, "human_label": "APPLY", "notes": "Strong AI systems fit"}
{"job_id": "...", "title": "...", "company": "...", "raw": "...", "salary_max": null, "human_label": "SKIP", "notes": "Java-primary, title inflation"}
```

### Runner modes
```
python eval/runner.py --mode builder-only      # baseline
python eval/runner.py --mode builder+advisor   # full system
python eval/runner.py --compare                # side-by-side diff + metrics
```

### Metrics
- **Precision on APPLY** — of jobs labeled APPLY by the system, how many were human-labeled APPLY?
- **Recall on APPLY** — of human-labeled APPLY jobs, how many did the system surface?
- **False positive rate** — APPLY decisions on human-labeled SKIP/SELECTIVE
- **Escalation rate** — % of scored jobs that triggered the advisor
- **Cost per decision** — estimated token cost, builder-only vs builder+advisor

---

## File Structure (Phase 1 target)

```
career-orchestrator/
  ARCHITECTURE.md            # Gemini's canonical architecture doc (add to repo root)
  services/
    decision_engine.py       # update: add run() entry point, use Pydantic schemas
    advisor_service.py       # update: align schema to AdvisorReview Pydantic model
  packages/
    schemas/                 # NEW
      __init__.py
      builder_output.py      # BuilderOutput Pydantic model
      advisor_review.py      # AdvisorReview Pydantic model
      final_decision.py      # FinalDecision Pydantic model
    llm/
      client.py              # unchanged
      prompt_runner.py       # unchanged
  prompts/                   # NEW (extracted from inline strings)
    builder_prompt.md
    advisor_prompt.md
  apps/job_engine/
    scorer.py                # update: Stage 2 now calls DecisionEngine.run()
  eval/                      # NEW
    golden_dataset.jsonl
    runner.py
    results/
  data/
    audit_logs/              # already created by decision_engine.py
  policies/
    decision_policy.yaml     # already exists (Gemini created)
  schemas/
    builder_output.json      # keep for reference; Pydantic models are canonical
    advisor_review.json
```

---

## Portfolio Deliverables (Phase 1b)

1. `ARCHITECTURE.md` at repo root (Gemini's doc, committed)
2. Mermaid system diagram in `ARCHITECTURE.md` (or `docs/SYSTEM_DIAGRAM.md`)
3. `eval/results/` — at least one eval run with real numbers committed
4. README updated to reference the architecture doc and eval results

---

## Phase 2 Preview (post-job-search)

Extract `services/` and `packages/schemas/` into a standalone FastAPI app at
`/Users/justinpease/workspace/intelligence-orchestrator` (Python rewrite).

```
POST /evaluate           # runs full builder+advisor pipeline
POST /evaluate/batch     # batch mode
GET  /traces/{job_id}    # retrieve audit log
GET  /metrics            # eval harness summary
```

`career-orchestrator` becomes a client that calls this service via HTTP.
Resume narrative: "Extracted embedded AI advisory layer into a centralized model-routing service."
