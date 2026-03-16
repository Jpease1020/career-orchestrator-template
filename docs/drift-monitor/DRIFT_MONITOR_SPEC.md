# Drift Monitor Specification

A system that detects misalignment between organizational intent (goals/policies/specs) and execution (tickets/code/outputs/metrics), then drives a remediation loop.

---

## 1. Purpose

- Reduce "truth drift" between what the organization believes is happening and what is actually happening.
- Provide decision-grade alerts, not noise.

---

## 2. Scope (v1)

**Sources:**
- Product spec (Doc)
- Jira tickets
- GitHub PRs/commits
- Slack threads (optional in v1)

**Outputs:**
- Weekly drift report + prioritized drift alerts

**Non-goals:**
- Autonomous code changes
- Full compliance/legal enforcement

---

## 3. Core Entities

| Entity | Description |
|--------|-------------|
| **Intent Artifact** | Goals, policies, specs, requirements |
| **Execution Artifact** | Tickets, commits, PR descriptions, test results |
| **Drift Signal** | Mismatch, omission, contradiction, missing approval, metric anomaly |
| **Remediation** | Update spec, update ticket, revert change, add test, clarify decision owner |

---

## 4. Drift Signal Taxonomy

### 4.1 Spec ↔ Ticket drift
- Ticket missing required acceptance criteria from spec
- Ticket introduces new scope not in spec
- Ticket priority contradicts stated goals

### 4.2 Ticket ↔ Code drift
- PR changes don't map to ticket requirements
- PR includes risky changes without tests
- PR changes "policy-relevant" behavior without approval

### 4.3 Policy ↔ Output drift (AI systems)
- Output violates safety/business policy
- Tool calls exceed permission level
- Missing citations when policy requires grounding

### 4.4 Metric/KPI drift
- Conversion drops, error rates rise, cost per task spikes
- Quality acceptance rate drops post-change

---

## 5. System Design (Reference Architecture)

### 5.1 Ingestion
- Connector pulls artifacts on schedule
- Normalize into common schema:
  - `id`, `type`, `timestamp`, `author`, `text`, `links`, `tags`, `source`

### 5.2 Interpretation
Lightweight classification to route artifacts:
- `spec`, `policy`, `requirement`, `ticket`, `pr`, `chat`, `metric`

### 5.3 Comparison (drift detection)
Compare pairs based on linkage:
- `spec → tickets` (requirements coverage)
- `ticket → PR` (implementation coverage)
- `policy → outputs` (violations)

Mechanisms:
- **Rule-based checks** (deterministic, fast, no LLM cost)
- **LLM-based semantic checks** (structured output, used for nuanced mismatches)

### 5.4 Output

**Drift alerts:**
- Severity (S1–S4)
- Affected artifacts (links)
- Explanation + evidence
- Recommended remediation steps

**Weekly report:**
- Top drift themes
- Repeated failure modes
- "What changed this week"

---

## 6. Evaluation

| Metric | Description |
|--------|-------------|
| Drift alert precision | False positive rate — are alerts real? |
| Drift recall | On seeded test cases — are we catching real drift? |
| Time-to-triage | Does the system reduce how long issues sit undetected? |
| Stakeholder acceptance rate | Do teams act on the alerts? |

---

## 7. Governance and Safety

- **Read-only by default** — system never modifies artifacts without human approval
- **Human approval required** for any write-back suggestions
- **Audit log** for every alert generation:
  - Model version, prompt version, evidence IDs, outputs, reviewer

---

## 8. Implementation Plan (Phased)

### Phase 1: Deterministic drift checks (no LLM)
- Ticket missing acceptance criteria
- PR missing ticket link
- PR touching sensitive paths without tests
- **Value: high. Cost: near zero.**

### Phase 2: Semantic drift checks (LLM)
- Spec vs ticket scope mismatch (are we building the right thing?)
- Ticket vs PR mismatch (are we building it right?)
- Policy vs output validation

### Phase 3: Feedback loop
- Allow users to mark alerts as valid/invalid
- Use signal to improve rules and prompts
- Track "drift velocity" over time

---

## 9. Future Extensions

- **Slack integration**: detect architectural decisions made in chat that never made it to a doc
- **Meeting notes connector**: cross-reference decisions made in meetings vs what gets built
- **KPI correlation**: tie drift signals to business metric movements
- **Multi-repo support**: detect cross-team drift in platform/shared infrastructure

---

## Design Philosophy

> "The goal is not to catch every drift signal. The goal is to make the most important misalignments impossible to ignore."

This system prioritizes:
1. **Signal quality over volume** — fewer, higher-confidence alerts
2. **Explainability** — every alert shows its evidence
3. **Actionability** — every alert suggests a next step
4. **Auditability** — every decision the system makes is logged
