"""
decision_engine.py — The "Control Plane" for Multi-Model AI Orchestration.

Responsibilities:
1. Load and validate version-controlled Decision Policy (YAML).
2. Triage Builder (Claude) output against Escalation Criteria.
3. Route high-stakes or ambiguous roles to the Advisor-Layer (GPT-4o).
4. Adjudicate the final recommendation and produce a FinalDecision.
5. Provide an audit trail of the entire decision process.
"""

import os
import uuid
import yaml
import json
from datetime import UTC, datetime
from typing import Dict, Any, Optional

from packages.common.logger import get_logger
from packages.common.config import config
from packages.schemas.builder_output import BuilderOutput
from packages.schemas.advisor_review import AdvisorReview
from packages.schemas.final_decision import FinalDecision
from services.advisor_service import run_advisor_review

log = get_logger(__name__)


def _safe_int(value: Any, default: int = 0) -> int:
    """Best-effort int coercion for loose DB / LLM payloads."""
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def score_builder(job: dict) -> dict:
    """Lazy-import wrapper to avoid circular import with scorer.py."""
    from apps.job_engine.scorer import _run_builder
    return _run_builder(job)


class DecisionEngine:
    def __init__(self, policy_path: str = "policies/decision_policy.yaml"):
        self.policy_path = policy_path
        self.policy = config.policy  # Centralized in packages/common/config.py
        log.info("Loaded decision policy v%s", self.policy.get("version", "unknown"))
        self.audit_log_dir = "data/audit_logs"
        os.makedirs(self.audit_log_dir, exist_ok=True)

    def should_escalate(self, builder_output: Dict[str, Any], job_record: Dict[str, Any]) -> bool:
        """
        Evaluate if a role requires a second-opinion from the Advisor-Layer.
        Triggers: High-Value, High-Uncertainty, or Specific Ambiguity Flags.
        """
        criteria = self.policy.get('escalation_criteria', {})

        # 1. High-Value Role Trigger (Staff/Architect/High Salary)
        high_value = criteria.get('high_value_role', {})
        salary_max = _safe_int(job_record.get('salary_max'), 0)
        fit_score = _safe_int(builder_output.get('fit_score'), 0)
        if (
            fit_score >= _safe_int(high_value.get('fit_score_min'), 80)
            and salary_max >= _safe_int(high_value.get('salary_min'), 180000)
        ):
            log.info(f"Escalation triggered: High-Value Role (Score {builder_output.get('fit_score')} | Max Salary ${salary_max})")
            return True

        # 2. Uncertainty Trigger (Low Confidence)
        uncertainty = criteria.get('uncertainty_thresholds', {})
        confidence_score = _safe_int(builder_output.get('confidence_score'), 100)
        if confidence_score <= _safe_int(uncertainty.get('confidence_score_max'), 70):
            log.info(f"Escalation triggered: Low Confidence ({builder_output.get('confidence_score')}%)")
            return True

        # 3. Specific Ambiguity Flags
        trigger_flags = criteria.get('ambiguity_flags_trigger', [])
        builder_flags = builder_output.get('ambiguity_flags', [])
        intersection = set(trigger_flags).intersection(set(builder_flags))
        if intersection:
            log.info(f"Escalation triggered: Ambiguity Flags found ({', '.join(intersection)})")
            return True

        return False

    def adjudicate(
        self,
        builder: BuilderOutput,
        advisor: Optional[AdvisorReview] = None,
    ) -> FinalDecision:
        """
        Merge Builder and optional Advisor outputs into a FinalDecision.
        """
        policy_version = self.policy.get('version', '1.0.0')

        if advisor is None:
            return FinalDecision(
                canonical_label=builder.proposed_label,
                escalated=False,
                builder_label=builder.proposed_label,
                advisor_label=None,
                adjudication_reason="Builder-only: no escalation triggered",
                policy_version=policy_version,
                fit_score=builder.fit_score,
                confidence_score=builder.confidence_score,
                ambiguity_flags=builder.ambiguity_flags,
                best_angles=builder.best_angles,
                risks=builder.risks,
                reasoning=builder.rationale,
                comp_fit=builder.comp_fit,
                role_fit=builder.role_fit,
                tech_fit=builder.tech_fit,
                cover_bullets=builder.cover_bullets,
            )

        # Adjudication rules for advisor disagreement types
        disagreement = advisor.disagreement_type
        final_label = advisor.recommended_label

        if disagreement == "REQUIREMENT_MISMATCH":
            final_label = "SKIP"
        elif disagreement == "CREDIBILITY_RISK":
            # Downgrade: APPLY → SELECTIVE, keep lower labels
            if builder.proposed_label == "APPLY":
                final_label = "SELECTIVE"
        # All other disagreement types: trust the advisor's recommended_label

        adjudication_reason = (
            f"Escalated ({disagreement}): advisor {advisor.recommended_label} "
            f"vs builder {builder.proposed_label}. {advisor.critique_summary}"
        )

        log.info(f"Adjudicated: {builder.proposed_label} → {final_label} ({disagreement})")

        return FinalDecision(
            canonical_label=final_label,
            escalated=True,
            builder_label=builder.proposed_label,
            advisor_label=advisor.recommended_label,
            adjudication_reason=adjudication_reason,
            policy_version=policy_version,
            fit_score=_safe_int(advisor.adjusted_score, builder.fit_score) or builder.fit_score,
            confidence_score=builder.confidence_score,
            ambiguity_flags=builder.ambiguity_flags,
            best_angles=builder.best_angles,
            risks=builder.risks + advisor.risk_notes,
            reasoning=advisor.critique_summary or builder.rationale,
            comp_fit=builder.comp_fit,
            role_fit=builder.role_fit,
            tech_fit=builder.tech_fit,
            cover_bullets=builder.cover_bullets,
        )

    def run(self, job: dict) -> FinalDecision:
        """Main entry point: run the full builder → optional advisor → adjudicate pipeline.

        Args:
            job: Raw job record dict (from ingestor/deduper).

        Returns:
            FinalDecision with backward-compatible to_scorer_result() method.
        """
        # Stage 2: Call builder (Claude)
        builder_raw = score_builder(job)
        builder = BuilderOutput.from_legacy(builder_raw)

        # Stage 3: Check escalation → optionally call advisor (GPT-4o)
        advisor: Optional[AdvisorReview] = None
        if self.should_escalate(builder_raw, job):
            advisor = run_advisor_review(job, builder)

        # Stage 4: Adjudicate → FinalDecision
        final = self.adjudicate(builder, advisor)

        # Stage 5: Audit log
        self.log_decision_trace(
            job_id=str(job.get("id", job.get("job_id", "unknown"))),
            builder_output=builder_raw,
            advisor_review=advisor.model_dump() if advisor else None,
            final_decision=final.to_scorer_result(),
        )

        return final

    def log_decision_trace(
        self,
        job_id: str,
        builder_output: Dict[str, Any],
        advisor_review: Optional[Dict[str, Any]],
        final_decision: Dict[str, Any],
    ):
        """Save a complete audit trail for the decision."""
        trace = {
            "job_id": job_id,
            "timestamp": datetime.now(UTC).isoformat(),
            "policy_path": self.policy_path,
            "builder_raw": builder_output,
            "advisor_raw": advisor_review,
            "final_decision": final_decision,
        }

        filename = f"decision_{job_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        trace_path = os.path.join(self.audit_log_dir, filename)

        with open(trace_path, 'w') as f:
            json.dump(trace, f, indent=2)

        log.info(f"Decision trace saved to {trace_path}")
