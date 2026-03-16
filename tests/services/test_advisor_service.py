"""Tests for advisor_service.py — verifies it returns AdvisorReview schema."""

from unittest.mock import patch
from packages.schemas.advisor_review import AdvisorReview
from services.advisor_service import run_advisor_review


MOCK_JOB = {
    "title": "Staff AI Engineer",
    "company": "Acme Corp",
    "raw": "Build LLM-powered product features. 5+ years React and Python required.",
    "salary_max": 220000,
}

MOCK_BUILDER = {
    "proposed_label": "APPLY",
    "fit_score": 84,
    "confidence_score": 72,
    "ambiguity_flags": ["title_inflation"],
    "rationale": "Strong match overall, but title may be inflated",
}


def test_run_advisor_review_returns_advisor_review_instance():
    """run_advisor_review() must return an AdvisorReview, not a dict."""
    mock_raw = {
        "recommended_label": "SELECTIVE",
        "critique_summary": "Title reads Senior not Staff",
        "disagreement_type": "TITLE_INFLATION_RISK",
        "risk_notes": ["Title inflation detected"],
        "suggested_pivots": ["Negotiate title directly"],
        "adjusted_score": 70,
    }
    with patch("services.advisor_service.run_prompt", return_value=mock_raw):
        result = run_advisor_review(MOCK_JOB, MOCK_BUILDER)

    assert isinstance(result, AdvisorReview)
    assert result.recommended_label == "SELECTIVE"
    assert result.adjusted_score == 70


def test_run_advisor_review_handles_error_gracefully():
    """On run_prompt failure, return a safe NEEDS_REVIEW AdvisorReview."""
    with patch("services.advisor_service.run_prompt", side_effect=Exception("API error")):
        result = run_advisor_review(MOCK_JOB, MOCK_BUILDER)

    assert isinstance(result, AdvisorReview)
    assert result.recommended_label == "NEEDS_REVIEW"


def test_advisor_review_normalizes_multi_reason_disagreement_types():
    raw = {
        "recommended_label": "SKIP",
        "critique_summary": "Too many issues",
        "disagreement_type": "TITLE_INFLATION_RISK, DOMAIN_MISMATCH, STACK_AVERSION",
        "risk_notes": ["Original note"],
        "adjusted_score": 40,
    }

    result = AdvisorReview.from_legacy(raw)

    assert result.disagreement_type == "DOMAIN_MISMATCH"
    assert any("TITLE_INFLATION_RISK" in note for note in result.risk_notes)
    assert any("STACK_AVERSION" in note for note in result.risk_notes)
