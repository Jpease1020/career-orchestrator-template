"""
sort_job_hunt_emails.py — Sort "Job Hunt" emails into sublabels.

Classifies every email in the "Job Hunt" label into one of three sublabels:
  - job-hunt/job-alerts  — automated alerts from Indeed, LinkedIn, Wellfound, etc.
  - job-hunt/pipeline    — real humans: recruiters, companies, hiring managers
  - job-hunt/prep        — newsletters, learning content, career prep resources

Usage:
    python scripts/sort_job_hunt_emails.py              # process last 7 days
    python scripts/sort_job_hunt_emails.py --backfill   # process ALL Job Hunt emails
    python scripts/sort_job_hunt_emails.py --dry-run    # preview without applying labels

Cron (daily at 8am):
    0 8 * * * /path/to/.venv/bin/python scripts/sort_job_hunt_emails.py >> /path/to/audit.log 2>&1
"""

import argparse
import sys
from pathlib import Path

# Add project root to path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from packages.connectors.gmail import _get_service
from packages.common.logger import get_logger

log = get_logger(__name__)

# ── Constants ────────────────────────────────────────────────────────────────

JOB_HUNT_LABEL_ID = "Label_8584258411090243509"

SUBLABEL_NAMES = {
    "job-alerts": "job-hunt/job-alerts",
    "pipeline":   "job-hunt/pipeline",
    "prep":       "job-hunt/prep",
}

JOB_ALERT_SENDERS = {
    "jobalerts-noreply@linkedin.com",
    "jobs-noreply@linkedin.com",
    "alert@indeed.com",
    "donotreply@match.indeed.com",
    "indeedapply@indeed.com",
    "team@hi.wellfound.com",
    "no-reply@indeed.com",
    "notifications-noreply@linkedin.com",
    "messaging-digest-noreply@linkedin.com",
    "messages-noreply@linkedin.com",
    "jobalert@glassdoor.com",
    "noreply@glassdoor.com",
    "hello@dice.com",
    "noreply@ziprecruiter.com",
    "jobs@smartrecruiters.com",
}

PREP_SENDER_DOMAINS = {
    "techinterview.guide",
    "venturebeat.com",
    "tldr.tech",
    "bytes.dev",
    "javascriptweekly.com",
    "nodeweekly.com",
    "react.statuscode.com",
    "hackernewsletter.com",
    "levels.fyi",
    "pragmaticengineer.com",
}


# ── Label helpers ─────────────────────────────────────────────────────────────

def _get_or_create_sublabels(service) -> dict[str, str]:
    """Return {key: label_id} for each sublabel, creating missing ones."""
    result = service.users().labels().list(userId="me").execute()
    existing = {lbl["name"]: lbl["id"] for lbl in result.get("labels", [])}

    label_ids = {}
    for key, name in SUBLABEL_NAMES.items():
        if name in existing:
            label_ids[key] = existing[name]
            log.info("Found existing label: %s → %s", name, existing[name])
        else:
            created = service.users().labels().create(
                userId="me",
                body={
                    "name": name,
                    "labelListVisibility": "labelShow",
                    "messageListVisibility": "show",
                }
            ).execute()
            label_ids[key] = created["id"]
            log.info("Created label: %s → %s", name, created["id"])

    return label_ids


# ── Classification ────────────────────────────────────────────────────────────

def _extract_email_address(from_header: str) -> str:
    """Extract bare email from 'Name <email>' or plain 'email'."""
    from_header = from_header.strip()
    if "<" in from_header and ">" in from_header:
        return from_header[from_header.index("<") + 1: from_header.index(">")].strip().lower()
    return from_header.lower()


def _classify(from_header: str) -> str:
    """Return 'job-alerts', 'prep', or 'pipeline'."""
    email = _extract_email_address(from_header)
    domain = email.split("@")[-1] if "@" in email else ""

    if email in JOB_ALERT_SENDERS:
        return "job-alerts"

    if domain in PREP_SENDER_DOMAINS:
        return "prep"

    return "pipeline"


# ── Already-sorted check ──────────────────────────────────────────────────────

def _get_sublabel_ids_set(label_ids: dict[str, str]) -> set[str]:
    return set(label_ids.values())


def _already_sorted(msg_labels: list[str], sublabel_ids: set[str]) -> bool:
    """Return True if the message already has one of our sublabels."""
    return bool(set(msg_labels) & sublabel_ids)


# ── Main ──────────────────────────────────────────────────────────────────────

def _is_job_related(from_header: str, subject: str) -> bool:
    """Return True if an email looks job-related based on sender or subject."""
    email = _extract_email_address(from_header)
    domain = email.split("@")[-1] if "@" in email else ""

    # Known job senders → always job-related
    if email in JOB_ALERT_SENDERS:
        return True

    # Recruiter / hiring signals in sender
    recruiter_domains = {
        "greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com",
        "myworkday.com", "icims.com", "jobvite.com", "breezy.hr",
    }
    if domain in recruiter_domains:
        return True

    # Subject-line keywords
    subj_lower = subject.lower()
    job_keywords = [
        "job", "position", "role", "hiring", "recruiter", "application",
        "interview", "offer", "candidate", "resume", "opportunity",
        "applied", "your application", "talent", "career",
    ]
    if any(kw in subj_lower for kw in job_keywords):
        return True

    return False


def run(dry_run: bool = False, backfill: bool = False, inbox_days: int = 4) -> None:
    service = _get_service()
    label_ids = _get_or_create_sublabels(service)
    sublabel_ids_set = _get_sublabel_ids_set(label_ids)

    # Build search query
    if backfill:
        query = f"label:job-hunt"
        log.info("BACKFILL mode — processing ALL Job Hunt emails")
    else:
        query = f"label:job-hunt newer_than:7d"
        log.info("Processing Job Hunt emails from last 7 days")

    if dry_run:
        log.info("DRY RUN — no labels will be applied")

    # Fetch all matching messages (paginate)
    all_messages = []
    page_token = None
    while True:
        kwargs = dict(userId="me", q=query, maxResults=500)
        if page_token:
            kwargs["pageToken"] = page_token
        result = service.users().messages().list(**kwargs).execute()
        batch = result.get("messages", [])
        all_messages.extend(batch)
        page_token = result.get("nextPageToken")
        if not page_token:
            break

    log.info("Found %d total messages to evaluate", len(all_messages))

    counts = {"job-alerts": 0, "pipeline": 0, "prep": 0, "skipped": 0, "errors": 0}

    for msg in all_messages:
        try:
            # Fetch minimal metadata (headers + labelIds only)
            full = service.users().messages().get(
                userId="me", id=msg["id"], format="metadata",
                metadataHeaders=["From"]
            ).execute()

            msg_label_ids = full.get("labelIds", [])

            # Skip if already sorted
            if _already_sorted(msg_label_ids, sublabel_ids_set):
                counts["skipped"] += 1
                continue

            # Get sender
            headers = {h["name"].lower(): h["value"] for h in full.get("payload", {}).get("headers", [])}
            from_header = headers.get("from", "")

            category = _classify(from_header)
            target_label_id = label_ids[category]

            if dry_run:
                log.info("[DRY RUN] Would label as %-12s | %s", category, from_header[:60])
            else:
                service.users().messages().modify(
                    userId="me",
                    id=msg["id"],
                    body={"addLabelIds": [target_label_id]}
                ).execute()

            counts[category] += 1

        except Exception as e:
            log.warning("Failed to process message %s: %s", msg["id"], e)
            counts["errors"] += 1

    # ── Pass 2: Scan inbox for unsorted job emails ─────────────────────────
    inbox_counts = {"job-alerts": 0, "pipeline": 0, "prep": 0, "skipped": 0, "errors": 0}

    if inbox_days > 0:
        inbox_query = f"in:inbox newer_than:{inbox_days}d -label:job-hunt"
        log.info("Scanning inbox (last %d days) for unsorted job emails", inbox_days)

        inbox_messages = []
        page_token = None
        while True:
            kwargs = dict(userId="me", q=inbox_query, maxResults=500)
            if page_token:
                kwargs["pageToken"] = page_token
            result = service.users().messages().list(**kwargs).execute()
            batch = result.get("messages", [])
            inbox_messages.extend(batch)
            page_token = result.get("nextPageToken")
            if not page_token:
                break

        log.info("Found %d inbox messages to evaluate", len(inbox_messages))

        for msg in inbox_messages:
            try:
                full = service.users().messages().get(
                    userId="me", id=msg["id"], format="metadata",
                    metadataHeaders=["From", "Subject"]
                ).execute()

                headers = {h["name"].lower(): h["value"] for h in full.get("payload", {}).get("headers", [])}
                from_header = headers.get("from", "")
                subject = headers.get("subject", "")

                if not _is_job_related(from_header, subject):
                    inbox_counts["skipped"] += 1
                    continue

                category = _classify(from_header)
                target_label_id = label_ids[category]

                if dry_run:
                    log.info("[DRY RUN] Inbox → %-12s | %s | %s", category, from_header[:40], subject[:40])
                else:
                    service.users().messages().modify(
                        userId="me",
                        id=msg["id"],
                        body={"addLabelIds": [JOB_HUNT_LABEL_ID, target_label_id]}
                    ).execute()

                inbox_counts[category] += 1

            except Exception as e:
                log.warning("Failed to process inbox message %s: %s", msg["id"], e)
                inbox_counts["errors"] += 1

    # Summary
    print(f"\n{'='*50}")
    print(f"{'DRY RUN — ' if dry_run else ''}Email Sort Complete")
    print(f"{'='*50}")
    print(f"  EXISTING JOB HUNT EMAILS:")
    print(f"  job-alerts : {counts['job-alerts']:>4}")
    print(f"  pipeline   : {counts['pipeline']:>4}")
    print(f"  prep       : {counts['prep']:>4}")
    print(f"  skipped    : {counts['skipped']:>4}  (already sorted)")
    print(f"  errors     : {counts['errors']:>4}")
    if inbox_days > 0:
        inbox_total = inbox_counts['job-alerts'] + inbox_counts['pipeline'] + inbox_counts['prep']
        print(f"\n  INBOX SCAN (last {inbox_days} days):")
        print(f"  job-alerts : {inbox_counts['job-alerts']:>4}")
        print(f"  pipeline   : {inbox_counts['pipeline']:>4}")
        print(f"  prep       : {inbox_counts['prep']:>4}")
        print(f"  skipped    : {inbox_counts['skipped']:>4}  (not job-related)")
        print(f"  errors     : {inbox_counts['errors']:>4}")
        print(f"  newly tagged: {inbox_total:>4}")
    total = counts['job-alerts'] + counts['pipeline'] + counts['prep']
    print(f"\n  TOTAL SORTED: {total + (inbox_total if inbox_days > 0 else 0):>4}")
    print(f"{'='*50}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sort Job Hunt emails into sublabels")
    parser.add_argument("--dry-run", action="store_true", help="Preview without applying labels")
    parser.add_argument("--backfill", action="store_true", help="Process ALL Job Hunt emails (not just last 7d)")
    parser.add_argument("--inbox-days", type=int, default=4,
                        help="Also scan inbox for job emails from last N days (0 to skip, default 4)")
    args = parser.parse_args()

    run(dry_run=args.dry_run, backfill=args.backfill, inbox_days=args.inbox_days)
