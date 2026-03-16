"""
routine.py — interactive morning routine check-in with SQLite streak tracking.

Prompts for each routine item (Y/N), stores results in data/routine.db,
tracks consecutive completion streaks, and fires a macOS notification
if the streak is broken.

Accountability items (avoid_porn, avoid_alcohol) are stored but
displayed privately (no mention in notifications or logs beyond routine.db).

Usage:
    from apps.daily_planner.routine import run_checkin, get_streak
    completed, streak = run_checkin()
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from packages.common.config import config
from packages.common.logger import get_logger

log = get_logger(__name__)

DB_PATH = config.data_dir / "routine.db"

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS routine_log (
    date        TEXT PRIMARY KEY,
    items_json  TEXT,
    streak      INTEGER,
    logged_at   TEXT
);
"""

# Items shown publicly in prompts and notifications
PUBLIC_ITEMS = [
    ("wake_by_7am", "Wake by 7am"),
    ("prayer", "Prayer"),
    ("tidy_first_floor", "Tidy first floor"),
    ("coffee", "Coffee"),
    ("medicine", "Medicine"),
    ("grooming", "Grooming"),
    ("workout", "Workout"),
]

# Items stored privately — prompted but not mentioned elsewhere
PRIVATE_ITEMS = [
    ("avoid_porn", "Accountability: avoided porn today"),
    ("avoid_alcohol", "Accountability: avoided alcohol today"),
]

ALL_ITEMS = PUBLIC_ITEMS + PRIVATE_ITEMS


def _get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute(CREATE_TABLE)
    conn.commit()
    return conn


def run_checkin() -> tuple[dict, int]:
    """
    Interactive CLI check-in for all routine items.

    Returns:
        (items_dict, streak) where items_dict maps key → bool
        and streak is the number of consecutive complete days.
    """
    today = datetime.now(timezone.utc).date().isoformat()

    conn = _get_conn()
    try:
        existing = conn.execute(
            "SELECT * FROM routine_log WHERE date = ?", (today,)
        ).fetchone()

        if existing:
            log.info("Routine already logged for %s", today)
            items = json.loads(existing["items_json"])
            return items, existing["streak"]
    finally:
        conn.close()

    print("\n=== Morning Routine Check-in ===")
    print(f"Date: {today}\n")

    items = {}
    for key, label in ALL_ITEMS:
        while True:
            answer = input(f"  {label}? [y/n] ").strip().lower()
            if answer in ("y", "yes", "1"):
                items[key] = True
                break
            elif answer in ("n", "no", "0"):
                items[key] = False
                break
            print("  Please enter y or n.")

    # Calculate public completion (exclude private items from streak calculation)
    public_keys = {k for k, _ in PUBLIC_ITEMS}
    public_complete = all(items.get(k, False) for k in public_keys)
    streak = _calculate_streak(public_complete)

    # Persist
    conn = _get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO routine_log (date, items_json, streak, logged_at) VALUES (?, ?, ?, ?)",
            (today, json.dumps(items), streak, datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    finally:
        conn.close()

    # Report (public items only)
    completed_public = [label for key, label in PUBLIC_ITEMS if items.get(key)]
    skipped_public = [label for key, label in PUBLIC_ITEMS if not items.get(key)]

    print(f"\n✅ Completed ({len(completed_public)}/{len(PUBLIC_ITEMS)}): {', '.join(completed_public) or 'none'}")
    if skipped_public:
        print(f"⬜ Skipped: {', '.join(skipped_public)}")

    if public_complete:
        print(f"🔥 Streak: {streak} day{'s' if streak != 1 else ''}")
    else:
        print(f"Streak reset. Previous streak broken.")

    log.info("Routine check-in: complete=%s streak=%d", public_complete, streak)

    # macOS notification
    _notify_routine(public_complete, streak, completed_public, skipped_public)

    return items, streak


def _calculate_streak(today_complete: bool) -> int:
    """
    Calculate new streak value.
    Streak = 1 if today complete and no yesterday entry.
    Streak = yesterday_streak + 1 if today complete and yesterday complete.
    Streak = 0 if today not complete.
    """
    if not today_complete:
        return 0

    conn = _get_conn()
    try:
        from datetime import date, timedelta
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        row = conn.execute(
            "SELECT streak FROM routine_log WHERE date = ?", (yesterday,)
        ).fetchone()

        if row:
            return row["streak"] + 1
        return 1
    finally:
        conn.close()


def get_streak() -> int:
    """Return today's streak (or yesterday's if today not yet logged)."""
    from datetime import date, timedelta
    conn = _get_conn()
    try:
        for d in [date.today().isoformat(), (date.today() - timedelta(days=1)).isoformat()]:
            row = conn.execute(
                "SELECT streak FROM routine_log WHERE date = ?", (d,)
            ).fetchone()
            if row:
                return row["streak"]
        return 0
    finally:
        conn.close()


def get_today_items() -> dict | None:
    """Return today's routine items dict, or None if not yet logged."""
    today = datetime.now(timezone.utc).date().isoformat()
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT items_json FROM routine_log WHERE date = ?", (today,)
        ).fetchone()
        return json.loads(row["items_json"]) if row else None
    finally:
        conn.close()


def _notify_routine(
    complete: bool, streak: int, completed: list[str], skipped: list[str]
) -> None:
    """Fire macOS notification with routine summary."""
    try:
        import subprocess
        if complete:
            message = f"🔥 {streak}-day streak! Full routine done."
        else:
            skipped_str = ", ".join(skipped[:3])
            message = f"Routine incomplete. Skipped: {skipped_str}"
        subprocess.run(
            [
                "osascript", "-e",
                f'display notification "{message}" with title "Morning Routine"',
            ],
            check=False,
            capture_output=True,
        )
    except Exception:
        pass
