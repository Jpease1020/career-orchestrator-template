"""Tests for rolling seen_at window reports."""

from pathlib import Path
from unittest.mock import patch


def test_write_window_report_includes_daily_and_source_sections(tmp_path):
    from apps.job_engine.reporter import write_window_report

    jobs = [
        {
            "id": "j1",
            "title": "Senior AI Engineer",
            "company": "Acme",
            "location": "Remote",
            "source": "linkedin_alert",
            "url": "https://example.com/j1",
            "label": "APPLY",
            "score": 91,
            "apply_priority": 88,
            "recommended_resume": "AI_INTEGRATION_ENGINEER",
            "apply_plan": "Tailor the integration resume and apply this week.",
            "reasoning": "Strong fit across applied AI and workflow integration.",
            "seen_at": "2026-03-13T10:00:00+00:00",
            "notion_page_id": "page-1",
        },
        {
            "id": "j2",
            "title": "AI Solutions Architect",
            "company": "Beta",
            "location": "Remote",
            "source": "watchlist",
            "url": "https://example.com/j2",
            "label": "SELECTIVE",
            "score": 82,
            "apply_priority": 64,
            "recommended_resume": "AI_SOLUTIONS_ENGINEER",
            "apply_plan": "Review comp and decide after the Acme role.",
            "reasoning": "Good fit but less urgent than the top role.",
            "seen_at": "2026-03-12T15:30:00+00:00",
            "notion_page_id": "page-2",
        },
        {
            "id": "j3",
            "title": "ML Research Scientist",
            "company": "Gamma",
            "location": "Hybrid",
            "source": "jobspy",
            "url": "https://example.com/j3",
            "label": "SKIP",
            "score": 22,
            "apply_priority": 0,
            "reasoning": "Too research-heavy for the target lane.",
            "seen_at": "2026-03-12T09:00:00+00:00",
            "notion_page_id": None,
        },
    ]

    with patch("apps.job_engine.reporter.WINDOW_REPORT_DIR", tmp_path):
        report_path = write_window_report(
            jobs,
            start_date="2026-03-08",
            end_date="2026-03-14",
        )

    report_text = report_path.read_text(encoding="utf-8")
    csv_text = (tmp_path / "seen-window-2026-03-08-to-2026-03-14.csv").read_text(encoding="utf-8")

    assert report_path == tmp_path / "seen-window-2026-03-08-to-2026-03-14.md"
    assert "# Job Market Window — 2026-03-08 to 2026-03-14" in report_text
    assert "## Daily Breakdown" in report_text
    assert "| 2026-03-12 | 2 | 0 | 1 | 1 | 0 | 0 | 1 |" in report_text
    assert "## Source Yield" in report_text
    assert "| linkedin_alert | 1 | 1 | 1 | 1 | 100.0% |" in report_text
    assert "## Apply This Week" in report_text
    assert "Acme" in report_text
    assert "Tailor the integration resume and apply this week." in report_text
    assert "seen_date,seen_at,label,apply_priority,score" in csv_text
