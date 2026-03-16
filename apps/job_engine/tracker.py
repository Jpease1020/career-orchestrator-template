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
      2. Sender name fuzzy match — normalized company is substring of normalized
         sender name, or difflib ratio ≥ 0.75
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

            # Strategy 2: sender display name match
            if sender_name:
                norm_sender = re.sub(r"[^a-z0-9]", "", sender_name)
                # Substring check: company name appears within sender name
                if norm_company in norm_sender:
                    matches.append({"email": email, "job": job})
                    continue
                # Fallback: difflib ratio on space-preserved versions
                norm_sender_spaced = re.sub(r"[^a-z0-9 ]", "", sender_name)
                norm_company_spaced = re.sub(r"[^a-z0-9 ]", "", job.get("company", "").lower())
                ratio = difflib.SequenceMatcher(
                    None, norm_sender_spaced, norm_company_spaced
                ).ratio()
                if ratio >= 0.75:
                    matches.append({"email": email, "job": job})

    log.info("Email matcher: %d emails × %d jobs → %d matches", len(emails), len(jobs), len(matches))
    return matches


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
    # No-downgrade guard: skip if new_status is behind current status in _STATUS_ORDER
    current_status = job.get("status", "New")
    current_rank = _STATUS_ORDER.index(current_status) if current_status in _STATUS_ORDER else 0
    new_rank = _STATUS_ORDER.index(new_status) if new_status in _STATUS_ORDER else 0
    if new_rank < current_rank:
        log.info(
            "Skipping downgrade for %s: %s → %s",
            job.get("company"), current_status, new_status,
        )
        return False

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


# ── Module-level import for patching in tests ────────────────────────────────
# fetch_emails is imported here so tests can patch apps.job_engine.tracker.fetch_emails
from packages.connectors.gmail import fetch_emails  # noqa: E402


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
    import apps.job_engine.deduper as deduper

    result = TrackingResult()

    if not config.tracker_enabled:
        log.info("Tracker disabled (tracker.enabled=false in config)")
        return result

    # 1. Load tracked jobs
    jobs = deduper.get_tracked_jobs()
    result.total_tracked = len(jobs)
    if not jobs:
        log.info("Tracker: no tracked jobs found — skipping")
        return result

    # 2. Fetch recent emails (hours → Gmail newer_than query)
    hours = config.tracker_lookback_hours
    gmail_query = f"newer_than:{max(1, hours // 24)}d -category:promotions -category:social"
    emails = fetch_emails(gmail_query, max_results=100)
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
                deduper.record_email_activity(job["id"])
            result.auto_updated.append(enriched)
            if needs_reply and urgency == "today":
                result.needs_reply.append(enriched)

        elif confidence >= 60:
            result.review_these.append(enriched)
            if needs_reply and urgency == "today":
                result.needs_reply.append(enriched)

        # < 60 confidence: ignore silently

    # 5. Build notion_statuses map for staleness check
    # Approximate from updates made this run + conservative defaults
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
