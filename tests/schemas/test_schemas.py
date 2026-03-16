"""Tests for Pydantic schema models: BuilderOutput, AdvisorReview, FinalDecision."""

import pytest
from packages.schemas.builder_output import BuilderOutput
from packages.schemas.advisor_review import AdvisorReview
from packages.schemas.final_decision import FinalDecision


# ── BuilderOutput ─────────────────────────────────────────────────────────────

def test_builder_output_valid():
    data = {
        "fit_score": 82,
        "confidence_score": 75,
        "ambiguity_flags": ["title_inflation"],
        "matched_requirements": ["React", "TypeScript"],
        "missing_requirements": ["Kubernetes"],
        "rationale": "Strong match overall",
        "proposed_label": "APPLY",
        "risks": ["Missing k8s experience"],
        "best_angles": ["Lead AI experience"],
        "comp_fit": "Comp aligns with target",
        "role_fit": "Role is a strong fit",
        "tech_fit": "Stack is a great match",
        "cover_bullets": ["Shipped AI features at scale"],
        "hard_gates_triggered": [],
    }
    bo = BuilderOutput(**data)
    assert bo.label == "APPLY"
    assert bo.score == 82
    assert bo.proposed_label == "APPLY"
    assert bo.fit_score == 82


def test_builder_output_from_legacy():
    legacy = {
        "label": "SELECTIVE",
        "reasoning": "Decent match but some gaps",
        "fit_score": 70,
        "confidence_score": 65,
        "ambiguity_flags": ["vague_stack"],
        "risks": ["Stack uncertainty"],
        "best_angles": ["TypeScript depth"],
        "comp_fit": "OK",
        "role_fit": "Decent",
        "tech_fit": "Partial",
        "cover_bullets": ["Built React apps"],
        "hard_gates_triggered": [],
    }
    bo = BuilderOutput.from_legacy(legacy)
    assert bo.proposed_label == "SELECTIVE"
    assert bo.rationale == "Decent match but some gaps"
    assert bo.label == "SELECTIVE"


def test_builder_output_invalid_label_raises():
    with pytest.raises(Exception):
        BuilderOutput(
            fit_score=80,
            confidence_score=70,
            proposed_label="INVALID",
            rationale="test",
        )


# ── AdvisorReview ─────────────────────────────────────────────────────────────

def test_advisor_review_valid():
    data = {
        "recommended_label": "SELECTIVE",
        "critique_summary": "Title inflation detected — JD reads Senior, not Staff",
        "disagreement_type": "TITLE_INFLATION_RISK",
        "risk_notes": ["Title likely inflated"],
        "suggested_pivots": ["Target the EM directly"],
        "adjusted_score": 65,
    }
    ar = AdvisorReview(**data)
    assert ar.recommended_label == "SELECTIVE"
    assert ar.adjusted_score == 65


def test_advisor_review_from_legacy():
    legacy = {
        "consensus": "NEEDS_REVIEW",
        "overrule_rationale": "Domain mismatch found",
        "disagreement_type": "DOMAIN_MISMATCH",
        "stress_test_insights": ["Fintech != ecommerce"],
        "strategic_pivot": "Reach out to CTO",
        "adjusted_score": 55,
    }
    ar = AdvisorReview.from_legacy(legacy)
    assert ar.recommended_label == "NEEDS_REVIEW"
    assert ar.critique_summary == "Domain mismatch found"
    assert ar.risk_notes == ["Fintech != ecommerce"]
    assert ar.suggested_pivots == ["Reach out to CTO"]


# ── FinalDecision ─────────────────────────────────────────────────────────────

def test_final_decision_valid():
    data = {
        "canonical_label": "APPLY",
        "escalated": False,
        "builder_label": "APPLY",
        "advisor_label": None,
        "adjudication_reason": "Builder-only: high confidence",
        "policy_version": "1.0.0",
        "fit_score": 82,
        "confidence_score": 75,
        "ambiguity_flags": [],
        "best_angles": ["AI track record"],
        "risks": [],
        "reasoning": "Strong fit across all dimensions",
        "comp_fit": "Comp aligns",
        "role_fit": "Great role fit",
        "tech_fit": "Stack match",
        "cover_bullets": ["Shipped AI features"],
    }
    fd = FinalDecision(**data)
    assert fd.canonical_label == "APPLY"
    assert fd.escalated is False


def test_final_decision_to_scorer_result():
    fd = FinalDecision(
        canonical_label="SELECTIVE",
        escalated=True,
        builder_label="APPLY",
        advisor_label="SELECTIVE",
        adjudication_reason="Advisor downgraded due to title inflation",
        policy_version="1.0.0",
        fit_score=78,
        confidence_score=68,
        ambiguity_flags=["title_inflation"],
        best_angles=["TypeScript depth"],
        risks=["Title inflation"],
        reasoning="Advisor corrected builder score",
        comp_fit="OK",
        role_fit="Good",
        tech_fit="Solid",
        cover_bullets=["Built real-time features"],
    )
    result = fd.to_scorer_result()

    # Downstream consumers expect these exact keys
    assert result["label"] == "SELECTIVE"
    assert result["score"] == 78
    assert result["reasoning"] == "Advisor corrected builder score"
    assert result["cover_bullets"] == ["Built real-time features"]
    assert result["comp_fit"] == "OK"
    assert result["role_fit"] == "Good"
    assert result["tech_fit"] == "Solid"
    assert result["risks"] == ["Title inflation"]
    assert result["best_angles"] == ["TypeScript depth"]
