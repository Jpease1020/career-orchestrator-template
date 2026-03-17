"""
scorer.py — score job records against PROFILE.md + DECISION_POLICY.yaml.

Two-stage matching:
  Stage 1 (rules): Hard-gate pre-filter — no LLM call if obviously SKIP
  Stage 2+ (LLM + multi-model): DecisionEngine (builder → optional advisor → adjudication)

Returns APPLY / SELECTIVE / SKIP / NEEDS_REVIEW with score, confidence, and ambiguity flags.
"""

from __future__ import annotations

import re
import yaml
from typing import TYPE_CHECKING

from packages.common.config import config
from packages.common.logger import get_logger

# Use the new import path (load_profile / load_decision_policy live in config)
from packages.common.config import load_profile
from packages.llm.prompt_runner import run_prompt

if TYPE_CHECKING:
    from apps.job_engine.run_stats import RunStats

log = get_logger(__name__)

# ── Hard-gate keywords (Stage 1 — rule-based, no LLM) ───────────────────────

_CLEARANCE_PATTERNS = re.compile(
    r"\b(security clearance|top secret|ts/sci|secret clearance|clearance required)\b",
    re.IGNORECASE,
)
_JUNIOR_TITLES = re.compile(
    r"\b(junior|associate engineer|entry[- ]level)\b",
    re.IGNORECASE,
)
_SENIOR_MODIFIER = re.compile(r"\b(senior|staff|principal|lead|sr\.?)\b", re.IGNORECASE)
_STACK_MISMATCH = re.compile(
    r"\b(java spring|spring boot|c\+\+|\.net core|asp\.net|android native|ios native|swift developer|kotlin developer|embedded systems)\b",
    re.IGNORECASE,
)
_HEAVY_TRAVEL = re.compile(
    r"\b(1[6-9]|[2-9]\d|100)\s*%\s*travel\b"        # "25% travel"
    r"|\btravel\b[^.]{0,40}\b(1[6-9]|[2-9]\d|100)\s*%",  # "travel up to 25%"
    re.IGNORECASE,
)
_EXEC_TITLE = re.compile(
    r"\bVP\b|\bSVP\b|\bEVP\b|Vice\s+President"
    r"|Head\s+of\s+(Engineering|Product|Design|Data|Platform|Infrastructure|Technology|AI|ML|People|Talent)"
    r"|\bCTO\b|\bCOO\b|\bCFO\b|\bCPO\b|\bCMO\b|\bCISO\b"
    r"|Chief\s+\w+\s+Officer"
    r"|General\s+Manager",
    re.IGNORECASE,
)
_RESEARCH_TRAINING_TITLE = re.compile(
    r"\b(research scientist|ML research|deep learning research"
    r"|computer vision engineer|CV engineer"
    r"|GPU infrastructure|training engineer"
    r"|distributed training|model training engineer)\b",
    re.IGNORECASE,
)
_HARD_NEGATIVE_DESCRIPTION = re.compile(
    r"\b(PhD required|PhD preferred|publications required"
    r"|CUDA programming|GPU cluster management"
    r"|model training pipelines?|distributed training"
    r"|feature engineering.{0,20}primary)\b",
    re.IGNORECASE,
)

# Strong AI/LLM signal in job title
_AI_SIGNAL_IN_TITLE = re.compile(
    r"\b("
    r"AI|AI/ML|ML|machine[\s\-]learning|LLM|RAG|agentic|agents?"
    r"|forward[\s\-]deployed|applied[\s\-]AI|generative[\s\-]AI|gen[\s\-]AI"
    r"|AI[\s\-](solutions?|platform|product|integration|workflow|automation|architect|engineer)"
    r")\b",
    re.IGNORECASE,
)

SALARY_HARD_FLOOR = config.policy.get("global_thresholds", {}).get("salary_floor", 120_000)

def _check_hard_gates(job: dict) -> dict | None:
    """Stage 1: Heuristic checks."""
    raw_text = job.get("raw", "").strip()
    if len(raw_text) < 300:
        title = job.get("title", "")
        if _AI_SIGNAL_IN_TITLE.search(title):
            return {
                "label": "NEEDS_REVIEW",
                "fit_score": 0,
                "confidence_score": 100,
                "hard_gates_triggered": ["description_missing"],
                "ambiguity_flags": [],
                "reasoning": "Stub description but AI signal in title — manual check required.",
            }
        else:
            return {
                "label": "SKIP",
                "fit_score": 0,
                "confidence_score": 100,
                "hard_gates_triggered": ["description_missing"],
                "ambiguity_flags": [],
                "reasoning": "Auto-SKIP: stub posting, no AI signal.",
            }

    text = f"{job.get('title', '')} {raw_text}"
    triggered = []
    if _CLEARANCE_PATTERNS.search(text): triggered.append("clearance_required")
    if _JUNIOR_TITLES.search(job.get("title", "")) and not _SENIOR_MODIFIER.search(job.get("title", "")):
        triggered.append("junior_role")
    if _STACK_MISMATCH.search(text): triggered.append("primary_stack_mismatch")
    if _HEAVY_TRAVEL.search(text): triggered.append("heavy_travel")
    if _EXEC_TITLE.search(job.get("title", "")): triggered.append("exec_title")
    if _RESEARCH_TRAINING_TITLE.search(job.get("title", "")): triggered.append("research_training_role")
    if _HARD_NEGATIVE_DESCRIPTION.search(text): triggered.append("research_training_description")

    salary_max = job.get("salary_max")
    if salary_max and salary_max < SALARY_HARD_FLOOR:
        triggered.append("comp_too_low")

    if triggered:
        return {
            "label": "SKIP",
            "fit_score": 0,
            "confidence_score": 100,
            "ambiguity_flags": [],
            "hard_gates_triggered": triggered,
            "reasoning": f"Auto-SKIP: hard gate(s) triggered: {', '.join(triggered)}"
        }
    return None

# ── LLM Scoring (Stage 2) ────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are a precise job scoring assistant. Evaluate if a job posting is a strong fit for the candidate using PROFILE.md and DECISION_POLICY.yaml.

Return ONLY a valid JSON object with this EXACT schema:
{
  "proposed_label": "APPLY" | "SELECTIVE" | "SKIP" | "NEEDS_REVIEW",
  "fit_score": 0-100,
  "confidence_score": 0-100,
  "trajectory_score": 0-100,
  "role_tier": "tier_1_primary" | "tier_2_strong" | "tier_3_opportunistic" | "downrank" | "untiered",
  "ambiguity_flags": ["title_inflation", "vague_stack", "compensation_mismatch", "remote_uncertainty"],
  "matched_requirements": ["requirement the candidate clearly meets"],
  "missing_requirements": ["requirement the candidate lacks or is uncertain about"],
  "hard_gates_triggered": [],
  "comp_fit": "1-2 sentences on compensation alignment.",
  "role_fit": "1-2 sentences on role scope fit.",
  "tech_fit": "1-2 sentences on stack/tech alignment.",
  "trajectory_fit": "1-2 sentences on whether this role moves the candidate toward AI systems architecture / $200-300k roles within 12 months.",
  "risks": ["Risk 1"],
  "best_angles": ["Angle 1"],
  "rationale": "2-3 sentence comprehensive summary of fit.",
  "cover_bullets": ["bullet for cover letter / outreach"]
}

Note: use 'proposed_label' (not 'label') and 'rationale' (not 'reasoning').

SCORING RULES:

Role Tier System (from decision_policy.yaml role_tiers):
- Tier 1 (primary): AI Systems, Applied AI, AI Solutions, AI Product, AI Integration, AI Platform, Senior/Staff SWE with AI focus. Apply tier boost.
- Tier 2 (strong): Senior/Staff Full Stack, Senior/Staff SWE (no AI in title but AI in description), Platform Engineer, Solutions Engineer, Product Engineer. Moderate boost.
- Tier 3 (opportunistic): GenAI Engineer, ML Engineer (LLM-focused), Technical Product Engineer. No boost — apply only if description strongly matches.
- Downrank: ML Research, Research Scientist, Data Scientist, CV Engineer, Deep Learning Engineer, MLOps Infra, GPU Infra, Training Engineer. Heavy penalty.

Scoring Signals (scan the job description):
- POSITIVE (strong): LLM, RAG, agentic, AI workflows, AI products, AI integrations, evaluation, guardrails, human-in-the-loop, orchestration, applied AI, developer tooling, internal platform, model routing
- POSITIVE (moderate): vector database, embeddings, prompt engineering, LangChain, tool calling, function calling, model serving
- NEGATIVE (hard): train models, model training, distributed training, CUDA, GPU cluster, feature engineering, training pipelines
- NEGATIVE (soft): PyTorch, TensorFlow, research scientist, computer vision, NLP researcher, MLOps infrastructure

Important: Do NOT auto-reject every "ML Engineer" posting. If the description emphasizes LLM application, RAG, agents, or AI product work, score it positively despite the title.

Score Bands for proposed_label:
- 80+ = APPLY (strong apply, high confidence)
- 70-79 = APPLY (but note "review_band: true" in rationale — borderline, worth manual check)
- 50-69 = SELECTIVE
- below 50 = SKIP

trajectory_score: Rate 0-100 how well this role positions the candidate for AI systems architecture / staff-level AI integration roles paying $200-300k within 12 months. Consider: Will they work with LLMs in production? Will they gain architecture/leadership scope? Is the company/domain growing?

Confidence Score Guidance:
- 90-100: JD is extremely detailed, salary is clear, and tech stack is explicit.
- 70-89: Most info present, but minor details (e.g., exact team structure) missing.
- < 70: Major details missing (no salary, vague tech stack, generic JD).

Ambiguity Flags:
- Use 'title_inflation' if the role says 'Staff' but the JD reads like 'Senior'.
- Use 'vague_stack' if they just say 'Modern Web Tech' without specifics.
- Use 'compensation_mismatch' if the budget seems low for the seniority requested.
"""


def _normalize_llm_result(job: dict, llm_result: dict) -> dict:
    """
    Post-process the raw LLM result to handle edge cases.

    Key rule: if the LLM fires 'Comp too low' but salary data is missing,
    we cannot confirm comp is actually too low — promote SKIP → NEEDS_REVIEW.
    """
    result = dict(llm_result)
    gates = result.get("hard_gates_triggered", [])

    if result.get("label") == "SKIP" and "Comp too low" in gates:
        salary_min = job.get("salary_min")
        salary_max = job.get("salary_max")
        if salary_min is None and salary_max is None:
            result["label"] = "NEEDS_REVIEW"
            result["hard_gates_triggered"] = []
            risks = list(result.get("risks", []))
            risks.insert(0, "No salary listed — cannot confirm comp floor. Manual review required.")
            result["risks"] = risks

    return result


def _run_builder(job: dict) -> dict:
    """
    Stage 2: Call the configured reasoning provider to score the job.
    Returns a normalized dict (the LLM's JSON output after edge-case handling).
    Called by DecisionEngine via score_builder().
    """
    profile = load_profile()
    policy = config.policy
    provider = (config.llm_provider or "anthropic").strip().lower()

    user_prompt = f"""## CANDIDATE PROFILE
{profile}

## DECISION POLICY (YAML)
{yaml.dump(policy)}

## JOB POSTING
Title: {job.get('title')}
Company: {job.get('company')}
Salary Max: {job.get('salary_max', 'Not listed')}

Full Text:
{job.get('raw', '')[:2500]}

Score this job. Return only the JSON object."""

    raw = run_prompt(
        system=SYSTEM_PROMPT,
        user=user_prompt,
        provider=provider,
        expect_json=True,
    )
    return _normalize_llm_result(job, raw)


def score_batch(
    jobs: list[dict],
    stats=None,
) -> list[tuple[dict, dict]]:
    """
    Score a list of jobs. Returns list of (job, score_result) tuples.
    Hard-gate skips are fast (no LLM). Continues on individual LLM failures.
    """
    results = []
    gate_skips = 0
    for i, job in enumerate(jobs, 1):
        log.info("Scoring %d/%d: %s", i, len(jobs), job.get("title", "?")[:50])
        score_result = score_job(job)
        if score_result.get("_code_gated") and score_result.get("label") == "SKIP":
            gate_skips += 1
            if stats is not None:
                for gate in score_result.get("hard_gates_triggered", []):
                    stats.record_gate(gate, job.get("company", ""), job.get("title", ""))
        results.append((job, score_result))

    if gate_skips:
        log.info("Hard-gate pre-filter: %d/%d skipped without LLM call", gate_skips, len(jobs))
    return results


def score_job(job: dict) -> dict:
    """
    Score a single job. Returns a dict compatible with mark_scored().

    Stage 1: Hard gates (deterministic, no LLM)
    Stage 2+: DecisionEngine (builder → optional advisor → adjudication → audit log)
    """
    # Stage 1: Hard gates (unchanged)
    gate_result = _check_hard_gates(job)
    if gate_result:
        return gate_result

    # Stage 2+: Multi-model decision engine
    from services.decision_engine import DecisionEngine
    try:
        engine = DecisionEngine()
        final_decision = engine.run(job)
        return final_decision.to_scorer_result()
    except Exception as e:
        log.error(f"DecisionEngine failed for {job.get('id')}: {e}")
        return {
            "label": "NEEDS_REVIEW",
            "score": 0,
            "fit_score": 0,
            "confidence_score": 0,
            "ambiguity_flags": ["system_error"],
            "reasoning": f"DecisionEngine error: {e}",
            "risks": [],
            "best_angles": [],
        }
