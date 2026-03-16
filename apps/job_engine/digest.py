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
from typing import TYPE_CHECKING

from packages.common.config import config
from packages.common.logger import get_logger
from packages.connectors.gmail import send_email
from apps.job_engine.deduper import get_followup_needed, get_tracked_jobs
from apps.job_engine.tracker import TrackingResult

if TYPE_CHECKING:
    from apps.job_engine.run_stats import RunStats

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
    stats: RunStats | None = None,
) -> str | None:
    """
    Build an HTML digest string from tracking results + new jobs from this run.

    Returns None if there's nothing worth sending (quiet day).
    """
    all_tracked = get_tracked_jobs()
    followups = get_followup_needed(days_min=5, days_max=14)
    has_content = (
        tracking.needs_reply
        or tracking.review_these
        or tracking.stale_jobs
        or new_jobs
        or all_tracked
        or followups
    )
    if not has_content:
        return None

    today = datetime.now(timezone.utc).strftime("%b %d")
    parts: list[str] = []

    # ── Section 0: Follow Up Today ────────────────────────────────────────────
    if followups:
        parts.append(f"<h2>🔁 FOLLOW UP TODAY ({len(followups)})</h2>")
        for job in followups:
            notion_link = _notion_url(job.get("notion_page_id", ""))
            contact = job.get("contact_name") or "your contact"
            days_ago = _days_since(job.get("outreach_contacted_at"))
            snippet = (job.get("outreach_email_text") or "")[:150].strip()
            snippet_html = f"<blockquote style='border-left:3px solid #ccc;margin:4px 0;padding:4px 8px;color:#555'><em>{snippet}…</em></blockquote>" if snippet else ""
            parts.append(
                f"<p><strong>{job['company']} — {contact}</strong> "
                f"<span style='color:#888'>(contacted {days_ago})</span><br>"
                f"{snippet_html}"
                f"<a href='{notion_link}'>Open in Notion →</a></p>"
            )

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

    # ── Section 6: Pipeline Health ────────────────────────────────────────────
    if stats is not None:
        lc = stats.label_counts
        apply_n = lc.get("APPLY", 0)
        sel_n = lc.get("SELECTIVE", 0)
        skip_n = lc.get("SKIP", 0)
        nr_n = lc.get("NEEDS_REVIEW", 0)
        gate_total = stats.total_gate_filtered
        parts.append(
            "<h2>🛠 PIPELINE HEALTH</h2>"
            "<table style='border-collapse:collapse;font-size:13px'>"
            f"<tr><td style='padding:2px 12px 2px 0'><strong>Ingested</strong></td><td>{stats.total_ingested}</td></tr>"
            f"<tr><td style='padding:2px 12px 2px 0'><strong>Deduped</strong></td><td>{stats.deduped_count}</td></tr>"
            f"<tr><td style='padding:2px 12px 2px 0'><strong>Scored</strong></td><td>{stats.scored_count}</td></tr>"
            f"<tr><td style='padding:2px 12px 2px 0'><strong>Labels</strong></td>"
            f"<td>APPLY={apply_n} SELECTIVE={sel_n} NEEDS_REVIEW={nr_n} SKIP={skip_n}</td></tr>"
            f"<tr><td style='padding:2px 12px 2px 0'><strong>Gate-filtered</strong></td><td>{gate_total}</td></tr>"
            f"<tr><td style='padding:2px 12px 2px 0'><strong>Model</strong></td><td>{stats.provider_label}</td></tr>"
            f"<tr><td style='padding:2px 12px 2px 0'><strong>Run at</strong></td><td>{stats.run_at}</td></tr>"
            "</table>"
        )
        if stats.gates:
            gate_rows = "".join(
                f"<li><code>{gate}</code> ({len(jobs)}): {', '.join(jobs[:3])}{'…' if len(jobs) > 3 else ''}</li>"
                for gate, jobs in sorted(stats.gates.items())
            )
            parts.append(f"<details><summary style='cursor:pointer;color:#888'>Gate detail</summary><ul>{gate_rows}</ul></details>")

    if not parts:
        return None

    html = f"""<!DOCTYPE html>
<html><body style='font-family:sans-serif;max-width:700px;margin:auto;padding:20px'>
<h1>🔎 Job Search Digest — {today}</h1>
{''.join(parts)}
<hr><p style='color:#999;font-size:12px'>Generated by life-os job engine</p>
</body></html>"""

    return html


def run_digest(
    tracking: TrackingResult,
    new_jobs: list[dict],
    stats: RunStats | None = None,
) -> bool:
    """
    Build and send the daily digest email.

    Args:
        tracking: TrackingResult from run_tracker()
        new_jobs: List of APPLY/SELECTIVE jobs scored in this engine run
        stats: RunStats from this engine run (adds Pipeline Health section)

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

    html = build_html_digest(tracking, new_jobs, stats=stats)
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

    sent = send_email(to_email, subject, html)
    if sent:
        log.info("Digest sent to %s", to_email)
    return sent
