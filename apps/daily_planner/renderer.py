"""
renderer.py — plan dict → Markdown + JSON files + optional Notion push.

Writes:
  - daily-plans/YYYY-MM-DD.md  (human-readable)
  - daily-plans/YYYY-MM-DD.json (machine-readable, for debugging)

Usage:
    from apps.daily_planner.renderer import render_plan
    md_path = render_plan(plan_dict, ctx)
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from packages.common.config import config
from packages.common.logger import get_logger

log = get_logger(__name__)

PLANS_DIR = config.root / "daily-plans"


def render_plan(plan: dict, ctx: dict) -> Path:
    """
    Write plan to Markdown + JSON. Optionally push to Notion.

    Args:
        plan: Plan dict from planner.generate_plan()
        ctx: Context dict from context.build_context()

    Returns:
        Path to the written Markdown file.
    """
    PLANS_DIR.mkdir(parents=True, exist_ok=True)
    today = ctx.get("date", datetime.now(timezone.utc).date().isoformat())

    md_path = PLANS_DIR / f"{today}.md"
    json_path = PLANS_DIR / f"{today}.json"

    md_content = _to_markdown(plan, ctx)
    md_path.write_text(md_content, encoding="utf-8")
    json_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")

    log.info("Plan written: %s", md_path.name)

    # Push to Notion if configured
    notion_page_id = config.notion_morning_routine_page
    if notion_page_id:
        _push_to_notion(plan, ctx, today, md_content)

    return md_path


def _to_markdown(plan: dict, ctx: dict) -> str:
    """Convert plan dict to human-readable Markdown."""
    today = ctx.get("date", "")
    day = ctx.get("day_of_week", "")
    generated_at = datetime.now(timezone.utc).strftime("%H:%M UTC")

    lines = [
        f"# Daily Plan — {day}, {today}",
        f"_Generated at {generated_at}_",
        "",
    ]

    # Greeting
    greeting = plan.get("greeting", "")
    if greeting:
        lines += [f"> {greeting}", ""]

    # Top 3 priorities
    priorities = plan.get("top_3_priorities", [])
    if priorities:
        lines += ["## Top 3 Priorities", ""]
        for p in priorities:
            rank = p.get("rank", "")
            task = p.get("task", "")
            why = p.get("why", "")
            block = p.get("time_block", "")
            lines.append(f"**{rank}. {task}**")
            if block:
                lines.append(f"   ⏰ {block}")
            if why:
                lines.append(f"   _{why}_")
            lines.append("")

    # Job search action
    job_action = plan.get("job_search_action", "")
    if job_action:
        lines += ["## 🎯 Job Search Action", "", f"- [ ] {job_action}", ""]

    # Schedule
    schedule = plan.get("schedule", [])
    if schedule:
        lines += ["## Schedule", ""]
        for item in schedule:
            time = item.get("time", "")
            task = item.get("item", "")
            item_type = item.get("type", "")
            type_emoji = {"meeting": "📅", "break": "☕", "personal": "🏠"}.get(item_type, "🔵")
            lines.append(f"- **{time}** {type_emoji} {task}")
        lines.append("")

    # Defer list
    defer = plan.get("defer_list", [])
    if defer:
        lines += ["## Not Today", ""]
        for d in defer:
            lines.append(f"- ~~{d}~~")
        lines.append("")

    # Evening wind-down
    wind_down = plan.get("evening_wind_down", "")
    if wind_down:
        lines += ["## Evening Reflection", "", f"_{wind_down}_", ""]

    return "\n".join(lines)


def _push_to_notion(plan: dict, ctx: dict, today: str, md_content: str) -> None:
    """Push today's plan to Notion. Failure is logged but non-fatal."""
    try:
        from packages.connectors.notion import push_daily_plan_page
        day = ctx.get("day_of_week", "")
        title = f"Daily Plan — {day}, {today}"
        page_id = push_daily_plan_page(
            parent_page_id=config.notion_morning_routine_page,
            title=title,
            content=md_content,
        )
        if page_id:
            log.info("Plan pushed to Notion: %s", page_id)
        else:
            log.warning("Notion push returned no page ID")
    except Exception as e:
        log.warning("Notion push failed (non-fatal): %s", e)
