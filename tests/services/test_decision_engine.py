"""Tests for DecisionEngine — should_escalate() and run() entry point."""

from unittest.mock import patch, MagicMock
from packages.schemas.builder_output import BuilderOutput
from packages.schemas.advisor_review import AdvisorReview
from packages.schemas.final_decision import FinalDecision
from services.decision_engine import DecisionEngine


# ── Fixtures ──────────────────────────────────────────────────────────────────

BUILDER_HIGH_VALUE = BuilderOutput(
    fit_score=85,
    confidence_score=80,
    proposed_label="APPLY",
    rationale="Strong match",
    ambiguity_flags=[],
    matched_requirements=["React", "TypeScript"],
    missing_requirements=[],
    risks=[],
    best_angles=["AI track record"],
    comp_fit="Excellent",
    role_fit="Great",
    tech_fit="Solid",
    cover_bullets=["Led AI migration"],
)

BUILDER_LOW_CONFIDENCE = BuilderOutput(
    fit_score=70,
    confidence_score=60,
    proposed_label="SELECTIVE",
    rationale="Uncertain due to vague JD",
    ambiguity_flags=["vague_stack"],
    matched_requirements=[],
    missing_requirements=[],
    risks=["Stack unclear"],
    best_angles=[],
    comp_fit="OK",
    role_fit="Maybe",
    tech_fit="Unclear",
    cover_bullets=[],
)

BUILDER_NORMAL = BuilderOutput(
    fit_score=72,
    confidence_score=78,
    proposed_label="SELECTIVE",
    rationale="Good but not perfect",
    ambiguity_flags=[],
    matched_requirements=["React"],
    missing_requirements=["Python"],
    risks=["Missing Python depth"],
    best_angles=["Frontend strength"],
    comp_fit="Good",
    role_fit="Good",
    tech_fit="Partial",
    cover_bullets=["Built React systems"],
)

JOB_HIGH_SALARY = {"salary_max": 220000, "title": "Staff AI Engineer", "company": "BigCo", "raw": "..."}
JOB_LOW_SALARY = {"salary_max": 160000, "title": "Senior Engineer", "company": "SmallCo", "raw": "..."}
JOB_UNKNOWN_SALARY = {"salary_max": None, "title": "AI Engineer", "company": "MysteryCo", "raw": "..."}


# ── should_escalate tests ─────────────────────────────────────────────────────

def test_should_escalate_high_value_role():
    """High fit + high salary triggers escalation."""
    engine = DecisionEngine()
    assert engine.should_escalate(BUILDER_HIGH_VALUE.model_dump(), JOB_HIGH_SALARY) is True


def test_should_escalate_low_confidence():
    """Low confidence triggers escalation."""
    engine = DecisionEngine()
    assert engine.should_escalate(BUILDER_LOW_CONFIDENCE.model_dump(), JOB_LOW_SALARY) is True


def test_should_not_escalate_normal():
    """Normal job with decent confidence does NOT escalate."""
    engine = DecisionEngine()
    assert engine.should_escalate(BUILDER_NORMAL.model_dump(), JOB_LOW_SALARY) is False


def test_should_escalate_handles_missing_salary_without_crashing():
    """Missing salary should not raise comparison errors during escalation checks."""
    engine = DecisionEngine()
    assert engine.should_escalate(BUILDER_HIGH_VALUE.model_dump(), JOB_UNKNOWN_SALARY) is False


# ── run() tests ───────────────────────────────────────────────────────────────

def test_run_without_escalation_returns_final_decision():
    """run() with a non-escalating job returns FinalDecision with escalated=False."""
    engine = DecisionEngine()

    mock_builder_raw = {
        "proposed_label": "SELECTIVE",
        "fit_score": 72,
        "confidence_score": 78,
        "ambiguity_flags": [],
        "rationale": "Good but not perfect",
        "risks": [],
        "best_angles": [],
        "comp_fit": "Good",
        "role_fit": "Good",
        "tech_fit": "Partial",
        "cover_bullets": [],
        "hard_gates_triggered": [],
    }

    with patch("services.decision_engine.score_builder", return_value=mock_builder_raw):
        result = engine.run(JOB_LOW_SALARY)

    assert isinstance(result, FinalDecision)
    assert result.escalated is False
    assert result.canonical_label == "SELECTIVE"
    assert result.advisor_label is None


def test_run_with_escalation_calls_advisor():
    """run() with a high-value job escalates to advisor and returns FinalDecision with escalated=True."""
    engine = DecisionEngine()

    mock_builder_raw = {
        "proposed_label": "APPLY",
        "fit_score": 85,
        "confidence_score": 80,
        "ambiguity_flags": ["title_inflation"],
        "rationale": "Strong match",
        "risks": [],
        "best_angles": ["AI track record"],
        "comp_fit": "Excellent",
        "role_fit": "Great",
        "tech_fit": "Solid",
        "cover_bullets": ["Led AI migration"],
        "hard_gates_triggered": [],
    }

    mock_advisor = AdvisorReview(
        recommended_label="SELECTIVE",
        critique_summary="Title inflation detected",
        disagreement_type="TITLE_INFLATION_RISK",
        risk_notes=["Title likely inflated"],
        suggested_pivots=["Negotiate title"],
        adjusted_score=75,
    )

    with patch("services.decision_engine.score_builder", return_value=mock_builder_raw), \
         patch("services.decision_engine.run_advisor_review", return_value=mock_advisor):
        result = engine.run(JOB_HIGH_SALARY)

    assert isinstance(result, FinalDecision)
    assert result.escalated is True
    assert result.advisor_label == "SELECTIVE"
    assert result.builder_label == "APPLY"
