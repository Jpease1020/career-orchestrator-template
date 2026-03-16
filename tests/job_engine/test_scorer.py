"""Regression tests for scorer hard-gate and normalization behavior."""

from unittest.mock import patch
from apps.job_engine.scorer import _check_hard_gates, _normalize_llm_result, score_job, _run_builder
from packages.common.config import config


def test_stub_with_ai_title_routes_to_needs_review():
    job = {
        "title": "Senior AI Solutions Engineer, Healthcare",
        "raw": "short stub text",
        "description": "",
    }
    result = _check_hard_gates(job)
    assert result is not None
    assert result["label"] == "NEEDS_REVIEW"
    assert "description_missing" in result["hard_gates_triggered"]


def test_stub_without_ai_title_stays_skip():
    job = {
        "title": "Senior Backend Engineer",
        "raw": "short stub text",
        "description": "",
    }
    result = _check_hard_gates(job)
    assert result is not None
    assert result["label"] == "SKIP"
    assert "description_missing" in result["hard_gates_triggered"]


def test_missing_salary_comp_gate_promoted_to_needs_review():
    job = {
        "title": "Forward Deployed Engineer, GenAI",
        "salary_min": None,
        "salary_max": None,
    }
    llm_result = {
        "label": "SKIP",
        "score": 25,
        "hard_gates_triggered": ["Comp too low"],
        "risks": [],
        "reasoning": "Skipped because compensation appears low.",
    }
    result = _normalize_llm_result(job, llm_result)
    assert result["label"] == "NEEDS_REVIEW"
    assert result["hard_gates_triggered"] == []
    assert any("No salary listed" in risk for risk in result["risks"])


def test_known_salary_comp_gate_kept_as_skip():
    job = {
        "title": "Some role",
        "salary_min": 100000,
        "salary_max": 120000,
    }
    llm_result = {
        "label": "SKIP",
        "score": 10,
        "hard_gates_triggered": ["Comp too low"],
        "risks": [],
        "reasoning": "Low salary range.",
    }
    result = _normalize_llm_result(job, llm_result)
    assert result["label"] == "SKIP"
    assert result["hard_gates_triggered"] == ["Comp too low"]


def test_score_job_returns_dict_with_required_keys():
    """score_job must return a dict compatible with mark_scored."""
    job = {
        "id": "test-001",
        "title": "AI Integration Engineer",
        "company": "Acme",
        "salary_max": 180_000,
        "raw": "Build LLM-powered automation workflows with Python and React. " * 30,
    }
    from packages.schemas.final_decision import FinalDecision
    mock_fd = FinalDecision(
        canonical_label="APPLY",
        escalated=False,
        builder_label="APPLY",
        advisor_label=None,
        adjudication_reason="Builder only",
        policy_version="1.0.0",
        decision_trace_id="abc",
        fit_score=82,
        best_angles=["Orchestration demo"],
        risks=[],
        reasoning="Strong match.",
    )
    with patch("services.decision_engine.DecisionEngine") as mock_engine_cls:
        mock_engine_cls.return_value.run.return_value = mock_fd
        result = score_job(job)

    assert "label" in result
    assert "score" in result
    assert result["label"] in ("APPLY", "SELECTIVE", "NEEDS_REVIEW", "SKIP")


def test_run_builder_returns_dict():
    """_run_builder uses the configured provider and returns a raw dict."""
    job = {
        "title": "AI Engineer",
        "company": "Test",
        "raw": "Build AI systems with Python. " * 50,
    }
    with patch.object(config, "llm_provider", "openai"), patch(
        "apps.job_engine.scorer.run_prompt",
        return_value={
            "proposed_label": "SELECTIVE",
            "fit_score": 65,
            "confidence_score": 70,
            "ambiguity_flags": [],
            "rationale": "ok",
            "risks": [],
            "best_angles": [],
        },
    ) as mock_run_prompt:
        result = _run_builder(job)

    assert result["proposed_label"] == "SELECTIVE"
    assert mock_run_prompt.call_args.kwargs["provider"] == "openai"
