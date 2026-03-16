"""Tests for staleness detection and run_tracker() orchestration."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest


def _days_ago(n: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=n)).isoformat()


def test_check_staleness_flags_applied_no_activity():
    """Job with Applied status and no email for 8 days → going_cold."""
    from apps.job_engine.tracker import check_staleness

    jobs = [{
        "id": "j1", "company": "Acme", "title": "AI Eng",
        "label": "APPLY", "notion_page_id": "p1",
        "last_activity_at": None,
        "seen_at": _days_ago(8),
    }]
    # Pretend Notion status is "Applied" for this job
    notion_statuses = {"j1": "Applied"}

    stale = check_staleness(jobs, notion_statuses)
    assert len(stale) == 1
    assert stale[0]["reason"] == "going_cold"
    assert stale[0]["job"]["id"] == "j1"


def test_check_staleness_flags_new_not_applied():
    """Job with New status and in Notion 4 days → not_applied."""
    from apps.job_engine.tracker import check_staleness

    jobs = [{
        "id": "j2", "company": "Widgets", "title": "SWE",
        "label": "APPLY", "notion_page_id": "p2",
        "last_activity_at": None,
        "seen_at": _days_ago(4),
    }]
    notion_statuses = {"j2": "New"}

    stale = check_staleness(jobs, notion_statuses)
    assert len(stale) == 1
    assert stale[0]["reason"] == "not_applied"


def test_check_staleness_no_flag_if_recent_activity():
    """Job applied 3 days ago with recent email → not stale."""
    from apps.job_engine.tracker import check_staleness

    jobs = [{
        "id": "j3", "company": "Corp", "title": "SWE",
        "label": "APPLY", "notion_page_id": "p3",
        "last_activity_at": _days_ago(1),
        "seen_at": _days_ago(5),
    }]
    notion_statuses = {"j3": "Applied"}

    stale = check_staleness(jobs, notion_statuses)
    assert len(stale) == 0


def test_run_tracker_returns_tracking_result():
    """run_tracker() returns a TrackingResult with expected shape."""
    from apps.job_engine.tracker import run_tracker, TrackingResult

    with patch("apps.job_engine.tracker.fetch_emails", return_value=[]), \
         patch("apps.job_engine.deduper.get_tracked_jobs", return_value=[]):
        result = run_tracker()

    assert isinstance(result, TrackingResult)
    assert isinstance(result.needs_reply, list)
    assert isinstance(result.review_these, list)
    assert isinstance(result.auto_updated, list)
    assert isinstance(result.stale_jobs, list)
    assert isinstance(result.total_tracked, int)
