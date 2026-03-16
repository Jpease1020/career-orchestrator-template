"""Tests for LLM email classification + Notion status update."""
from unittest.mock import MagicMock, patch

import pytest

PHONE_SCREEN_EMAIL = {
    "id": "e1",
    "sender": "hr@acme.com",
    "subject": "Next steps — your application",
    "body": "Hi Justin, we'd love to schedule a 30-minute call with our hiring manager.",
    "snippet": "we'd love to schedule a 30-minute call",
}

REJECTION_EMAIL = {
    "id": "e2",
    "sender": "noreply@acme.com",
    "subject": "Your application status",
    "body": "Thank you for your interest. Unfortunately, we've decided to move forward with other candidates.",
    "snippet": "we've decided to move forward with other candidates",
}

JOB = {
    "id": "j1",
    "company": "Acme",
    "title": "AI Engineer",
    "notion_page_id": "page-abc",
    "label": "APPLY",
}


def test_classify_email_phone_screen():
    """LLM response mapped to phone_screen_invite event type."""
    mock_result = {
        "event_type": "phone_screen_invite",
        "new_status": "Phone Screen",
        "confidence": 95,
        "needs_reply": True,
        "reply_urgency": "today",
        "summary": "Scheduling a 30-min call with hiring manager",
    }
    with patch("apps.job_engine.tracker.run_prompt", return_value=mock_result):
        from apps.job_engine.tracker import classify_email
        result = classify_email(PHONE_SCREEN_EMAIL, JOB)

    assert result["event_type"] == "phone_screen_invite"
    assert result["new_status"] == "Phone Screen"
    assert result["confidence"] == 95
    assert result["needs_reply"] is True


def test_classify_email_rejection():
    """Rejection email classified correctly."""
    mock_result = {
        "event_type": "rejection",
        "new_status": "Passed",
        "confidence": 98,
        "needs_reply": False,
        "reply_urgency": None,
        "summary": "Application declined — moving forward with other candidates",
    }
    with patch("apps.job_engine.tracker.run_prompt", return_value=mock_result):
        from apps.job_engine.tracker import classify_email
        result = classify_email(REJECTION_EMAIL, JOB)

    assert result["new_status"] == "Passed"
    assert result["needs_reply"] is False


def test_classify_email_returns_unknown_on_llm_failure():
    """LLM failure returns safe 'unknown' classification, never raises."""
    with patch("apps.job_engine.tracker.run_prompt", side_effect=Exception("timeout")):
        from apps.job_engine.tracker import classify_email
        result = classify_email(PHONE_SCREEN_EMAIL, JOB)

    assert result["event_type"] == "unknown"
    assert result["confidence"] == 0
    assert result["needs_reply"] is False


def test_update_notion_status_calls_pages_update():
    """update_notion_status() calls notion_client.pages.update with correct Status."""
    mock_client = MagicMock()
    with patch("apps.job_engine.tracker._get_notion_client", return_value=mock_client):
        from apps.job_engine.tracker import update_notion_status
        update_notion_status(JOB, "Phone Screen")

    mock_client.pages.update.assert_called_once()
    call_kwargs = mock_client.pages.update.call_args[1]
    assert call_kwargs["page_id"] == "page-abc"
    assert call_kwargs["properties"]["Status"]["select"]["name"] == "Phone Screen"
