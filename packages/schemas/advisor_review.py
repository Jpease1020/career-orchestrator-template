"""AdvisorReview — Pydantic schema for GPT-4o advisor second-opinion result."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel

VALID_LABELS = Literal["APPLY", "SELECTIVE", "NEEDS_REVIEW", "SKIP"]
DISAGREEMENT_TYPES = Literal[
    "NONE",
    "REQUIREMENT_MISMATCH",
    "CREDIBILITY_RISK",
    "COMP_MISMATCH",
    "DOMAIN_MISMATCH",
    "STACK_AVERSION",
    "TITLE_INFLATION_RISK",
]


class AdvisorReview(BaseModel):
    recommended_label: VALID_LABELS
    critique_summary: str = ""
    disagreement_type: DISAGREEMENT_TYPES = "NONE"
    risk_notes: list[str] = []
    suggested_pivots: list[str] = []
    adjusted_score: int = 0

    @classmethod
    def from_legacy(cls, data: dict) -> "AdvisorReview":
        """Map old advisor_service output keys to new schema field names.

        Old keys:
          consensus           → recommended_label
          overrule_rationale  → critique_summary
          stress_test_insights → risk_notes
          strategic_pivot     → suggested_pivots (wrapped in list if str)
        """
        mapped = dict(data)

        if "consensus" in mapped and "recommended_label" not in mapped:
            mapped["recommended_label"] = mapped.pop("consensus")

        if "overrule_rationale" in mapped and "critique_summary" not in mapped:
            mapped["critique_summary"] = mapped.pop("overrule_rationale")

        if "stress_test_insights" in mapped and "risk_notes" not in mapped:
            mapped["risk_notes"] = mapped.pop("stress_test_insights")

        if "strategic_pivot" in mapped and "suggested_pivots" not in mapped:
            pivot = mapped.pop("strategic_pivot")
            if isinstance(pivot, list):
                mapped["suggested_pivots"] = pivot
            elif pivot:
                mapped["suggested_pivots"] = [pivot]
            else:
                mapped["suggested_pivots"] = []

        # Map old consensus labels to canonical labels if needed
        label_map = {
            "AUTO-APPLY": "APPLY",
            "TAILOR_HEAVILY": "SELECTIVE",
            "REJECT": "SKIP",
            "HOLD_FOR_HUMAN_REVIEW": "NEEDS_REVIEW",
        }
        rec = mapped.get("recommended_label", "")
        if rec in label_map:
            mapped["recommended_label"] = label_map[rec]

        disagreement = str(mapped.get("disagreement_type") or "").strip()
        if disagreement:
            normalized, extras = _normalize_disagreement_type(disagreement)
            mapped["disagreement_type"] = normalized
            if extras:
                mapped["risk_notes"] = list(mapped.get("risk_notes") or []) + [
                    f"Additional advisor disagreement signals: {', '.join(extras)}"
                ]

        return cls(**mapped)


_DISAGREEMENT_PRIORITY = [
    "REQUIREMENT_MISMATCH",
    "CREDIBILITY_RISK",
    "DOMAIN_MISMATCH",
    "COMP_MISMATCH",
    "STACK_AVERSION",
    "TITLE_INFLATION_RISK",
    "NONE",
]


def _normalize_disagreement_type(raw: str) -> tuple[str, list[str]]:
    """Collapse multi-value or decorated disagreement strings to one canonical label."""
    cleaned = raw.upper().replace("-", "_")
    tokens = [
        token
        for token in re.split(r"[,|;/]+", cleaned)
        if token.strip()
    ]
    normalized_tokens: list[str] = []
    valid_tokens = set(DISAGREEMENT_TYPES.__args__)

    for token in tokens:
        candidate = re.sub(r"\s+", "_", token.strip())
        if candidate in valid_tokens:
            normalized_tokens.append(candidate)

    if not normalized_tokens:
        fallback = re.sub(r"\s+", "_", cleaned.strip())
        if fallback in valid_tokens:
            normalized_tokens.append(fallback)

    if not normalized_tokens:
        return "NONE", []

    chosen = min(
        normalized_tokens,
        key=lambda token: _DISAGREEMENT_PRIORITY.index(token)
        if token in _DISAGREEMENT_PRIORITY
        else len(_DISAGREEMENT_PRIORITY),
    )
    extras = [token for token in normalized_tokens if token != chosen]
    return chosen, extras
