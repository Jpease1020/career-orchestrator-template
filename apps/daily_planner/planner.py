"""
planner.py — context dict → LLM → structured daily plan.

Uses Claude Haiku. Returns a plan dict with time-blocked priorities,
focus blocks, and an evening wind-down.

Usage:
    from apps.daily_planner.planner import generate_plan
    plan = generate_plan(context_dict)
"""

from apps.daily_planner.context import format_context_for_prompt
from packages.common.config import config
from packages.common.logger import get_logger
from packages.llm.prompt_runner import run_prompt

log = get_logger(__name__)

SYSTEM_PROMPT = """You are a precise daily planning assistant for a senior software engineer who is currently in a job search. They have ADHD and benefit from structured, time-blocked plans with clear priorities. Be direct and concrete — no fluff.

Return ONLY a valid JSON object with this exact schema:
{
  "greeting": "<one energetic sentence to start the day>",
  "top_3_priorities": [
    {"rank": 1, "task": "<task>", "why": "<1 sentence reason>", "time_block": "<e.g. 9–10:30am>"},
    {"rank": 2, "task": "<task>", "why": "<1 sentence reason>", "time_block": "<e.g. 11am–12pm>"},
    {"rank": 3, "task": "<task>", "why": "<1 sentence reason>", "time_block": "<e.g. 2–3pm>"}
  ],
  "schedule": [
    {"time": "<e.g. 9:00am>", "item": "<task or event>", "type": "work|meeting|break|personal"}
  ],
  "job_search_action": "<1 specific job application or outreach action to complete today>",
  "defer_list": ["<task to skip today>", "<task to skip today>"],
  "evening_wind_down": "<2-3 sentence reflection prompt for tonight>"
}

Rules:
- top_3_priorities must include at least one job search action (application, outreach, or interview prep)
- schedule should reflect actual calendar events plus suggested focus blocks
- job_search_action must be specific: e.g., "Apply to [role] at [company] using the pre-written bullets"
- defer_list: explicitly name tasks that should NOT be done today to reduce decision fatigue
- Keep all text concise — this is a planning tool, not a journal"""


def generate_plan(ctx: dict) -> dict:
    """
    Generate a structured daily plan from assembled context.

    Args:
        ctx: Context dict from context.build_context()

    Returns:
        Plan dict with greeting, priorities, schedule, etc.
        Returns a fallback plan on LLM failure.
    """
    context_str = format_context_for_prompt(ctx)

    user_prompt = f"""{context_str}

---
Generate today's plan. Return only the JSON object."""

    try:
        plan = run_prompt(
            system=SYSTEM_PROMPT,
            user=user_prompt,
            provider=config.llm_provider,
            model=config.default_model,
            expect_json=True,
        )

        # Basic validation
        if "top_3_priorities" not in plan:
            log.warning("Planner response missing top_3_priorities")
        if "schedule" not in plan:
            plan["schedule"] = []

        log.info("Plan generated: %d schedule items, %d priorities",
                 len(plan.get("schedule", [])),
                 len(plan.get("top_3_priorities", [])))
        return plan

    except Exception as e:
        log.error("Planner failed: %s", e)
        return _fallback_plan(ctx)


def _fallback_plan(ctx: dict) -> dict:
    """Minimal fallback plan when LLM call fails."""
    return {
        "greeting": "System error — plan generation failed. Check audit.log.",
        "top_3_priorities": [
            {"rank": 1, "task": "Check audit.log for planner error", "why": "LLM call failed", "time_block": "Morning"},
            {"rank": 2, "task": "Apply to one job manually", "why": "Daily job search commitment", "time_block": "Morning"},
            {"rank": 3, "task": "Review Notion task list", "why": "Stay on track", "time_block": "Afternoon"},
        ],
        "schedule": [],
        "job_search_action": "Apply to one role from your saved jobs list.",
        "defer_list": [],
        "evening_wind_down": "What got done today? What gets carried forward?",
    }
