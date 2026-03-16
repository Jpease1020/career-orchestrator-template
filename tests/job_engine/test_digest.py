"""Tests for digest HTML assembly and send logic."""
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from apps.job_engine.tracker import TrackingResult


def _make_match(company="Acme", title="AI Eng", job_id="j1", notion_page_id="p1",
                event_type="phone_screen_invite", confidence=92,
                needs_reply=True, urgency="today",
                summary="Scheduling a 30-min call"):
    return {
        "email": {"id": "e1", "subject": "Next steps", "sender": "hr@acme.com"},
        "job": {"id": job_id, "company": company, "title": title,
                "notion_page_id": notion_page_id, "label": "APPLY", "score": 85},
        "classification": {
            "event_type": event_type, "confidence": confidence,
            "needs_reply": needs_reply, "reply_urgency": urgency,
            "summary": summary, "new_status": "Phone Screen",
        },
    }


def test_build_html_digest_contains_needs_reply_section():
    from apps.job_engine.digest import build_html_digest

    tracking = TrackingResult(
        needs_reply=[_make_match()],
        review_these=[],
        auto_updated=[_make_match()],
        stale_jobs=[],
        total_tracked=1,
    )
    with patch("apps.job_engine.digest.get_tracked_jobs", return_value=[
        {"id": "j1", "company": "Acme", "title": "AI Eng", "label": "APPLY",
         "score": 85, "notion_page_id": "p1", "last_activity_at": None, "seen_at": "2026-02-26T00:00:00"}
    ]):
        html = build_html_digest(tracking, new_jobs=[])

    assert "REPLY TODAY" in html
    assert "Acme" in html
    assert "Scheduling a 30-min call" in html


def test_build_html_digest_contains_pipeline_section():
    """Full pipeline section always shows all tracked jobs."""
    from apps.job_engine.digest import build_html_digest

    tracking = TrackingResult(total_tracked=5)
    with patch("apps.job_engine.digest.get_tracked_jobs", return_value=[]):
        html = build_html_digest(tracking, new_jobs=[
            {"company": "NewCo", "title": "LLM Eng", "label": "APPLY", "score": 88,
             "notion_page_id": "p99"},
        ])

    assert "NEW TODAY" in html or "new today" in html.lower()
    assert "NewCo" in html


def test_build_html_digest_returns_none_when_nothing_to_report():
    """Returns None (skip send) when digest has nothing urgent."""
    from apps.job_engine.digest import build_html_digest

    tracking = TrackingResult(total_tracked=0)
    with patch("apps.job_engine.digest.get_tracked_jobs", return_value=[]):
        result = build_html_digest(tracking, new_jobs=[])

    assert result is None


def test_run_digest_sends_email_when_configured():
    """run_digest() calls send_email when digest_to_email is set."""
    from apps.job_engine.digest import run_digest

    tracking = TrackingResult(
        needs_reply=[_make_match()],
        total_tracked=1,
    )

    with patch("apps.job_engine.digest.config") as mock_config, \
         patch("apps.job_engine.digest.send_email") as mock_send, \
         patch("apps.job_engine.digest.get_tracked_jobs", return_value=[]):
        mock_config.tracker_digest_enabled = True
        mock_config.tracker_digest_to_email = "justin@example.com"
        run_digest(tracking, new_jobs=[])

    mock_send.assert_called_once()
    args = mock_send.call_args[0]
    assert args[0] == "justin@example.com"
    assert "Job Search Digest" in args[1]


def test_run_digest_skips_send_when_no_email_configured():
    """run_digest() skips send if digest_to_email is empty string."""
    from apps.job_engine.digest import run_digest

    with patch("apps.job_engine.digest.config") as mock_config, \
         patch("apps.job_engine.digest.send_email") as mock_send, \
         patch("apps.job_engine.digest.get_tracked_jobs", return_value=[]):
        mock_config.tracker_digest_enabled = True
        mock_config.tracker_digest_to_email = ""
        run_digest(TrackingResult(), new_jobs=[])

    mock_send.assert_not_called()
