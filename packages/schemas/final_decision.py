"""FinalDecision — Pydantic schema for the unified adjudicated result."""

from __future__ import annotations
import uuid
from typing import Literal, Optional
from pydantic import BaseModel, Field

VALID_LABELS = Literal["APPLY", "SELECTIVE", "NEEDS_REVIEW", "SKIP"]


class FinalDecision(BaseModel):
    canonical_label: VALID_LABELS
    escalated: bool = False
    builder_label: Optional[str] = None
    advisor_label: Optional[str] = None
    adjudication_reason: str = ""
    policy_version: str = "1.0.0"
    decision_trace_id: str = Field(default_factory=lambda: str(uuid.uuid4()))

    # Scoring fields
    fit_score: int = 0
    confidence_score: int = 0
    ambiguity_flags: list[str] = []

    # Narrative fields (backward compat with mark_scored, apply_planner, notion_sync)
    best_angles: list[str] = []
    risks: list[str] = []
    reasoning: str = ""
    comp_fit: str = ""
    role_fit: str = ""
    tech_fit: str = ""
    cover_bullets: list[str] = []

    def to_scorer_result(self) -> dict:
        """Return a backward-compatible dict for downstream consumers.

        Consumers expect: label, score, reasoning, cover_bullets,
        comp_fit, role_fit, tech_fit, risks, best_angles.
        """
        return {
            "label": self.canonical_label,
            "score": self.fit_score,
            "fit_score": self.fit_score,
            "confidence_score": self.confidence_score,
            "ambiguity_flags": self.ambiguity_flags,
            "reasoning": self.reasoning,
            "cover_bullets": self.cover_bullets,
            "comp_fit": self.comp_fit,
            "role_fit": self.role_fit,
            "tech_fit": self.tech_fit,
            "risks": self.risks,
            "best_angles": self.best_angles,
            "escalated": self.escalated,
            "builder_label": self.builder_label,
            "advisor_label": self.advisor_label,
            "adjudication_reason": self.adjudication_reason,
            "policy_version": self.policy_version,
            "decision_trace_id": self.decision_trace_id,
        }
