"""
__main__.py — Daily Planner entry point.

Run:
    python -m apps.daily_planner

Cron (6:30am weekdays):
    30 6 * * 1-5 /path/to/.venv/bin/python -m apps.daily_planner >> audit.log 2>&1

Flags:
    --no-routine    Skip the interactive routine check-in (for cron runs)
    --no-notion     Skip Notion push even if configured
"""

import argparse
import sys

from packages.common.logger import get_logger, log_run_end, log_run_start

from apps.daily_planner.context import build_context
from apps.daily_planner.planner import generate_plan
from apps.daily_planner.renderer import render_plan
from apps.daily_planner.routine import run_checkin

log = get_logger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily Planner")
    parser.add_argument("--no-routine", action="store_true", help="Skip routine check-in")
    parser.add_argument("--no-notion", action="store_true", help="Skip Notion push")
    args = parser.parse_args()

    log_run_start("daily_planner")

    try:
        # 1. Morning routine check-in (interactive — skip if --no-routine or not a TTY)
        streak = 0
        if not args.no_routine and sys.stdin.isatty():
            try:
                _, streak = run_checkin()
            except KeyboardInterrupt:
                log.info("Routine check-in skipped by user (Ctrl+C)")
            except Exception as e:
                log.warning("Routine check-in failed (non-fatal): %s", e)
        else:
            log.info("Routine check-in skipped (--no-routine or non-interactive)")

        # 2. Build context from all sources
        log.info("Building context...")
        ctx = build_context()

        # 3. Generate plan via LLM
        log.info("Generating plan...")
        plan = generate_plan(ctx)

        # 4. Render to Markdown + JSON + Notion
        if args.no_notion:
            # Temporarily override notion config for this run
            from packages.common import config as cfg
            original = cfg.config.notion_morning_routine_page
            cfg.config.notion_morning_routine_page = None

        md_path = render_plan(plan, ctx)

        if args.no_notion:
            cfg.config.notion_morning_routine_page = original

        # 5. Summary log
        priorities = plan.get("top_3_priorities", [])
        log.info(
            "Daily plan complete: %d priorities, streak=%d → %s",
            len(priorities), streak, md_path,
        )

        # 6. macOS notification
        _notify_plan_ready(plan, str(md_path), streak)

        log_run_end(log, "daily_planner", success=True)

    except Exception as e:
        log.error("Daily planner failed: %s", e, exc_info=True)
        log_run_end(log, "daily_planner", success=False)
        sys.exit(1)


def _notify_plan_ready(plan: dict, path: str, streak: int) -> None:
    """Fire macOS notification when plan is ready."""
    try:
        import subprocess
        priorities = plan.get("top_3_priorities", [])
        first = priorities[0].get("task", "")[:60] if priorities else "Plan ready"
        streak_str = f" 🔥{streak}" if streak > 1 else ""
        message = f"#{1}: {first}{streak_str}"
        subprocess.run(
            [
                "osascript", "-e",
                f'display notification "{message}" with title "Daily Plan Ready"',
            ],
            check=False,
            capture_output=True,
        )
    except Exception:
        pass


if __name__ == "__main__":
    main()
