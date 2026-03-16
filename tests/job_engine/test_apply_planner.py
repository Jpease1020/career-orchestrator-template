"""Tests for apply planner routing + priority logic."""

from unittest.mock import patch


def test_recommend_resume_variant_routes_solutions_keywords():
    from apps.job_engine.apply_planner import recommend_resume_variant

    job = {
        "title": "Senior AI Solutions Engineer",
        "raw": "Work with customers on AI adoption and implementation planning.",
    }
    assert recommend_resume_variant(job) == "AI_SOLUTIONS_ENGINEER"


def test_recommend_resume_variant_routes_systems_keywords():
    from apps.job_engine.apply_planner import recommend_resume_variant

    job = {
        "title": "Applied AI Systems Engineer",
        "raw": "Build agent orchestration and RAG pipelines.",
    }
    assert recommend_resume_variant(job) == "AI_SYSTEMS_ENGINEER"


def test_compute_apply_priority_boosts_apply_and_freshness():
    from apps.job_engine.apply_planner import compute_apply_priority

    job = {
        "posted_days_ago": 2,
        "salary_max": 210000,
        "applicant_count": 40,
        "risks": [],
    }
    result = {"label": "APPLY", "score": 82, "risks": []}
    priority = compute_apply_priority(job, result)
    assert priority >= 90


def test_build_apply_strategy_sets_variant_and_plan_path(tmp_path):
    from apps.job_engine import apply_planner

    variant_file = tmp_path / "resume" / "variants" / "AI_SOLUTIONS_ENGINEER.md"
    variant_file.parent.mkdir(parents=True)
    variant_file.write_text("# resume", encoding="utf-8")

    job = {
        "title": "AI Solutions Engineer",
        "raw": "customer adoption and implementation",
        "url": "https://example.com/job",
    }
    result = {
        "label": "APPLY",
        "score": 80,
        "cover_bullets": ["Bullet A", "Bullet B"],
        "best_angles": ["Angle A"],
    }

    with patch.dict(
        apply_planner.VARIANT_CATALOG,
        {
            **apply_planner.VARIANT_CATALOG,
            "AI_SOLUTIONS_ENGINEER": {
                "file": str(variant_file),
                "label": "AI Solutions Engineer",
            },
        },
        clear=False,
    ):
        strategy = apply_planner.build_apply_strategy(job, result)

    assert strategy["recommended_resume"] == "AI_SOLUTIONS_ENGINEER"
    assert isinstance(strategy["apply_priority"], int)
    assert "Timebox: 10 minutes" in strategy["apply_plan"]
