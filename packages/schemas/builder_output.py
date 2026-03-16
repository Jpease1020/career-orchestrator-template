"""BuilderOutput — Pydantic schema for Claude (Stage 2 builder) scoring result."""

from __future__ import annotations
from typing import Literal, Optional
from pydantic import BaseModel, field_validator

VALID_LABELS = Literal["APPLY", "SELECTIVE", "NEEDS_REVIEW", "SKIP"]


class BuilderOutput(BaseModel):
    # Core scoring fields
    fit_score: int
    confidence_score: int
    proposed_label: VALID_LABELS
    rationale: str = ""

    # Requirement breakdown
    ambiguity_flags: list[str] = []
    matched_requirements: list[str] = []
    missing_requirements: list[str] = []
    hard_gates_triggered: list[str] = []

    # Narrative fields (downstream compat: mark_scored, apply_planner)
    risks: list[str] = []
    best_angles: list[str] = []
    comp_fit: str = ""
    role_fit: str = ""
    tech_fit: str = ""
    cover_bullets: list[str] = []

    @property
    def label(self) -> str:
        """Backward-compatible alias for proposed_label."""
        return self.proposed_label

    @property
    def score(self) -> int:
        """Backward-compatible alias for fit_score."""
        return self.fit_score

    @classmethod
    def from_legacy(cls, data: dict) -> "BuilderOutput":
        """Map old scorer output keys to new schema field names.

        Old keys:  label → proposed_label, reasoning → rationale
        """
        mapped = dict(data)
        if "label" in mapped and "proposed_label" not in mapped:
            mapped["proposed_label"] = mapped.pop("label")
        if "reasoning" in mapped and "rationale" not in mapped:
            mapped["rationale"] = mapped.pop("reasoning")
        # score is an alias; don't double-map
        mapped.pop("score", None)
        return cls(**mapped)
