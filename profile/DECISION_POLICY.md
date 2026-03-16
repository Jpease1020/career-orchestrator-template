# Decision Policy — Job & Gig Targeting
> Rules the job engine and gig engine use to score and classify opportunities.
> Last updated: 2026-03-04

---

## Job Engine Policy

### Hard Gates (any = auto-SKIP, no LLM call needed)

These are checked by the pre-filter BEFORE any LLM scoring to save tokens:

- **Comp too low**: Salary listed AND max < $150,000 base
  - (If no salary listed: don't skip — flag as "unconfirmed" and score anyway)
- **Contract rate too low**: Hourly listed AND < $80/hr
- **Clearance required**: Post mentions "security clearance", "Top Secret", "TS/SCI"
- **Relocation required**: Post explicitly requires relocation; no remote option mentioned
- **Heavy on-site**: Post requires ≥ 3 days/week in-office (regardless of location)
  - Exception: allow SELECTIVE if comp is clearly exceptional and role is otherwise perfect
- **Heavy travel**: Post mentions > 15% travel required
- **Junior role**: Title contains "Junior", "Associate", or "Entry Level" AND no "Senior" modifier
- **Primary stack mismatch**: Role is primarily Java backend/architect/platform identity, C++, .NET, or embedded systems
  - Note: Java as a secondary or legacy component is NOT a hard gate — treat as a feasibility penalty
  - Note: iOS/Swift/mobile experience is viable (YousicPlay); do NOT hard-gate mobile roles unless "Senior iOS specialist only"
- **Executive title**: Role is VP, SVP, EVP, CTO, COO, CFO, CPO, or Head of Engineering/Product/Design/Data/Platform

### Recruiter & Staffing Flag (soft penalty, not hard gate)
- Staffing firm / agency posting: apply a soft penalty (-5 to -10 pts) but do NOT skip
- If role title says "Full Stack" but description is clearly Java architect identity → label SELECTIVE + note mismatch for recruiter redirect response

### Green Flags (boost score, note in reasoning)

**Strong Signals (+)**
- Production LLM integration (not experimentation) — RAG, agent/tool-calling, LLM APIs in shipped product
- Human-in-the-loop AI workflows
- AI-powered internal tooling or workflow automation
- Architecture ownership and cross-functional system design
- Guardrails, evaluation, reliability, monitoring for AI systems
- Forward Deployed AI / AI Solutions / AI Integration roles
- Clear measurable business impact from AI systems
- Testing culture mentioned (TDD, quality bar, coverage)
- Remote-first explicitly stated
- TypeScript / React / Node mentioned as primary stack

**Soft Positive Signals**
- AI-powered product features
- Platform roles integrating LLM APIs
- Full-stack AI feature ownership
- Application-layer AI engineering
- Product platform roles (checkout, subscriptions, ecommerce) with AI integration opportunity

### Red Flags (reduce score, note in reasoning)

**Soft Penalties (not hard gates)**
- Primary focus on ML model training or fine-tuning
- Distributed training systems (GPU clusters, training pipelines)
- Heavy CUDA / GPU optimization work
- Research publications required or strongly preferred
- PhD-preferred / research-heavy positioning
- Feature store / data pipeline dominated responsibilities
- Role is primarily data engineering (Kafka, Flink, Spark)
- Heavy Java/Spring backend if not clearly secondary to product-layer work

**Other Soft Penalties**
- Agency / staffing firm posting (lower comp, shorter duration)
- Vague or missing technical requirements (may be bait-and-switch)
- Company < 10 employees with no funding signal (risk tolerance low right now)
- Requires deep distributed systems architecture ownership

### Target Role Bands

**W2 Full-Time (primary target):**
- Senior Software Engineer (Product, Platform, or AI-adjacent)
- Staff Software Engineer (if scope aligns — not just prestige title)
- AI Integration Engineer / AI Solutions Engineer
- Senior Full-Stack Engineer (TypeScript + React + Node-heavy)
- Senior/Staff Product Platform Engineer (checkout/subscriptions/ecommerce with AI integration)

**Contract (secondary):**
- Senior Frontend Engineer: $90–$130/hr
- AI Integration / Solutions: $100–$150/hr

### Scoring Rubric (0–100)

| Dimension | Max | Scoring Criteria |
|-----------|-----|-----------------|
| AI Application Depth | 25 | 25 = builds/owns LLM systems in prod (RAG, agents, tool-calling); 18–22 = AI features embedded, significant integration; 10–15 = AI secondary or unclear ownership; 0–5 = buzzword only |
| Workflow / Business Impact | 20 | 20 = AI improves operational workflows, business process automation, HITL systems; 14–18 = AI-powered product features with clear user impact; 8–12 = general platform work, some workflow relevance; 0–5 = pure infra or isolated component |
| Systems Judgment & Ownership | 20 | 20 = architecture ownership, cross-functional design, guardrails + failure modes, production reliability; 14–18 = significant system-level decisions, leading feature areas; 8–12 = IC contributor, limited architectural ownership; 0–5 = narrow implementation tasks only |
| Feasibility / Skill Match | 15 | 15 = full-stack or app-layer AI, React/Node/Python overlap; 10–12 = moderate stack gap but solvable; 5–8 = heavy backend but still plausible; 0–3 = dominated by distributed ML infra, CUDA, large-scale training |
| Company Quality | 10 | 10 = clear engineering culture signals, funded growth-stage or stable product co; 6–8 = legitimate org, moderate clarity; 3–5 = consulting shop or unclear product ownership; 0–2 = low credibility, body shop, or spam recruiter |
| Compensation & Constraints | 10 | 10 = salary clearly ≥$160k, fully remote, no/light travel; 6–8 = salary ≥$150k but near floor; 3–5 = unconfirmed salary (do NOT penalize heavily — score anyway); 0 = below floor (already hard-gated) |

### Decision Labels
- **APPLY** — Score >= 80 AND no hard gates triggered
- **SELECTIVE** — Score 50–74, or minor hard-gate uncertainty (e.g., comp unconfirmed but role strong; or a growth/stretch role worth applying to; or stack mismatch with otherwise strong signals)
- **NEEDS_REVIEW** — Score 40–49, or ambiguous hard gate (unclear if triggered)
- **SKIP** — Score < 40, or any hard gate clearly triggered

### Required Output Fields

The scorer must always return ALL of these:
```json
{
  "label": "APPLY | SELECTIVE | SKIP",
  "score": 0,
  "hard_gates_triggered": ["list any triggered gates, or empty array"],
  "comp_fit": "1-2 sentences",
  "role_fit": "1-2 sentences",
  "tech_fit": "1-2 sentences",
  "risks": ["risk1", "risk2"],
  "best_angles": ["angle1", "angle2"],
  "reasoning": "2-3 sentence summary",
  "cover_bullets": ["bullet1", "bullet2", "bullet3"],
  "resume_customizations": ["suggestion1", "suggestion2"],
  "missing_info_questions": ["question if key info was absent"]
}
```

---

## Gig Engine Policy

> To be defined once job engine is running and generating income pipeline.

### Gig Types Open To
- Freelance frontend development (React/Next.js projects)
- AI integration consulting (Claude/GPT-4 in product workflows)
- Technical advisory / fractional CTO for early-stage startups
- Short-term contract debugging / code quality work

### Rate Floor
- $90/hr minimum (W2 equivalent)
- Project-based: TBD (not quoting below $90/hr effective rate)

### Time Availability
- Evenings + weekends during active job search
- Up to 10–15 hrs/week until full-time role secured

---

## Drift Check (run monthly)
- Are most "APPLY" recommendations actually in target bands?
- Is comp floor still realistic for the market? (Run Levels.fyi check)
- Are new role types emerging? (e.g., "AI Product Engineer" becoming standard)
- Are hard gates causing false positives? (E.g., are good mobile/iOS roles getting incorrectly skipped?)
- Review and update this policy every 2 weeks during active job search
