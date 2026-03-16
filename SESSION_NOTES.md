# Session Notes — 2025-02-18

> Read this at the start of a new Claude Code session to restore context.

---

## What We Decided

### Stack
- **Language**: Python 3.11+
- **LLM API**: Claude API (Haiku for extraction, Sonnet for reasoning)
- **Pricing note**: GPT-4o-mini is cheaper (~$0.15/1M in), Haiku is ~$1/1M in — use GPT-4o-mini for high-volume extraction if budget is a concern. Claude Sonnet for reasoning tasks where quality matters.
- **Storage**: SQLite for jobs/gigs, Markdown for plans/reports
- **No RAG / No vector DB** until 50+ documents accumulated
- **Profile + Policy Pack** pattern: pass PROFILE.md + DECISION_POLICY.md into LLM context each run

### Repo Strategy
- Monorepo: `life-os/` for all personal tools
- Separate repo (later): Company Brain / Drift Monitor tool (portfolio piece, not built yet)
- Drift Monitor **writeup** delivered today as `docs/drift-monitor/` — staff-level portfolio artifact

### Build Sequence
```
Phase 0  → Scaffold + credentials + profile docs       ← DONE (scaffold)
Phase 1  → Daily Planner
Phase 2  → Job Engine
Phase 3  → Gig Engine
Phase 4  → Company Brain / Drift Monitor (separate repo)
```

### Review Cadence
- Job search policy review: every 2 weeks
- Goal/market review: monthly
- Reason: market shifts, role availability, comp expectations can change fast

---

## What Is NOT Done Yet (needs to happen before Phase 1)

### 1. Profile docs — USER must fill in
- `profile/PROFILE.md` — skeleton exists, all TODO
- `profile/DECISION_POLICY.md` — skeleton exists, all TODO
- `profile/GOALS.md` — skeleton exists, all TODO

Key things to fill in:
- Current/recent title and experience summary
- Salary floor and target
- Target role bands
- Technical strengths and gaps
- Personal constraints (location, timeline, employment type)

### 2. Notion structure — USER needs to describe
- Personal to-do database (what properties does it have?)
- Family to-do database (what properties?)
- Morning routine page structure
- Need to create "who I am" pages in Notion (can mirror PROFILE.md)

### 3. Credentials — USER needs to set up
- [ ] Google Cloud project + Gmail API + Calendar API credentials
- [ ] Notion integration token + database IDs
- [ ] Claude API key (Anthropic console)
- Copy `.env.example` to `.env` and fill in

### 4. Old AI project
- Lives on another computer (not yet in workspace)
- May have useful connector/architecture ideas
- DO NOT block Phase 0/1 on this — bring it in when convenient
- Then do a quick 15-min review for reusable patterns

---

## Context: What This System Does

### Daily Planner (Phase 1)
- Pulls: Notion tasks (personal + family), Google Calendar events, Gmail priority inbox
- Outputs: `daily-plans/YYYY-MM-DD.md` + `.json`
- Morning command: `python -m apps.daily_planner`

### Job Engine (Phase 2)
- Pulls: Gmail (LinkedIn alerts + recruiter emails)
- Scores: against DECISION_POLICY.md rules
- Labels: APPLY / SELECTIVE / SKIP with audit trail (why)
- Dedupes: SQLite
- Outputs: `job-reports/YYYY-MM-DD.md` + `.csv`
- Drift-lite: weekly summary of whether recommendations are drifting from target bands

### Gig Engine (Phase 3)
- Reuses ~80% of job engine infrastructure
- Different scoring rubric
- Different sources (Upwork, etc.)

### Company Brain / Drift Monitor (Phase 4 — separate repo)
- Large portfolio piece
- Detects misalignment between org intent (specs, policies) and execution (code, tickets, outputs)
- Spec is already written: `docs/drift-monitor/`

---

## Key Design Decisions (don't re-debate these)

| Decision | Choice | Reason |
|----------|--------|--------|
| Profile storage | Repo markdown | Versioned, diffable, fast |
| LLM memory | No RAG | Too early; policy-first is simpler and works |
| DB for jobs | SQLite | Zero setup, persistent, queryable |
| Run mode | Local first | Hosted later if cron scheduling is needed |
| Language | Python | User wants to learn it more |
| Drift monitor | Writeup only (today) | Code build is Phase 4 / separate repo |

---

## What to Do Next (pick up here)

1. **USER**: Fill in `profile/PROFILE.md`, `DECISION_POLICY.md`, `GOALS.md`
2. **USER**: Describe Notion workspace structure (task DB properties, morning routine page)
3. **USER**: Set up Google Cloud project and get API credentials
4. **USER**: Get Notion API token and database IDs
5. **CLAUDE**: Once credentials exist → scaffold Phase 1 daily planner
