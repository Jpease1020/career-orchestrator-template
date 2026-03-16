# Production AI Decision Guide

A reusable, production-grade checklist for designing AI-enabled applications with senior/staff-level rigor.

---

## 0. Definitions

- **System**: product feature or internal tool that uses LLMs, retrieval, tools, or agents.
- **Decision**: the user/business outcome the system changes.
- **Policy**: explicit rules the system must follow (safety, compliance, business constraints).
- **Drift**: divergence between intent (policy/spec/goals) and reality (tickets/code/output/KPIs).

---

## 1. Problem Framing (do not skip)

### 1.1 Decision + workflow placement
- What exact decision is this system helping make?
- Where does it sit in the workflow (before/after a human step)?
- What does "success" look like in user terms?

### 1.2 Stakes and failure severity
Classify the decision:
- Low-stakes (annoying failures) vs high-stakes (financial/legal/health/security)
- Define unacceptable failure modes upfront.

### 1.3 Non-goals
Explicitly list what the system will NOT do.

---

## 2. Data and Access

### 2.1 Data sources inventory
For each source:
- Type: doc, DB, tickets, messages, web
- Ownership: who controls it
- Freshness: expected update frequency
- Ground-truth: is it authoritative or advisory

### 2.2 Permissions model (minimum viable)
- Who can query which sources?
- PII classification and redaction needs
- Data retention / deletion policy
- "Least privilege" principle for tools

### 2.3 Data quality risks
- Missingness
- Conflicts between sources
- Staleness
- Ambiguous terminology

---

## 3. System Design Choices

### 3.1 Pick the simplest viable pattern
- **LLM-only** (no retrieval/tools): best for transformation/summarization
- **RAG**: best for answering from known corpora with citations
- **Tool-calling**: best for actions and factual lookups
- **Agentic workflow**: only if multi-step planning is truly required

### 3.2 Architecture skeleton (recommended baseline)
1. Ingress (request)
2. Context assembly (policy + user + data)
3. LLM call (structured output)
4. Tool execution (optional, permissioned)
5. Post-processing (validation)
6. Persistence (audit + artifacts)
7. Observability (logs/metrics)

### 3.3 Cost/latency budgets
Set explicit budgets:
- p95 latency target
- max tokens per request
- per-request cost ceiling
- caching strategy (prompt/data)

---

## 4. Reliability and Determinism

### 4.1 Structured outputs
- Require JSON schema for all critical decisions.
- Validate and retry with a repair pass if invalid.

### 4.2 Idempotency
- Tool calls must be idempotent or have idempotency keys.
- Retries must not duplicate actions.

### 4.3 Fallback behavior
- If retrieval fails: degrade gracefully (explain limitation)
- If tool fails: propose next best step
- If uncertainty high: ask clarifying question or escalate

---

## 5. Evaluation (the difference between demo and product)

### 5.1 Golden set
- Collect 25–200 representative cases.
- Include edge cases and "known hard" examples.

### 5.2 Metrics (pick 3–6, not 20)
- Task success rate
- Grounding/citation correctness (if RAG)
- Safety/policy compliance rate
- Human acceptance rate (thumbs up/down)
- Latency p95, cost per task

### 5.3 Regression testing
- Every prompt/tool/policy change runs against golden set.
- Track deltas and block deploy on regressions.

---

## 6. Safety, Security, and Governance

### 6.1 Threat model (minimum)
- Prompt injection (malicious content in retrieved docs)
- Data exfiltration via model output
- Unauthorized tool use
- Over-permissioned connectors/tokens

### 6.2 Controls
- Input sanitization + retrieval filtering
- Tool permission tiers (read vs write)
- Human approval for destructive actions
- Audit log for every decision + tool invocation
- Rate limiting and anomaly detection

### 6.3 Policy enforcement patterns
- **Pre-check**: refuse or constrain
- **Post-check**: validate output against policy
- **Escalate**: route to human when policy conflict

---

## 7. Operations (how it survives reality)

### 7.1 Observability
Log:
- inputs (hashed/sampled when sensitive)
- retrieval results (doc IDs)
- model version + prompt version
- tool calls + outcomes

Metrics:
- quality drift proxy (acceptance rate)
- latency, cost, error rates
- policy violation counts

### 7.2 Incident response
- Severity levels
- Rollback strategy (prompt/policy/model)
- "Kill switch" for tool writes

---

## 8. Productization

### 8.1 UX for uncertainty
- Show confidence/limits
- Provide citations where relevant
- Clear "what I used" transparency
- "Ask a human" pathway

### 8.2 Rollout
- Beta cohort
- Feature flags
- Gradual expansion
- Monitoring gates

---

## 9. Drift Monitoring (meta-layer)

### 9.1 What can drift
- **Intent drift**: goals/policy changed but system didn't
- **Implementation drift**: code diverged from spec/policy
- **Output drift**: model behavior shifts with updates/prompt changes
- **Data drift**: source meaning/freshness changes
- **Metric drift**: KPI movement suggests hidden failures

### 9.2 Drift loop
```
Detect → Classify → Propose remediation → Approve → Deploy → Re-evaluate
```

---

## Appendix: Quick Decision Checklist

Before shipping any AI feature, verify:

- [ ] Problem framed with explicit non-goals
- [ ] Simplest viable pattern chosen (not over-architected)
- [ ] Structured output with schema + validation
- [ ] Cost/latency budget set
- [ ] Golden evaluation set exists (even 25 cases)
- [ ] Audit log implemented
- [ ] Fallback behavior defined
- [ ] Threat model reviewed
- [ ] Rollout plan documented
