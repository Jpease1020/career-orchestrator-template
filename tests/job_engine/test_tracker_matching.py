"""Tests for email-to-job matching logic in tracker.py."""
import pytest


def test_normalize_company_strips_punctuation():
    from apps.job_engine.tracker import _normalize_company
    assert _normalize_company("iCONECT Development") == "iconectdevelopment"
    assert _normalize_company("SentinelOne") == "sentinelone"
    assert _normalize_company("Acme Corp, Inc.") == "acmecorpinc"


def test_extract_domain_from_email_sender():
    from apps.job_engine.tracker import _extract_domain
    assert _extract_domain("Jane Smith <jane@sentinelone.com>") == "sentinelone"
    assert _extract_domain("recruiting@upstart.com") == "upstart"
    assert _extract_domain("noreply@mail.talkdesk.com") == "talkdesk"
    assert _extract_domain("no-email-here") == ""


def test_match_emails_to_jobs_exact_domain():
    """Email from sentinelone.com matches job at SentinelOne."""
    from apps.job_engine.tracker import match_emails_to_jobs

    jobs = [
        {"id": "j1", "company": "SentinelOne", "title": "Staff AI Engineer", "notion_page_id": "p1"},
        {"id": "j2", "company": "Upstart", "title": "Principal SWE", "notion_page_id": "p2"},
    ]
    emails = [
        {"id": "e1", "sender": "hr@sentinelone.com", "subject": "Your application", "body": ""},
    ]

    matches = match_emails_to_jobs(emails, jobs)
    assert len(matches) == 1
    assert matches[0]["job"]["id"] == "j1"
    assert matches[0]["email"]["id"] == "e1"


def test_match_emails_to_jobs_fuzzy_sender_name():
    """Email with company name in sender field (not domain) still matches."""
    from apps.job_engine.tracker import match_emails_to_jobs

    jobs = [{"id": "j1", "company": "Fabric Health", "title": "Staff SWE AI", "notion_page_id": "p1"}]
    emails = [{"id": "e1", "sender": "Fabric Health Recruiting <jobs@greenhouse.io>", "subject": "Update", "body": ""}]

    matches = match_emails_to_jobs(emails, jobs)
    assert len(matches) == 1


def test_match_emails_to_jobs_no_match():
    """Unrelated email returns no matches."""
    from apps.job_engine.tracker import match_emails_to_jobs

    jobs = [{"id": "j1", "company": "SentinelOne", "title": "Staff AI", "notion_page_id": "p1"}]
    emails = [{"id": "e1", "sender": "newsletter@substack.com", "subject": "Weekly digest", "body": ""}]

    matches = match_emails_to_jobs(emails, jobs)
    assert len(matches) == 0


def test_match_emails_deduplicates_same_email_multiple_jobs():
    """Same email matching two jobs at the same company gets one match per job."""
    from apps.job_engine.tracker import match_emails_to_jobs

    jobs = [
        {"id": "j1", "company": "Upstart", "title": "Principal SWE", "notion_page_id": "p1"},
        {"id": "j2", "company": "Upstart", "title": "Senior SWE", "notion_page_id": "p2"},
    ]
    emails = [{"id": "e1", "sender": "talent@upstart.com", "subject": "Next steps", "body": ""}]

    matches = match_emails_to_jobs(emails, jobs)
    # Email matches both Upstart jobs — one match per job
    assert len(matches) == 2
