"""
context.py — assemble all context for the daily planner prompt.

Pulls from:
  - Google Calendar (today's events)
  - Notion (personal + family tasks)
  - Gmail (priority unread emails)
  - profile/*.md files

Returns a single context dict used by planner.py.

Usage:
    from apps.daily_planner.context import build_context
    ctx = build_context()
"""

from datetime import datetime, timezone

from packages.common.config import config
from packages.common.logger import get_logger
from packages.connectors.gcal import fetch_events
from packages.connectors.gmail import fetch_emails
from packages.connectors.notion import fetch_tasks

log = get_logger(__name__)


def build_context() -> dict:
    """
    Assemble all data sources into a single context dict.
    Individual connector failures are caught and logged — partial context is fine.
    """
    ctx = {
        "date": datetime.now(timezone.utc).date().isoformat(),
        "day_of_week": datetime.now(timezone.utc).strftime("%A"),
        "events": [],
        "personal_tasks": [],
        "family_tasks": [],
        "priority_emails": [],
        "profile": "",
        "goals": "",
    }

    # Google Calendar — today's events
    try:
        ctx["events"] = fetch_events(days_ahead=1)
        log.info("Context: %d calendar events", len(ctx["events"]))
    except Exception as e:
        log.warning("GCal context failed: %s", e)

    # Notion — personal tasks
    personal_db = config.notion_personal_tasks_db
    if personal_db:
        try:
            ctx["personal_tasks"] = fetch_tasks(personal_db, filter_done=True, max_results=20)
            log.info("Context: %d personal tasks", len(ctx["personal_tasks"]))
        except Exception as e:
            log.warning("Notion personal tasks failed: %s", e)

    # Notion — family tasks
    family_db = config.notion_family_tasks_db
    if family_db:
        try:
            ctx["family_tasks"] = fetch_tasks(family_db, filter_done=True, max_results=10)
            log.info("Context: %d family tasks", len(ctx["family_tasks"]))
        except Exception as e:
            log.warning("Notion family tasks failed: %s", e)

    # Gmail — priority unread (non-promotional)
    try:
        emails = fetch_emails(
            "is:unread -category:promotions -category:social newer_than:1d",
            max_results=10,
        )
        # Summarize to avoid blowing up the prompt
        ctx["priority_emails"] = [
            {"subject": e["subject"], "sender": e["sender"], "snippet": e["snippet"]}
            for e in emails
        ]
        log.info("Context: %d priority emails", len(ctx["priority_emails"]))
    except Exception as e:
        log.warning("Gmail context failed: %s", e)

    # Profile and goals docs
    try:
        ctx["profile"] = config.load_profile()
        ctx["goals"] = config.load_goals()
    except Exception as e:
        log.warning("Profile load failed: %s", e)

    return ctx


def format_context_for_prompt(ctx: dict) -> str:
    """Convert context dict to a formatted string for the LLM prompt."""
    lines = [
        f"## Today: {ctx['day_of_week']}, {ctx['date']}",
        "",
    ]

    # Calendar
    events = ctx.get("events", [])
    if events:
        lines += ["## Calendar Events", ""]
        for e in events:
            time_str = e["start"][11:16] if not e.get("is_all_day") else "All Day"
            meeting = f" [{e['meeting_link']}]" if e.get("meeting_link") else ""
            lines.append(f"- [{time_str}] {e['title']}{meeting}")
        lines.append("")
    else:
        lines += ["## Calendar Events", "- No events scheduled", ""]

    # Personal tasks
    personal = ctx.get("personal_tasks", [])
    if personal:
        lines += ["## Personal Tasks (Notion)", ""]
        for t in personal:
            due = f" (due {t['due_date']})" if t.get("due_date") else ""
            priority = f" [{t['priority']}]" if t.get("priority") else ""
            lines.append(f"- {t['title']}{priority}{due}")
        lines.append("")

    # Family tasks
    family = ctx.get("family_tasks", [])
    if family:
        lines += ["## Family Tasks (Notion)", ""]
        for t in family:
            due = f" (due {t['due_date']})" if t.get("due_date") else ""
            lines.append(f"- {t['title']}{due}")
        lines.append("")

    # Priority emails
    emails = ctx.get("priority_emails", [])
    if emails:
        lines += ["## Priority Emails", ""]
        for e in emails:
            lines.append(f"- From: {e['sender'][:40]} | {e['subject'][:60]}")
            if e.get("snippet"):
                lines.append(f"  {e['snippet'][:120]}")
        lines.append("")

    # Goals
    if ctx.get("goals"):
        lines += ["## Current Goals", "", ctx["goals"], ""]

    # Profile
    if ctx.get("profile"):
        lines += ["## Candidate Profile", "", ctx["profile"], ""]

    return "\n".join(lines)
