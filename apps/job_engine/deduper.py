"""
deduper.py — SQLite-backed deduplication for job records.

Initializes data/jobs.db on first run. Returns only records not yet seen.
All seen records are stored regardless of score so we never re-process them.

Usage:
    from apps.job_engine.deduper import filter_new, mark_scored

    new_jobs = filter_new(all_records)   # returns only unseen records
    mark_scored(job_id, label, score, reasoning)
"""

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from packages.common.config import config
from packages.common.logger import get_logger

log = get_logger(__name__)

DB_PATH = config.data_dir / "jobs.db"
SEMANTIC_DEDUPE_DAYS = 45

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS jobs (
    id              TEXT PRIMARY KEY,
    title           TEXT,
    company         TEXT,
    location        TEXT,
    source          TEXT,
    url             TEXT,
    salary_min      INTEGER,
    salary_max      INTEGER,
    salary_confirmed INTEGER DEFAULT 0,
    raw             TEXT,
    label           TEXT DEFAULT 'PENDING',
    score           INTEGER,
    reasoning       TEXT,
    cover_bullets   TEXT,
    seen_at         TEXT,
    scored_at       TEXT
);
"""


_MIGRATIONS = [
    ("notion_page_id",  "TEXT"),
    ("archived_notion_page_id", "TEXT"),
    ("comp_fit",        "TEXT"),
    ("role_fit",        "TEXT"),
    ("tech_fit",        "TEXT"),
    ("risks",           "TEXT"),       # JSON list
    ("best_angles",     "TEXT"),       # JSON list
    ("last_activity_at","TEXT"),
    ("posted_days_ago", "INTEGER"),    # days since job was posted (from LinkedIn HTML)
    ("applicant_count", "INTEGER"),    # applicants so far (from LinkedIn HTML)
    ("applied",         "INTEGER DEFAULT 0"),  # synced from Notion Applied checkbox
    ("user_fit",        "TEXT"),       # user-set Fit rating: Strong/Good/OK/Weak/No Thanks
    ("fit_notes",       "TEXT"),       # user-written fit notes (Notion free-text field)
    ("outreach_status", "TEXT"),       # synced from Notion Outreach Status select
    ("outreach_contacted_at", "TEXT"), # ISO ts when outreach status first became "Contacted"
    ("contact_name",    "TEXT"),       # synced from Notion Connection field
    ("outreach_email_text", "TEXT"),   # generated outreach email body (stored at sync time)
    ("description",  "TEXT"),
    ("enriched_at",  "TEXT"),
    ("user_notes",        "TEXT"),      # general-purpose notes from Notion (corrections, observations)
    ("notes_applied_at",  "TEXT"),      # when user_notes was last fed to the scorer; NULL = pending rescore
    ("recommended_resume", "TEXT"),     # resume variant key (e.g. AI_SOLUTIONS_ENGINEER)
    ("apply_priority", "INTEGER"),      # queue ranking score (0-100)
    ("apply_plan", "TEXT"),             # compact action plan for 10-minute apply flow
    ("resume_clean_path", "TEXT"),      # local path to submission-ready resume
    ("apply_outcome", "TEXT"),          # applied/screen/reject/no_response (manual feedback)
    ("screened_at", "TEXT"),            # timestamp if recruiter screen happened
    ("duplicate_of_job_id", "TEXT"),    # canonical job when a semantic duplicate is suppressed
    ("duplicate_archived_at", "TEXT"),  # timestamp when duplicate was archived/suppressed
]

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _normalize_dedupe_text(value: str | None) -> str:
    """Normalize free text for semantic duplicate comparisons."""
    cleaned = _NON_ALNUM_RE.sub(" ", (value or "").strip().lower())
    return " ".join(cleaned.split())


def _semantic_duplicate_key(record: dict) -> str:
    """
    Build a conservative semantic duplicate key.

    We intentionally include location + source so we do not collapse
    legitimate multi-location roles or the same title found via different
    pipelines unless they are effectively the same listing.
    """
    company = _normalize_dedupe_text(record.get("company"))
    title = _normalize_dedupe_text(record.get("title"))
    location = _normalize_dedupe_text(record.get("location"))
    source = _normalize_dedupe_text(record.get("source"))
    return "|".join((company, title, location, source))


def _duplicate_sort_key(job: dict) -> tuple:
    """Rank rows so the best canonical copy sorts first."""
    touched = int(
        bool(job.get("applied"))
        or bool(job.get("user_fit"))
        or bool(job.get("fit_notes"))
        or bool(job.get("user_notes"))
        or bool(job.get("last_activity_at"))
    )
    return (
        touched,
        int(job.get("apply_priority") or 0),
        int(job.get("score") or 0),
        str(job.get("seen_at") or ""),
    )


def _get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute(CREATE_TABLE)
    # Idempotent column migrations — safe to run on every connection
    existing = [row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()]
    for col, typ in _MIGRATIONS:
        if col not in existing:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")
            log.info("DB migration: added column %s", col)
    conn.commit()
    return conn


def filter_new(records: list[dict]) -> list[dict]:
    """
    Given a list of JobRecords from ingestor, return only those
    not yet in the database. Inserts all new records as PENDING.
    """
    if not records:
        return []

    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()
    new_records = []
    recent_semantic_keys = {
        _semantic_duplicate_key(dict(row))
        for row in conn.execute(
            """
            SELECT company, title, location, source
            FROM jobs
            WHERE substr(seen_at, 1, 10) >= date('now', ?)
            """,
            (f"-{SEMANTIC_DEDUPE_DAYS} day",),
        ).fetchall()
    }

    try:
        for r in records:
            existing = conn.execute(
                "SELECT id FROM jobs WHERE id = ?", (r["id"],)
            ).fetchone()

            if existing:
                log.debug("Already seen: %s (%s)", r["id"], r.get("title", "")[:40])
                continue

            semantic_key = _semantic_duplicate_key(r)
            if semantic_key in recent_semantic_keys:
                log.debug(
                    "Semantic duplicate skipped: %s | %s | %s | %s",
                    r.get("company", "")[:24],
                    r.get("title", "")[:48],
                    r.get("location", "")[:24],
                    r.get("source", "")[:16],
                )
                continue

            # Insert as PENDING
            conn.execute(
                """
                INSERT INTO jobs
                  (id, title, company, location, source, url,
                   salary_min, salary_max, salary_confirmed, raw,
                   label, seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
                """,
                (
                    r["id"],
                    r.get("title", ""),
                    r.get("company", ""),
                    r.get("location", ""),
                    r.get("source", ""),
                    r.get("url", ""),
                    r.get("salary_min"),
                    r.get("salary_max"),
                    1 if r.get("salary_confirmed") else 0,
                    r.get("raw", "")[:5000],
                    now,
                ),
            )
            new_records.append(r)
            recent_semantic_keys.add(semantic_key)

        conn.commit()
        log.info(
            "Deduper: %d new / %d total input records",
            len(new_records),
            len(records),
        )
        return new_records

    finally:
        conn.close()


def get_reprocessable() -> list[dict]:
    """Return jobs stuck due to API errors or stale PENDING state.

    Recovers two categories:
      1. NEEDS_REVIEW with DecisionEngine errors (e.g. API key missing, timeout)
      2. PENDING rows that were never scored and are > 1 hour old (stale)

    The 1-hour guard prevents picking up rows just inserted by filter_new().
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            """
            SELECT * FROM jobs
            WHERE (label = 'NEEDS_REVIEW' AND reasoning LIKE 'DecisionEngine error%')
               OR (label = 'PENDING' AND scored_at IS NULL
                   AND seen_at < datetime('now', '-1 hour'))
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def reset_for_reprocessing(job_ids: list[str]) -> int:
    """Reset jobs to PENDING for re-scoring. Clears scored_at so they look new."""
    if not job_ids:
        return 0
    conn = _get_conn()
    try:
        ph = ",".join("?" * len(job_ids))
        conn.execute(
            f"UPDATE jobs SET label = 'PENDING', scored_at = NULL WHERE id IN ({ph})",
            job_ids,
        )
        conn.commit()
        return len(job_ids)
    finally:
        conn.close()


def mark_scored(
    job_id: str,
    label: str,
    score: int,
    reasoning: str,
    cover_bullets: list[str] | None = None,
    comp_fit: str = "",
    role_fit: str = "",
    tech_fit: str = "",
    risks: list[str] | None = None,
    best_angles: list[str] | None = None,
) -> None:
    """Update a job record with scoring results."""
    assert label in ("APPLY", "SELECTIVE", "SKIP", "NEEDS_REVIEW"), f"Invalid label: {label!r}"

    conn = _get_conn()
    try:
        conn.execute(
            """
            UPDATE jobs
            SET label = ?, score = ?, reasoning = ?, cover_bullets = ?,
                comp_fit = ?, role_fit = ?, tech_fit = ?,
                risks = ?, best_angles = ?, scored_at = ?
            WHERE id = ?
            """,
            (
                label,
                score,
                reasoning,
                json.dumps(cover_bullets or []),
                comp_fit or "",
                role_fit or "",
                tech_fit or "",
                json.dumps(risks or []),
                json.dumps(best_angles or []),
                datetime.now(timezone.utc).isoformat(),
                job_id,
            ),
        )
        conn.commit()
        log.debug("Scored job %s: %s (%d)", job_id, label, score)
    finally:
        conn.close()


def mark_notion_synced(job_id: str, notion_page_id: str) -> None:
    """Record the Notion page ID so we don't sync this job again."""
    conn = _get_conn()
    try:
        conn.execute(
            "UPDATE jobs SET notion_page_id = ? WHERE id = ?",
            (notion_page_id, job_id),
        )
        conn.commit()
        log.debug("Notion synced: job %s → page %s", job_id, notion_page_id)
    finally:
        conn.close()


def mark_apply_strategy(
    job_id: str,
    *,
    recommended_resume: str = "",
    apply_priority: int | None = None,
    apply_plan: str = "",
    resume_clean_path: str = "",
) -> None:
    """Persist per-job resume recommendation + uncapped queue priority fields."""
    conn = _get_conn()
    try:
        conn.execute(
            """
            UPDATE jobs
            SET recommended_resume = ?,
                apply_priority = ?,
                apply_plan = ?,
                resume_clean_path = COALESCE(?, resume_clean_path)
            WHERE id = ?
            """,
            (
                recommended_resume or None,
                int(apply_priority) if apply_priority is not None else None,
                (apply_plan or "")[:2000],
                resume_clean_path or None,
                job_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def mark_enriched(
    job_id: str,
    raw: str | None = None,
    description: str | None = None,
    posted_days_ago: int | None = None,
    applicant_count: int | None = None,
) -> None:
    """Persist enrichment signals (full description, posting age, applicant count) to the DB."""
    conn = _get_conn()
    try:
        conn.execute(
            """
            UPDATE jobs
            SET raw = COALESCE(?, raw),
                description = COALESCE(?, description),
                enriched_at = datetime('now'),
                posted_days_ago = COALESCE(?, posted_days_ago),
                applicant_count = COALESCE(?, applicant_count)
            WHERE id = ?
            """,
            (raw, description, posted_days_ago, applicant_count, job_id),
        )
        conn.commit()
        log.debug(
            "Enriched job %s: posted_days_ago=%s applicant_count=%s raw_len=%s",
            job_id, posted_days_ago, applicant_count, len(raw) if raw else 0,
        )
    finally:
        conn.close()


def get_unsynced_jobs(labels: list[str] | None = None) -> list[dict]:
    """Return APPLY/SELECTIVE jobs not yet synced to Notion, best first."""
    if labels is None:
        labels = ["APPLY", "SELECTIVE"]
    ph = ",".join("?" * len(labels))
    conn = _get_conn()
    try:
        rows = conn.execute(
            f"""
            SELECT * FROM jobs
            WHERE label IN ({ph})
              AND notion_page_id IS NULL
              AND scored_at IS NOT NULL
            ORDER BY
              CASE label WHEN 'APPLY' THEN 0 WHEN 'SELECTIVE' THEN 1 ELSE 2 END,
              score DESC
            """,
            labels,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_synced_jobs(labels: list[str] | None = None) -> list[dict]:
    """Return scored jobs already synced to Notion (for daily property refresh)."""
    if labels is None:
        labels = ["APPLY", "SELECTIVE"]
    ph = ",".join("?" * len(labels))
    conn = _get_conn()
    try:
        rows = conn.execute(
            f"""
            SELECT * FROM jobs
            WHERE label IN ({ph})
              AND notion_page_id IS NOT NULL
              AND scored_at IS NOT NULL
            ORDER BY
              CASE label WHEN 'APPLY' THEN 0 WHEN 'SELECTIVE' THEN 1 ELSE 2 END,
              apply_priority DESC,
              score DESC
            """,
            labels,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_apply_queue(
    min_priority: int = 75,
    labels: list[str] | None = None,
) -> list[dict]:
    """
    Return uncapped daily apply queue sorted by priority, then score.

    Use this for the daily execution list: all jobs >= threshold (no hard cap).
    """
    if labels is None:
        labels = ["APPLY", "SELECTIVE"]
    ph = ",".join("?" * len(labels))
    conn = _get_conn()
    try:
        rows = conn.execute(
            f"""
            SELECT *
            FROM jobs
            WHERE label IN ({ph})
              AND scored_at IS NOT NULL
              AND COALESCE(apply_priority, 0) >= ?
            ORDER BY apply_priority DESC, score DESC, scored_at DESC
            """,
            [*labels, int(min_priority)],
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_scored_jobs(labels: list[str] | None = None) -> list[dict]:
    """Return scored jobs for strategy backfill/update tasks."""
    if labels is None:
        labels = ["APPLY", "SELECTIVE"]
    ph = ",".join("?" * len(labels))
    conn = _get_conn()
    try:
        rows = conn.execute(
            f"""
            SELECT *
            FROM jobs
            WHERE label IN ({ph})
              AND scored_at IS NOT NULL
            ORDER BY score DESC, scored_at DESC
            """,
            labels,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_latest_scored_date() -> str | None:
    """Return latest UTC scored date (YYYY-MM-DD), or None if no scored rows."""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT substr(MAX(scored_at), 1, 10) AS scored_date FROM jobs WHERE scored_at IS NOT NULL"
        ).fetchone()
        return row["scored_date"] if row and row["scored_date"] else None
    finally:
        conn.close()


def get_jobs_scored_on_date(scored_date: str, labels: list[str] | None = None) -> list[dict]:
    """Return jobs scored on UTC date (YYYY-MM-DD), optionally filtered by labels."""
    conn = _get_conn()
    try:
        if labels:
            ph = ",".join("?" * len(labels))
            rows = conn.execute(
                f"""
                SELECT *
                FROM jobs
                WHERE scored_at IS NOT NULL
                  AND substr(scored_at, 1, 10) = ?
                  AND label IN ({ph})
                ORDER BY score DESC, scored_at DESC
                """,
                [scored_date, *labels],
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT *
                FROM jobs
                WHERE scored_at IS NOT NULL
                  AND substr(scored_at, 1, 10) = ?
                ORDER BY score DESC, scored_at DESC
                """,
                (scored_date,),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_jobs_seen_between(
    start_date: str,
    end_date: str,
    labels: list[str] | None = None,
) -> list[dict]:
    """Return jobs first seen between two UTC dates (inclusive)."""
    conn = _get_conn()
    try:
        params: list[str] = [start_date, end_date]
        if labels:
            ph = ",".join("?" * len(labels))
            rows = conn.execute(
                f"""
                SELECT *
                FROM jobs
                WHERE substr(seen_at, 1, 10) BETWEEN ? AND ?
                  AND label IN ({ph})
                ORDER BY substr(seen_at, 1, 10) DESC,
                         COALESCE(apply_priority, 0) DESC,
                         COALESCE(score, 0) DESC,
                         seen_at DESC
                """,
                [*params, *labels],
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT *
                FROM jobs
                WHERE substr(seen_at, 1, 10) BETWEEN ? AND ?
                ORDER BY substr(seen_at, 1, 10) DESC,
                         COALESCE(apply_priority, 0) DESC,
                         COALESCE(score, 0) DESC,
                         seen_at DESC
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_semantic_duplicate_groups(labels: list[str] | None = None) -> list[list[dict]]:
    """Return duplicate job groups ordered with the canonical row first."""
    if labels is None:
        labels = ["APPLY", "SELECTIVE"]
    ph = ",".join("?" * len(labels))
    conn = _get_conn()
    try:
        rows = conn.execute(
            f"""
            SELECT *
            FROM jobs
            WHERE label IN ({ph})
              AND duplicate_of_job_id IS NULL
            ORDER BY seen_at DESC
            """,
            labels,
        ).fetchall()

        groups: dict[str, list[dict]] = {}
        for row in rows:
            record = dict(row)
            groups.setdefault(_semantic_duplicate_key(record), []).append(record)

        duplicate_groups = []
        for group in groups.values():
            if len(group) < 2:
                continue
            duplicate_groups.append(sorted(group, key=_duplicate_sort_key, reverse=True))

        duplicate_groups.sort(
            key=lambda group: (
                -len(group),
                group[0].get("company", ""),
                group[0].get("title", ""),
            )
        )
        return duplicate_groups
    finally:
        conn.close()


def suppress_semantic_duplicate(
    job_id: str,
    *,
    canonical_job_id: str,
    archived_notion_page_id: str | None = None,
) -> None:
    """Downgrade a duplicate row after its Notion page has been archived."""
    conn = _get_conn()
    try:
        now = datetime.now(timezone.utc).isoformat()
        row = conn.execute(
            "SELECT reasoning, notion_page_id FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            return

        duplicate_note = (
            f"Semantic duplicate archived on {now[:10]}; canonical job: {canonical_job_id}."
        )
        prior_reasoning = (row["reasoning"] or "").strip()
        reasoning = duplicate_note if not prior_reasoning else f"{duplicate_note} {prior_reasoning}"[:4000]

        conn.execute(
            """
            UPDATE jobs
            SET label = 'SKIP',
                reasoning = ?,
                apply_priority = NULL,
                duplicate_of_job_id = ?,
                duplicate_archived_at = ?,
                archived_notion_page_id = COALESCE(?, archived_notion_page_id, notion_page_id),
                notion_page_id = NULL
            WHERE id = ?
            """,
            (
                reasoning,
                canonical_job_id,
                now,
                archived_notion_page_id,
                job_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()



def get_tracked_jobs() -> list[dict]:
    """
    Return APPLY/SELECTIVE jobs that have been synced to Notion.
    Used by tracker.py to know which companies to watch for in Gmail.
    """
    conn = _get_conn()
    try:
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
        return [dict(r) for r in rows]
    finally:
        conn.close()


def record_email_activity(job_id: str) -> None:
    """Record that an email was matched to this job (updates last_activity_at)."""
    conn = _get_conn()
    try:
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "UPDATE jobs SET last_activity_at=? WHERE id=?",
            (now, job_id),
        )
        conn.commit()
        log.debug("Recorded email activity for job %s", job_id)
    finally:
        conn.close()


def mark_feedback(
    job_id: str,
    applied: int,
    user_fit: str | None,
    fit_notes: str | None,
    user_notes: str | None = None,
) -> None:
    """Persist user feedback synced from Notion (Applied checkbox + Fit rating + Notes).

    When user_notes has changed from the stored value, resets notes_applied_at to NULL
    so the engine re-scores the job on the next run.
    """
    conn = _get_conn()
    try:
        # Check if notes changed so we can flag for rescore
        existing = conn.execute(
            "SELECT user_notes FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        notes_changed = (
            user_notes is not None
            and (existing is None or existing["user_notes"] != user_notes)
        )

        conn.execute(
            """
            UPDATE jobs
            SET applied = ?,
                user_fit = COALESCE(?, user_fit),
                fit_notes = COALESCE(?, fit_notes),
                user_notes = COALESCE(?, user_notes)
            WHERE id = ?
            """,
            (applied, user_fit or None, fit_notes or None, user_notes or None, job_id),
        )
        if notes_changed:
            conn.execute(
                "UPDATE jobs SET notes_applied_at = NULL WHERE id = ?", (job_id,)
            )
            log.info("Notes changed for job %s — queued for rescore", job_id[:12])

        conn.commit()
        log.debug("Feedback updated for job %s: applied=%d fit=%s notes=%s",
                  job_id, applied, user_fit, bool(user_notes))
    finally:
        conn.close()


def get_jobs_needing_notes_rescore() -> list[dict]:
    """Return jobs with user_notes that haven't been re-scored since the notes were written."""
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE user_notes IS NOT NULL AND notes_applied_at IS NULL"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def mark_notes_applied(job_id: str) -> None:
    """Record that user_notes for this job has been fed to the scorer."""
    conn = _get_conn()
    try:
        conn.execute(
            "UPDATE jobs SET notes_applied_at = datetime('now') WHERE id = ?", (job_id,)
        )
        conn.commit()
    finally:
        conn.close()


def get_todays_scored(min_score: int = 0) -> list[dict]:
    """Return all scored jobs from today, sorted by score descending."""
    conn = _get_conn()
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        rows = conn.execute(
            """
            SELECT * FROM jobs
            WHERE label != 'PENDING'
              AND DATE(scored_at) = ?
              AND score >= ?
            ORDER BY
              CASE label WHEN 'APPLY' THEN 0 WHEN 'SELECTIVE' THEN 1 ELSE 2 END,
              score DESC
            """,
            (today, min_score),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def mark_outreach_generated(job_id: str, outreach_email_text: str) -> None:
    """Store the generated outreach email text so digest can show it as context."""
    conn = _get_conn()
    try:
        conn.execute(
            "UPDATE jobs SET outreach_email_text = ? WHERE id = ?",
            (outreach_email_text[:1000] if outreach_email_text else None, job_id),
        )
        conn.commit()
    finally:
        conn.close()


def mark_outreach_feedback(
    job_id: str,
    outreach_status: str | None,
    contact_name: str | None,
) -> None:
    """
    Persist outreach fields synced from Notion (Outreach Status + Connection name).

    Sets outreach_contacted_at on first detection of "Contacted" status — this is
    an approximation (actual contact may have happened before the sync ran).
    """
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT outreach_contacted_at FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return

        now = datetime.now(timezone.utc).isoformat()
        existing_ts = row["outreach_contacted_at"]

        # Set timestamp on first detection of "Contacted"; preserve if already set
        if outreach_status == "Contacted" and not existing_ts:
            contacted_at = now
        else:
            contacted_at = existing_ts  # keep existing (don't overwrite with None)

        conn.execute(
            """
            UPDATE jobs
            SET outreach_status = ?,
                outreach_contacted_at = ?,
                contact_name = COALESCE(?, contact_name)
            WHERE id = ?
            """,
            (outreach_status, contacted_at, contact_name or None, job_id),
        )
        conn.commit()
        log.debug("Outreach feedback: job %s status=%s contact=%s", job_id, outreach_status, contact_name)
    finally:
        conn.close()


def get_followup_needed(days_min: int = 5, days_max: int = 14) -> list[dict]:
    """
    Return jobs where the user sent outreach N days ago with no email reply since.

    Used by digest to build the FOLLOW UP TODAY section.
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            """
            SELECT id, title, company, notion_page_id,
                   contact_name, outreach_email_text,
                   outreach_contacted_at, last_activity_at
            FROM jobs
            WHERE outreach_contacted_at IS NOT NULL
              AND outreach_status = 'Contacted'
              AND (
                    last_activity_at IS NULL
                    OR last_activity_at < outreach_contacted_at
              )
              AND CAST(
                    (julianday('now') - julianday(outreach_contacted_at))
                  AS INTEGER) BETWEEN ? AND ?
            ORDER BY outreach_contacted_at ASC
            """,
            (days_min, days_max),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_top_tier_untailored(min_score: int = 90, min_salary: int = 180000) -> list[str]:
    """Return job IDs eligible for full LLM resume tailoring (top-tier only).

    Criteria: APPLY label, high score, high salary, not yet tailored
    (or scored more recently than last tailoring).
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            """
            SELECT id FROM jobs
            WHERE label = 'APPLY' AND score >= ? AND COALESCE(salary_max, 0) >= ?
              AND scored_at IS NOT NULL
              AND (resume_generated_at IS NULL OR scored_at > resume_generated_at)
            """,
            (min_score, min_salary),
        ).fetchall()
        return [r["id"] for r in rows]
    finally:
        conn.close()


def get_stats() -> dict:
    """Return label distribution for drift-lite reporting."""
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT label, COUNT(*) as count FROM jobs GROUP BY label"
        ).fetchall()
        return {r["label"]: r["count"] for r in rows}
    finally:
        conn.close()
