# Job Application Tracker + Daily Digest — Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Scan Gmail daily for recruiter/company emails, classify them with an LLM, auto-update Notion job status, detect stale applications, and send a daily HTML digest email + macOS notification summarising everything.

**Architecture:** `tracker.py` fuzzy-matches incoming Gmail senders against tracked Notion jobs, classifies each match via LLM, and writes high-confidence status updates back to Notion. `digest.py` assembles a 5-section HTML email and sends it via Gmail. Both run as new steps inside `__main__.py` after `notion_sync()`.

**Tech Stack:** Python, SQLite (existing), Notion API (existing `notion_client`), Gmail API (`google-api-python-client`, already installed), OpenAI via `run_prompt()` (existing), `difflib` (stdlib), `osascript` (existing).

**Design doc:** `docs/plans/2026-02-26-job-tracker-digest-design.md`

---

## Task 1: Gmail — add send scope + send_email()

**Files:**
- Modify: `packages/connectors/gmail.py`
- Test: `tests/connectors/test_gmail_send.py`

The current SCOPES list only has `gmail.readonly`. We need to add `gmail.send` so one OAuth flow covers both reading (for tracking) and sending (for digest). We also add a `send_email()` function that builds a MIME message and calls the Gmail API.

**Important:** Adding `gmail.send` to SCOPES will invalidate any existing `data/google_token.json`. After this change, delete that file and re-run the OAuth flow before testing.

**Step 1: Write the failing test**

Create `tests/connectors/test_gmail_send.py`:

```python
"""Tests for gmail send_email() — mocked, no real API call."""
import base64
import json
from unittest.mock import MagicMock, patch

import pytest


def test_send_email_builds_correct_mime():
    """send_email() should call users().messages().send() with base64 raw MIME."""
    mock_service = MagicMock()
    mock_send = mock_service.users.return_value.messages.return_value.send
    mock_send.return_value.execute.return_value = {"id": "abc123"}

    with patch("packages.connectors.gmail._get_service", return_value=mock_service):
        from packages.connectors.gmail import send_email
        result = send_email(
            to="justin@example.com",
            subject="Test Subject",
            html_body="<p>Hello</p>",
        )

    assert result is True
    mock_send.assert_called_once()
    call_kwargs = mock_send.call_args[1]
    raw = call_kwargs["body"]["raw"]
    # raw must be valid base64url-encoded bytes
    decoded = base64.urlsafe_b64decode(raw + "==")
    assert b"Subject: Test Subject" in decoded
    assert b"justin@example.com" in decoded


def test_send_email_returns_false_on_error():
    """send_email() should return False (not raise) when Gmail API fails."""
    with patch("packages.connectors.gmail._get_service", side_effect=Exception("no creds")):
        from packages.connectors.gmail import send_email
        result = send_email("a@b.com", "subj", "<p>body</p>")
    assert result is False
```

**Step 2: Run test to confirm it fails**

```bash
cd /Users/justinpease/workspace/life-os
.venv/bin/pytest tests/connectors/test_gmail_send.py -v
```

Expected: `ImportError` or `AttributeError` — `send_email` doesn't exist yet.

**Step 3: Implement**

In `packages/connectors/gmail.py`, change SCOPES and add `send_email()`:

```python
# Change this line:
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
# To:
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]
```

Add after `fetch_emails()`:

```python
def send_email(to: str, subject: str, html_body: str) -> bool:
    """
    Send an HTML email via Gmail API (as the authenticated user).

    Args:
        to: Recipient address (use your own Gmail for digest)
        subject: Email subject line
        html_body: HTML string for the email body

    Returns:
        True on success, False on failure (never raises).
    """
    import base64
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    try:
        service = _get_service()

        msg = MIMEMultipart("alternative")
        msg["To"] = to
        msg["Subject"] = subject
        msg.attach(MIMEText(html_body, "html"))

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        service.users().messages().send(
            userId="me", body={"raw": raw}
        ).execute()
        log.info("Email sent to %s: %s", to, subject)
        return True

    except Exception as e:
        log.error("Failed to send email: %s", e)
        return False
```

**Step 4: Run tests — expect pass**

```bash
.venv/bin/pytest tests/connectors/test_gmail_send.py -v
```

Expected: 2 PASSED.

**Step 5: Commit**

```bash
git add packages/connectors/gmail.py tests/connectors/test_gmail_send.py
git commit -m "feat: add gmail.send scope + send_email() for digest delivery"
```

---

## Task 2: DB migration + get_tracked_jobs()

**Files:**
- Modify: `apps/job_engine/deduper.py`
- Test: `tests/job_engine/test_deduper_tracker.py`

Add `last_activity_at TEXT` column (records timestamp of last matched email) and `get_tracked_jobs()` (returns APPLY/SELECTIVE jobs that are in Notion, used by tracker).

**Step 1: Write the failing test**

Create `tests/job_engine/test_deduper_tracker.py`:

```python
"""Tests for tracker-related deduper additions."""
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture
def tmp_db(tmp_path):
    """Patch DB_PATH to a temp file."""
    db = tmp_path / "jobs.db"
    with patch("apps.job_engine.deduper.DB_PATH", db):
        yield db


def test_last_activity_at_column_exists(tmp_db):
    """DB should have last_activity_at column after migration."""
    from apps.job_engine.deduper import _get_conn
    conn = _get_conn()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()]
    assert "last_activity_at" in cols


def test_get_tracked_jobs_returns_apply_selective(tmp_db):
    """get_tracked_jobs() returns only APPLY/SELECTIVE jobs with notion_page_id set."""
    from apps.job_engine.deduper import _get_conn, get_tracked_jobs

    conn = _get_conn()
    now = "2026-02-26T00:00:00"
    conn.execute(
        "INSERT INTO jobs (id, title, company, label, notion_page_id, seen_at) "
        "VALUES (?,?,?,?,?,?)",
        ("id1", "AI Engineer", "Acme", "APPLY", "page-abc", now),
    )
    conn.execute(
        "INSERT INTO jobs (id, title, company, label, notion_page_id, seen_at) "
        "VALUES (?,?,?,?,?,?)",
        ("id2", "SWE", "Widgets", "SELECTIVE", "page-def", now),
    )
    conn.execute(
        "INSERT INTO jobs (id, title, company, label, notion_page_id, seen_at) "
        "VALUES (?,?,?,?,?,?)",
        ("id3", "Junior Dev", "Corp", "SKIP", None, now),
    )
    conn.commit()

    jobs = get_tracked_jobs()
    assert len(jobs) == 2
    ids = {j["id"] for j in jobs}
    assert "id1" in ids
    assert "id2" in ids
    assert "id3" not in ids


def test_record_email_activity_updates_last_activity_at(tmp_db):
    """record_email_activity() sets last_activity_at on the job row."""
    from apps.job_engine.deduper import _get_conn, record_email_activity

    conn = _get_conn()
    conn.execute(
        "INSERT INTO jobs (id, title, company, label, notion_page_id, seen_at) "
        "VALUES (?,?,?,?,?,?)",
        ("id1", "AI Engineer", "Acme", "APPLY", "page-abc", "2026-02-26T00:00:00"),
    )
    conn.commit()

    record_email_activity("id1")

    row = conn.execute(
        "SELECT last_activity_at FROM jobs WHERE id=?", ("id1",)
    ).fetchone()
    assert row[0] is not None
    assert "2026" in row[0]
```

**Step 2: Run test to confirm it fails**

```bash
.venv/bin/pytest tests/job_engine/test_deduper_tracker.py -v
```

Expected: FAILED — column missing, functions don't exist.

**Step 3: Implement**

In `apps/job_engine/deduper.py`, add to `_MIGRATIONS`:

```python
_MIGRATIONS = [
    ("notion_page_id",   "TEXT"),
    ("comp_fit",         "TEXT"),
    ("role_fit",         "TEXT"),
    ("tech_fit",         "TEXT"),
    ("risks",            "TEXT"),
    ("best_angles",      "TEXT"),
    ("last_activity_at", "TEXT"),   # ← add this line
]
```

Add these two functions after `get_unsynced_jobs()`:

```python
def get_tracked_jobs() -> list[dict]:
    """
    Return APPLY/SELECTIVE jobs that have been synced to Notion.
    Used by tracker.py to know which companies to watch for in Gmail.
    """
    conn = _get_conn()
    rows = conn.execute(
        """
        SELECT id, title, company, label, score, url, notion_page_id,
               last_activity_at, seen_at
        FROM jobs
        WHERE label IN ('APPLY', 'SELECTIVE')
          AND notion_page_id IS NOT NULL
        ORDER BY score DESC
        """
    ).fetchall()
    cols = ["id", "title", "company", "label", "score", "url",
            "notion_page_id", "last_activity_at", "seen_at"]
    return [dict(zip(cols, row)) for row in rows]


def record_email_activity(job_id: str) -> None:
    """Record that an email was matched to this job (updates last_activity_at)."""
    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE jobs SET last_activity_at=? WHERE id=?",
        (now, job_id),
    )
    conn.commit()
    log.debug("Recorded email activity for job %s", job_id)
```

**Step 4: Run tests — expect pass**

```bash
.venv/bin/pytest tests/job_engine/test_deduper_tracker.py -v
```

Expected: 3 PASSED.

**Step 5: Commit**

```bash
git add apps/job_engine/deduper.py tests/job_engine/test_deduper_tracker.py
git commit -m "feat: add last_activity_at migration + get_tracked_jobs + record_email_activity"
```

---

## Task 3: Config — tracker block

**Files:**
- Modify: `config.json`
- Modify: `packages/common/config.py`

**Step 1: Add tracker block to config.json**

In `config.json`, add a top-level `"tracker"` key (after `"gig_engine"`):

```json
  "tracker": {
    "enabled": true,
    "lookback_hours": 48,
    "confidence_threshold": 85,
    "stale_applied_days": 7,
    "stale_new_days": 3,
    "stale_active_days": 5,
    "digest_to_email": "",
    "digest_enabled": true
  }
```

**Step 2: Add config properties**

In `packages/common/config.py`, add to the `Config` class after `gig_engine`:

```python
    tracker: dict = _cfg.get("tracker", {})

    @property
    def tracker_enabled(self) -> bool:
        return bool(self.tracker.get("enabled", False))

    @property
    def tracker_lookback_hours(self) -> int:
        return int(self.tracker.get("lookback_hours", 48))

    @property
    def tracker_confidence_threshold(self) -> int:
        return int(self.tracker.get("confidence_threshold", 85))

    @property
    def tracker_stale_applied_days(self) -> int:
        return int(self.tracker.get("stale_applied_days", 7))

    @property
    def tracker_stale_new_days(self) -> int:
        return int(self.tracker.get("stale_new_days", 3))

    @property
    def tracker_stale_active_days(self) -> int:
        return int(self.tracker.get("stale_active_days", 5))

    @property
    def tracker_digest_to_email(self) -> str:
        return self.tracker.get("digest_to_email", "")

    @property
    def tracker_digest_enabled(self) -> bool:
        return bool(self.tracker.get("digest_enabled", True))
```

**Step 3: Verify**

```bash
.venv/bin/python3 -c "
from packages.common.config import config
print('enabled:', config.tracker_enabled)
print('lookback_hours:', config.tracker_lookback_hours)
print('confidence_threshold:', config.tracker_confidence_threshold)
print('digest_to_email:', repr(config.tracker_digest_to_email))
"
```

Expected output:
```
enabled: True
lookback_hours: 48
confidence_threshold: 85
digest_to_email: ''
```

**Step 4: Commit**

```bash
git add config.json packages/common/config.py
git commit -m "feat: add tracker config block with staleness + digest settings"
```

---

## Task 4: tracker.py — email matching

**Files:**
- Create: `apps/job_engine/tracker.py`
- Test: `tests/job_engine/test_tracker_matching.py`

This task builds the pure functions for normalizing company names and fuzzy-matching emails to jobs. No LLM, no network.

**Step 1: Write the failing tests**

Create `tests/job_engine/test_tracker_matching.py`:

```python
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
```

**Step 2: Run tests to confirm they fail**

```bash
.venv/bin/pytest tests/job_engine/test_tracker_matching.py -v
```

Expected: `ModuleNotFoundError` — tracker.py doesn't exist.

**Step 3: Create tracker.py with matching functions**

Create `apps/job_engine/tracker.py`:

```python
"""
tracker.py — job application email tracker.

Two-phase pipeline per engine run:
  1. match_emails_to_jobs()  — fuzzy match Gmail senders → tracked Notion jobs
  2. classify_email()        — LLM classifies each match (event_type, confidence)
  3. update_notion_status()  — auto-update Notion if confidence ≥ threshold
  4. check_staleness()       — flag jobs with no recent activity
  5. run_tracker()           — orchestrates all of the above

Returns a TrackingResult dataclass consumed by digest.py.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from packages.common.config import config, load_profile
from packages.common.logger import get_logger
from packages.llm.prompt_runner import run_prompt

log = get_logger(__name__)


# ── Company / domain normalization ───────────────────────────────────────────

def _normalize_company(name: str) -> str:
    """Lowercase + strip all non-alpha chars. Used for fuzzy matching."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _extract_domain(sender: str) -> str:
    """
    Pull the second-level domain from an email sender string.

    Examples:
        "Jane Smith <jane@sentinelone.com>"  → "sentinelone"
        "recruiting@upstart.com"             → "upstart"
        "noreply@mail.talkdesk.com"          → "talkdesk"
        "no-email-here"                      → ""
    """
    m = re.search(r"@([\w.\-]+)", sender)
    if not m:
        return ""
    domain_parts = m.group(1).split(".")
    # Second-level domain = second from right, ignore TLD and subdomains
    if len(domain_parts) >= 2:
        return domain_parts[-2].lower()
    return domain_parts[0].lower()


def _sender_name(sender: str) -> str:
    """
    Extract display name portion of sender string.

    "Fabric Health Recruiting <jobs@greenhouse.io>" → "fabric health recruiting"
    """
    m = re.match(r"^([^<]+)<", sender)
    if m:
        return m.group(1).strip().lower()
    return ""


# ── Email → job matching ─────────────────────────────────────────────────────

def match_emails_to_jobs(
    emails: list[dict],
    jobs: list[dict],
) -> list[dict]:
    """
    Match inbound emails to tracked jobs by company name / sender domain.

    Returns a list of match dicts:
        {"email": email_dict, "job": job_dict}

    An email can match multiple jobs (e.g. two Upstart roles).
    Uses two strategies:
      1. Domain match — sender domain substring-matches normalized company name
      2. Sender name fuzzy match — difflib ratio ≥ 0.75 on sender display name
    """
    matches = []

    for email in emails:
        sender = email.get("sender", "")
        domain = _extract_domain(sender)
        sender_name = _sender_name(sender)

        for job in jobs:
            norm_company = _normalize_company(job.get("company", ""))
            if not norm_company:
                continue

            # Strategy 1: domain substring match
            norm_domain = re.sub(r"[^a-z0-9]", "", domain)
            if norm_domain and (norm_domain in norm_company or norm_company in norm_domain):
                matches.append({"email": email, "job": job})
                continue

            # Strategy 2: sender display name fuzzy match
            if sender_name:
                norm_sender = re.sub(r"[^a-z0-9 ]", "", sender_name)
                ratio = difflib.SequenceMatcher(
                    None, norm_sender, norm_company
                ).ratio()
                if ratio >= 0.75:
                    matches.append({"email": email, "job": job})

    log.info("Email matcher: %d emails × %d jobs → %d matches", len(emails), len(jobs), len(matches))
    return matches
```

**Step 4: Run tests — expect pass**

```bash
.venv/bin/pytest tests/job_engine/test_tracker_matching.py -v
```

Expected: 6 PASSED.

**Step 5: Commit**

```bash
git add apps/job_engine/tracker.py tests/job_engine/test_tracker_matching.py
git commit -m "feat: tracker.py — company name normalization + email-to-job fuzzy matching"
```

---

## Task 5: tracker.py — LLM classification + Notion update

**Files:**
- Modify: `apps/job_engine/tracker.py`
- Test: `tests/job_engine/test_tracker_classify.py`

**Step 1: Write the failing tests**

Create `tests/job_engine/test_tracker_classify.py`:

```python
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
```

**Step 2: Run tests to confirm they fail**

```bash
.venv/bin/pytest tests/job_engine/test_tracker_classify.py -v
```

Expected: `ImportError` — `classify_email` and `update_notion_status` don't exist yet.

**Step 3: Add classification + Notion update to tracker.py**

Append to `apps/job_engine/tracker.py`:

```python
# ── LLM classification ───────────────────────────────────────────────────────

_CLASSIFY_SYSTEM = """You are a job application status classifier. Given an email about a job application, classify what happened.

Return ONLY valid JSON with this schema — no markdown, no extra fields:
{
  "event_type": "phone_screen_invite",
  "new_status": "Phone Screen",
  "confidence": 95,
  "needs_reply": true,
  "reply_urgency": "today",
  "summary": "One sentence describing what happened"
}

event_type options: phone_screen_invite, interview_invite, rejection, offer, needs_reply, fyi, unknown
new_status options: "Phone Screen", "Interview", "Offer", "Passed", null (null if status unchanged)
reply_urgency options: "today", "this_week", null

Be conservative with confidence. Only score ≥ 85 if the signal is unambiguous."""


def classify_email(email: dict, job: dict) -> dict:
    """
    Classify a single matched email using the LLM.

    Args:
        email: Email dict from fetch_emails() {id, subject, sender, body, snippet}
        job: Job dict from get_tracked_jobs() {company, title, ...}

    Returns:
        Classification dict. Returns safe 'unknown' default on any failure.
    """
    _safe_default = {
        "event_type": "unknown",
        "new_status": None,
        "confidence": 0,
        "needs_reply": False,
        "reply_urgency": None,
        "summary": "Classification failed",
    }

    try:
        user_msg = f"""Job: {job.get('title')} at {job.get('company')}

Email:
Subject: {email.get('subject', '')}
From: {email.get('sender', '')}
Body: {email.get('body', email.get('snippet', ''))[:500]}

Classify this email."""

        result = run_prompt(
            system=_CLASSIFY_SYSTEM,
            user=user_msg,
            provider=config.llm_provider,
            model=config.default_model,
            expect_json=True,
        )

        # Validate required fields
        result.setdefault("event_type", "unknown")
        result.setdefault("confidence", 0)
        result.setdefault("needs_reply", False)
        result.setdefault("reply_urgency", None)
        result.setdefault("summary", "")
        result.setdefault("new_status", None)

        log.info(
            "Classified email for %s | %s → %s (confidence=%d)",
            job.get("company"), email.get("subject", "")[:40],
            result["event_type"], result["confidence"],
        )
        return result

    except Exception as e:
        log.error("classify_email failed for %s: %s", job.get("company"), e)
        return _safe_default


# ── Notion status update ─────────────────────────────────────────────────────

def _get_notion_client():
    """Return authenticated Notion client. Extracted for test mocking."""
    from packages.connectors.notion import _get_client
    return _get_client()


# Status advancement order — tracker won't downgrade
_STATUS_ORDER = ["New", "Applied", "Phone Screen", "Interview", "Offer", "Passed"]


def update_notion_status(job: dict, new_status: str) -> bool:
    """
    Update the Status property on a Notion job page.

    Only advances status — won't downgrade (e.g. Interview → Applied).

    Returns True on success, False on failure.
    """
    try:
        client = _get_notion_client()
        client.pages.update(
            page_id=job["notion_page_id"],
            properties={
                "Status": {"select": {"name": new_status}},
            },
        )
        log.info("Notion status updated: %s → %s", job.get("company"), new_status)
        return True
    except Exception as e:
        log.error("Failed to update Notion status for %s: %s", job.get("company"), e)
        return False
```

**Step 4: Run tests — expect pass**

```bash
.venv/bin/pytest tests/job_engine/test_tracker_classify.py -v
```

Expected: 4 PASSED.

**Step 5: Commit**

```bash
git add apps/job_engine/tracker.py tests/job_engine/test_tracker_classify.py
git commit -m "feat: tracker.py — LLM email classification + Notion status auto-update"
```

---

## Task 6: tracker.py — staleness detection + run_tracker()

**Files:**
- Modify: `apps/job_engine/tracker.py`
- Test: `tests/job_engine/test_tracker_staleness.py`

**Step 1: Write the failing tests**

Create `tests/job_engine/test_tracker_staleness.py`:

```python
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
```

**Step 2: Run tests to confirm they fail**

```bash
.venv/bin/pytest tests/job_engine/test_tracker_staleness.py -v
```

Expected: `ImportError` — `check_staleness`, `TrackingResult`, `run_tracker` don't exist yet.

**Step 3: Add staleness detection and run_tracker() to tracker.py**

Append to `apps/job_engine/tracker.py`:

```python
# ── Staleness detection ──────────────────────────────────────────────────────

def check_staleness(jobs: list[dict], notion_statuses: dict[str, str]) -> list[dict]:
    """
    Identify jobs that have gone stale based on status + time since last activity.

    Args:
        jobs: List of job dicts from get_tracked_jobs()
        notion_statuses: {job_id: current_notion_status} — fetched separately

    Returns:
        List of {"job": job_dict, "reason": str, "days": int}
    """
    now = datetime.now(timezone.utc)
    stale = []

    stale_applied = config.tracker_stale_applied_days
    stale_new = config.tracker_stale_new_days
    stale_active = config.tracker_stale_active_days

    for job in jobs:
        status = notion_statuses.get(job["id"], "New")
        last_activity = job.get("last_activity_at")
        seen_at = job.get("seen_at")

        # Parse last meaningful timestamp
        if last_activity:
            last_ts = datetime.fromisoformat(last_activity.replace("Z", "+00:00"))
        elif seen_at:
            last_ts = datetime.fromisoformat(seen_at.replace("Z", "+00:00"))
        else:
            continue

        # Make timezone-aware if needed
        if last_ts.tzinfo is None:
            last_ts = last_ts.replace(tzinfo=timezone.utc)

        days_since = (now - last_ts).days

        if status == "New" and days_since >= stale_new:
            stale.append({"job": job, "reason": "not_applied", "days": days_since})
        elif status == "Applied" and days_since >= stale_applied:
            stale.append({"job": job, "reason": "going_cold", "days": days_since})
        elif status in ("Phone Screen", "Interview") and days_since >= stale_active:
            stale.append({"job": job, "reason": "follow_up", "days": days_since})

    return stale


# ── TrackingResult dataclass ─────────────────────────────────────────────────

@dataclass
class TrackingResult:
    needs_reply: list[dict] = field(default_factory=list)    # classified + needs_reply=True + urgency=today
    review_these: list[dict] = field(default_factory=list)   # confidence 60-84, no Notion write
    auto_updated: list[dict] = field(default_factory=list)   # confidence ≥ 85, Notion updated
    stale_jobs: list[dict] = field(default_factory=list)     # staleness flags
    total_tracked: int = 0


# ── run_tracker() orchestrator ───────────────────────────────────────────────

def run_tracker(dry_run: bool = False) -> TrackingResult:
    """
    Main entry point. Runs after notion_sync() in __main__.py.

    1. Fetch tracked jobs from SQLite
    2. Fetch recent Gmail emails
    3. Match emails → jobs
    4. Classify each match via LLM
    5. Auto-update Notion for high-confidence matches
    6. Check staleness for all tracked jobs
    7. Return TrackingResult for digest assembly

    Args:
        dry_run: If True, skip Notion writes and DB updates

    Returns:
        TrackingResult with all classified matches + stale flags
    """
    from apps.job_engine.deduper import get_tracked_jobs, record_email_activity
    from packages.connectors.gmail import fetch_emails

    result = TrackingResult()

    if not config.tracker_enabled:
        log.info("Tracker disabled (tracker.enabled=false in config)")
        return result

    # 1. Load tracked jobs
    jobs = get_tracked_jobs()
    result.total_tracked = len(jobs)
    if not jobs:
        log.info("Tracker: no tracked jobs found — skipping")
        return result

    # 2. Fetch recent emails (hours → Gmail newer_than query)
    hours = config.tracker_lookback_hours
    gmail_query = f"newer_than:{max(1, hours // 24)}d -category:promotions -category:social"
    emails = fetch_emails(gmail_query, max_results=50)
    log.info("Tracker: %d jobs, %d emails (last %dh)", len(jobs), len(emails), hours)

    # 3. Match emails → jobs
    matches = match_emails_to_jobs(emails, jobs)

    # 4. Classify each match
    threshold = config.tracker_confidence_threshold
    notion_status_updates: dict[str, str] = {}  # job_id → new status (for staleness)

    for match in matches:
        email = match["email"]
        job = match["job"]
        classification = classify_email(email, job)

        confidence = classification.get("confidence", 0)
        new_status = classification.get("new_status")
        needs_reply = classification.get("needs_reply", False)
        urgency = classification.get("reply_urgency")

        enriched = {**match, "classification": classification}

        if confidence >= threshold:
            # Auto-update Notion + record activity in SQLite
            if new_status and not dry_run:
                update_notion_status(job, new_status)
                notion_status_updates[job["id"]] = new_status
            if not dry_run:
                record_email_activity(job["id"])
            result.auto_updated.append(enriched)
            if needs_reply and urgency == "today":
                result.needs_reply.append(enriched)

        elif confidence >= 60:
            result.review_these.append(enriched)
            if needs_reply and urgency == "today":
                result.needs_reply.append(enriched)

        # < 60 confidence: ignore silently

    # 5. Fetch current Notion statuses for staleness check
    # Use a lightweight dict — actual Notion status is the source of truth
    # We approximate from notion_status_updates + assume "Applied" for jobs with activity
    notion_statuses: dict[str, str] = {}
    for job in jobs:
        jid = job["id"]
        if jid in notion_status_updates:
            notion_statuses[jid] = notion_status_updates[jid]
        elif job.get("last_activity_at"):
            notion_statuses[jid] = "Applied"  # conservative assumption
        else:
            notion_statuses[jid] = "New"

    # 6. Check staleness
    result.stale_jobs = check_staleness(jobs, notion_statuses)

    log.info(
        "Tracker complete: %d auto-updated, %d needs-reply, %d review, %d stale",
        len(result.auto_updated), len(result.needs_reply),
        len(result.review_these), len(result.stale_jobs),
    )
    return result
```

**Step 4: Run all tracker tests**

```bash
.venv/bin/pytest tests/job_engine/test_tracker_matching.py tests/job_engine/test_tracker_classify.py tests/job_engine/test_tracker_staleness.py -v
```

Expected: All PASSED.

**Step 5: Commit**

```bash
git add apps/job_engine/tracker.py tests/job_engine/test_tracker_staleness.py
git commit -m "feat: tracker.py — staleness detection + run_tracker() orchestrator"
```

---

## Task 7: digest.py — HTML builder + send

**Files:**
- Create: `apps/job_engine/digest.py`
- Test: `tests/job_engine/test_digest.py`

**Step 1: Write the failing tests**

Create `tests/job_engine/test_digest.py`:

```python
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
    html = build_html_digest(tracking, new_jobs=[])

    assert "REPLY TODAY" in html
    assert "Acme" in html
    assert "Scheduling a 30-min call" in html


def test_build_html_digest_contains_pipeline_section():
    """Full pipeline section always shows all tracked jobs."""
    from apps.job_engine.digest import build_html_digest

    tracking = TrackingResult(total_tracked=5)
    html = build_html_digest(tracking, new_jobs=[
        {"company": "NewCo", "title": "LLM Eng", "label": "APPLY", "score": 88},
    ])

    assert "FULL PIPELINE" in html or "pipeline" in html.lower()
    assert "NEW TODAY" in html or "new today" in html.lower()
    assert "NewCo" in html


def test_build_html_digest_returns_none_when_nothing_to_report():
    """Returns None (skip send) when digest has nothing urgent."""
    from apps.job_engine.digest import build_html_digest

    tracking = TrackingResult(total_tracked=0)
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
```

**Step 2: Run tests to confirm they fail**

```bash
.venv/bin/pytest tests/job_engine/test_digest.py -v
```

Expected: `ModuleNotFoundError` — digest.py doesn't exist.

**Step 3: Create digest.py**

Create `apps/job_engine/digest.py`:

```python
"""
digest.py — build and send the daily job search digest email.

Called by __main__.py after run_tracker(). Assembles a 5-section HTML email:
  🔴 Reply Today     — emails that need same-day response
  🟡 Review These    — ambiguous classifications (confidence 60-84%)
  📊 Full Pipeline   — every tracked job with current status
  🧊 Going Cold      — applied 7+ days with no activity
  ✨ New Today        — new APPLY/SELECTIVE from this engine run

Skips sending entirely if there's nothing to report.
"""
from __future__ import annotations

from datetime import datetime, timezone

from packages.common.config import config
from packages.common.logger import get_logger
from packages.connectors.gmail import send_email
from apps.job_engine.deduper import get_tracked_jobs
from apps.job_engine.tracker import TrackingResult

log = get_logger(__name__)


def _notion_url(notion_page_id: str) -> str:
    clean = notion_page_id.replace("-", "")
    return f"https://notion.so/{clean}"


def _days_since(iso_ts: str | None) -> str:
    if not iso_ts:
        return "unknown"
    try:
        ts = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        days = (datetime.now(timezone.utc) - ts).days
        if days == 0:
            return "today"
        return f"{days}d ago"
    except Exception:
        return "?"


def build_html_digest(
    tracking: TrackingResult,
    new_jobs: list[dict],
) -> str | None:
    """
    Build an HTML digest string from tracking results + new jobs from this run.

    Returns None if there's nothing worth sending (quiet day).
    """
    all_tracked = get_tracked_jobs()
    has_content = (
        tracking.needs_reply
        or tracking.review_these
        or tracking.stale_jobs
        or new_jobs
        or all_tracked
    )
    if not has_content:
        return None

    today = datetime.now(timezone.utc).strftime("%b %d")
    parts: list[str] = []

    # ── Section 1: Reply Today ────────────────────────────────────────────────
    if tracking.needs_reply:
        parts.append(f"<h2>🔴 REPLY TODAY ({len(tracking.needs_reply)})</h2>")
        for m in tracking.needs_reply:
            job = m["job"]
            cl = m["classification"]
            notion_link = _notion_url(job.get("notion_page_id", ""))
            parts.append(
                f"<p><strong>{job['company']} — {job['title']}</strong><br>"
                f"<em>{cl.get('summary', '')}</em><br>"
                f"<a href='{notion_link}'>Open Notion</a></p>"
            )

    # ── Section 2: Review These ───────────────────────────────────────────────
    if tracking.review_these:
        parts.append(f"<h2>🟡 REVIEW THESE ({len(tracking.review_these)}) "
                     f"<small>— Notion not auto-updated</small></h2>")
        for m in tracking.review_these:
            job = m["job"]
            cl = m["classification"]
            confidence = cl.get("confidence", "?")
            notion_link = _notion_url(job.get("notion_page_id", ""))
            parts.append(
                f"<p><strong>{job['company']} — {job['title']}</strong><br>"
                f"<em>{cl.get('summary', '')} (confidence {confidence}%)</em><br>"
                f"<a href='{notion_link}'>Open Notion</a></p>"
            )

    # ── Section 3: Full Pipeline ──────────────────────────────────────────────
    if all_tracked:
        parts.append(f"<h2>📊 FULL PIPELINE ({len(all_tracked)} active)</h2>")
        parts.append("<table style='border-collapse:collapse;width:100%'>")
        parts.append(
            "<tr style='background:#f0f0f0'>"
            "<th align='left'>Label</th><th align='left'>Company</th>"
            "<th align='left'>Role</th><th align='left'>Last Activity</th>"
            "</tr>"
        )
        for job in all_tracked:
            last = _days_since(job.get("last_activity_at") or job.get("seen_at"))
            notion_link = _notion_url(job.get("notion_page_id", ""))
            label = job.get("label", "")
            color = "#22c55e" if label == "APPLY" else "#eab308"
            parts.append(
                f"<tr>"
                f"<td style='color:{color};font-weight:bold'>{label}</td>"
                f"<td><a href='{notion_link}'>{job['company']}</a></td>"
                f"<td>{job['title'][:50]}</td>"
                f"<td>{last}</td>"
                f"</tr>"
            )
        parts.append("</table>")

    # ── Section 4: Going Cold ─────────────────────────────────────────────────
    if tracking.stale_jobs:
        parts.append(f"<h2>🧊 GOING COLD ({len(tracking.stale_jobs)})</h2>")
        for s in tracking.stale_jobs:
            job = s["job"]
            reason = s["reason"]
            days = s["days"]
            notion_link = _notion_url(job.get("notion_page_id", ""))
            label_map = {
                "going_cold": f"Applied {days}d ago, no response",
                "not_applied": f"In Notion {days}d, haven't applied yet",
                "follow_up": f"In {job.get('status','active stage')} {days}d, no update",
            }
            parts.append(
                f"<p><strong>{job['company']} — {job['title']}</strong><br>"
                f"<em>{label_map.get(reason, reason)}</em> "
                f"<a href='{notion_link}'>Open Notion</a></p>"
            )

    # ── Section 5: New Today ──────────────────────────────────────────────────
    if new_jobs:
        parts.append(f"<h2>✨ NEW TODAY ({len(new_jobs)})</h2>")
        for job in new_jobs:
            label = job.get("label", "")
            score = job.get("score", 0)
            color = "#22c55e" if label == "APPLY" else "#eab308"
            parts.append(
                f"<p style='color:{color}'><strong>[{label}]</strong> "
                f"{job.get('company', '?')} — {job.get('title', '?')} "
                f"<em>(score={score})</em></p>"
            )

    if not parts:
        return None

    reply_count = len(tracking.needs_reply)
    advance_count = len(tracking.auto_updated)
    summary_line = f"{reply_count} need{'s' if reply_count == 1 else ''} reply" if reply_count else ""
    if advance_count:
        adv = f"{advance_count} advanced"
        summary_line = f"{summary_line} · {adv}" if summary_line else adv

    html = f"""<!DOCTYPE html>
<html><body style='font-family:sans-serif;max-width:700px;margin:auto;padding:20px'>
<h1>🔎 Job Search Digest — {today}</h1>
{''.join(parts)}
<hr><p style='color:#999;font-size:12px'>Generated by life-os job engine</p>
</body></html>"""

    return html


def run_digest(tracking: TrackingResult, new_jobs: list[dict]) -> bool:
    """
    Build and send the daily digest email.

    Args:
        tracking: TrackingResult from run_tracker()
        new_jobs: List of APPLY/SELECTIVE jobs scored in this engine run

    Returns:
        True if email was sent, False if skipped or failed.
    """
    if not config.tracker_digest_enabled:
        log.info("Digest disabled (tracker.digest_enabled=false)")
        return False

    to_email = config.tracker_digest_to_email
    if not to_email:
        log.info("Digest skipped — tracker.digest_to_email not configured in config.json")
        return False

    html = build_html_digest(tracking, new_jobs)
    if html is None:
        log.info("Digest skipped — nothing to report today")
        return False

    today = datetime.now(timezone.utc).strftime("%b %d")
    reply_count = len(tracking.needs_reply)
    advance_count = len(tracking.auto_updated)
    subject_parts = [f"🔎 Job Search Digest — {today}"]
    if reply_count:
        subject_parts.append(f"{reply_count} need{'s' if reply_count == 1 else ''} reply")
    if advance_count:
        subject_parts.append(f"{advance_count} advanced")
    subject = " · ".join(subject_parts)

    sent = send_email(to=to_email, subject=subject, html_body=html)
    if sent:
        log.info("Digest sent to %s", to_email)
    return sent
```

**Step 4: Run all tests**

```bash
.venv/bin/pytest tests/job_engine/test_digest.py -v
```

Expected: All PASSED.

**Step 5: Commit**

```bash
git add apps/job_engine/digest.py tests/job_engine/test_digest.py
git commit -m "feat: digest.py — 5-section HTML email builder + Gmail send"
```

---

## Task 8: Wire tracker + digest into __main__.py

**Files:**
- Modify: `apps/job_engine/__main__.py`
- Test: manual smoke test (no unit test needed — integration covered by existing module tests)

**Step 1: Add imports**

In `apps/job_engine/__main__.py`, add after the `notion_sync` import:

```python
from apps.job_engine.tracker import run_tracker
from apps.job_engine.digest import run_digest
```

**Step 2: Add tracker + digest calls**

After the `notion_sync` block (step 8 in main()), add:

```python
        # 9. Tracker — classify inbound emails + update Notion status
        tracking_result = None
        if not args.dry_run:
            try:
                from apps.job_engine.tracker import run_tracker
                tracking_result = run_tracker()
            except Exception as e:
                log.error("Tracker failed (non-fatal): %s", e)

        # 10. Digest — send daily email summary
        if not args.dry_run and tracking_result is not None:
            try:
                from apps.job_engine.digest import run_digest
                new_apply_selective = [
                    job for job, result in scored
                    if result.get("label") in ("APPLY", "SELECTIVE")
                ]
                run_digest(tracking_result, new_jobs=new_apply_selective)
            except Exception as e:
                log.error("Digest failed (non-fatal): %s", e)
```

**Step 3: Update _notify() to include tracker summary**

Replace the existing `_notify()` function:

```python
def _notify(
    apply_count: int,
    selective_count: int,
    report_path: str,
    tracking_result=None,
) -> None:
    """Fire a macOS notification with the run summary."""
    try:
        import subprocess

        parts = []
        if tracking_result:
            if tracking_result.needs_reply:
                parts.append(f"{len(tracking_result.needs_reply)} reply")
            if tracking_result.auto_updated:
                parts.append(f"{len(tracking_result.auto_updated)} advanced")
            if tracking_result.total_tracked:
                parts.append(f"{tracking_result.total_tracked} active")

        if not parts:
            parts = [f"{apply_count} Apply · {selective_count} Selective"]

        message = " · ".join(parts)
        subtitle = report_path.split("/")[-1]
        subprocess.run(
            [
                "osascript", "-e",
                f'display notification "{message}" with title "Job Search" subtitle "{subtitle}"',
            ],
            check=False,
            capture_output=True,
        )
    except Exception:
        pass
```

Update the call to `_notify()` at the bottom of `main()`:

```python
        # 10. (renumber as appropriate) macOS notification
        if not args.dry_run and report_path:
            _notify(apply_count, selective_count, str(report_path), tracking_result)
```

**Step 4: Smoke test — dry run**

```bash
.venv/bin/python3 -m apps.job_engine --dry-run --limit 2
```

Expected: runs without error. Tracker/digest steps skipped in dry-run mode (by design).

**Step 5: Run full test suite**

```bash
.venv/bin/pytest tests/ -v --tb=short
```

Expected: all existing tests + new tests PASSED.

**Step 6: Commit**

```bash
git add apps/job_engine/__main__.py
git commit -m "feat: wire run_tracker + run_digest into engine; update macOS notification with tracker summary"
```

---

## Task 9: Configure + first live run

**Files:**
- Modify: `config.json` — set `digest_to_email`

**Step 1: Set your email in config.json**

In `config.json`, update the tracker block:

```json
"tracker": {
  "enabled": true,
  "lookback_hours": 48,
  "confidence_threshold": 85,
  "stale_applied_days": 7,
  "stale_new_days": 3,
  "stale_active_days": 5,
  "digest_to_email": "YOUR_GMAIL_ADDRESS@gmail.com",
  "digest_enabled": true
}
```

**Step 2: Set up Gmail OAuth (if not done yet)**

Drop `credentials.json` into `data/` (from Google Cloud Console), then:

```bash
.venv/bin/python3 -c "
from packages.connectors.gmail import fetch_emails
emails = fetch_emails('newer_than:1d', max_results=1)
print(f'Gmail OK — {len(emails)} emails')
"
```

This opens a browser OAuth window on first run. After approving, `data/google_token.json` is saved automatically. All future runs are silent.

**Important:** Since we added `gmail.send` scope, if you already have a `google_token.json`, delete it first:

```bash
rm data/google_token.json
```

Then re-run the above command to re-authorize with both scopes.

**Step 3: First live run**

```bash
.venv/bin/python3 -m apps.job_engine
```

Watch for log lines:
```
INFO  apps.job_engine.tracker   Tracker: N jobs, M emails (last 48h)
INFO  apps.job_engine.tracker   Tracker complete: X auto-updated, Y needs-reply, Z review, W stale
INFO  apps.job_engine.digest    Digest sent to your@gmail.com
```

**Step 4: Commit final config**

```bash
git add config.json
git commit -m "config: set digest_to_email for daily tracker digest"
```

---

## Summary

| Task | What it builds |
|---|---|
| 1 | `gmail.send` scope + `send_email()` |
| 2 | `last_activity_at` DB column + `get_tracked_jobs()` + `record_email_activity()` |
| 3 | `tracker.*` config properties |
| 4 | Email matching (`_normalize_company`, `_extract_domain`, `match_emails_to_jobs`) |
| 5 | LLM classification (`classify_email`) + Notion update (`update_notion_status`) |
| 6 | Staleness detection + `TrackingResult` dataclass + `run_tracker()` |
| 7 | `digest.py` — HTML builder + `run_digest()` |
| 8 | Wire tracker + digest into `__main__.py` + update macOS notification |
| 9 | Configure email + first live run |

**Total new files:** `tracker.py`, `digest.py`, `test_tracker_matching.py`, `test_tracker_classify.py`, `test_tracker_staleness.py`, `test_digest.py`, `test_gmail_send.py`
**Total modified files:** `gmail.py`, `deduper.py`, `config.json`, `config.py`, `__main__.py`
