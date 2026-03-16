"""apply_queue.py — print uncapped daily apply queue from jobs.db."""

from __future__ import annotations

import argparse

from apps.job_engine.deduper import get_apply_queue


def _cli() -> None:
    parser = argparse.ArgumentParser(
        description="Print uncapped apply queue (all jobs above threshold)."
    )
    parser.add_argument("--min-priority", type=int, default=75, help="Minimum apply_priority")
    args = parser.parse_args()

    rows = get_apply_queue(min_priority=args.min_priority)
    print(f"\nAPPLY QUEUE (min_priority={args.min_priority}) — {len(rows)} job(s)\n")
    for i, r in enumerate(rows, 1):
        print(
            f"{i:>2}. [{str(r.get('label','?')):9}] "
            f"p={int(r.get('apply_priority') or 0):>3} "
            f"s={int(r.get('score') or 0):>3} "
            f"| {str(r.get('company','?'))[:22]:<22} | {str(r.get('title','?'))[:55]}"
        )
        if r.get("recommended_resume"):
            print(f"    resume={r['recommended_resume']}")
        if r.get("resume_clean_path"):
            print(f"    resume_path={r['resume_clean_path']}")
        if r.get("url"):
            print(f"    url={r['url']}")


if __name__ == "__main__":
    _cli()
