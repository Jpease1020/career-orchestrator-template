"""Tests for URL extraction from Gmail job emails."""

from apps.job_engine.ingestor import _extract_apply_url


def test_extract_apply_url_prefers_indeed_click_link():
    subject = "Senior AI Full Stack Engineer at AmeriSave Mortgage Corp."
    body = """
Hi Justin,
Apply now:
https://www.indeed.com/pagead/clk/dl?from=jobi2a_multijob-en-US_email&jrtk=abc
Terms:
https://www.indeed.com/legal?hl=en#tos
"""
    url = _extract_apply_url(subject, body)
    assert "indeed.com/pagead/clk" in url


def test_extract_apply_url_prefers_wellfound_job_link():
    subject = "New jobs: Staff Full Stack Engineer, Mobile Platform"
    body = """
https://angel.co
https://wellfound.com/jobs?job_listing_slug=3933994-staff-full-stack-engineer-mobile-platform
https://wellfound.com/jobs?job_listing_slug=3915724-senior-full-stack-engineer-mobile-platform
"""
    url = _extract_apply_url(subject, body)
    assert "wellfound.com/jobs?job_listing_slug=" in url


def test_extract_apply_url_handles_linkedin_job_page():
    subject = "LinkedIn Job Alert"
    body = "View job: https://www.linkedin.com/jobs/view/1234567890/"
    url = _extract_apply_url(subject, body)
    assert url == "https://www.linkedin.com/jobs/view/1234567890/"


def test_extract_apply_url_returns_empty_when_no_job_url():
    subject = "FYI"
    body = "https://www.indeed.com/legal?hl=en#tos https://support.indeed.com/hc/en-us"
    assert _extract_apply_url(subject, body) == ""
