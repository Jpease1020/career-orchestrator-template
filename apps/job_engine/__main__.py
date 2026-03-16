"""
__main__.py — Job Engine entry point.

Run:
    python -m apps.job_engine                  # full run
    python -m apps.job_engine --limit 10       # score only first 10 new jobs
    python -m apps.job_engine --dry-run        # ingest + score but don't save to DB or write report
    python -m apps.job_engine --include-skip   # include SKIP jobs in the Markdown report
    python -m apps.job_engine --rescore-last-skips               # rescore last run SKIPs only (no ingest)
    python -m apps.job_engine --rescore-last-skips --rescore-date 2026-03-06  # rescore SKIPs for a day

Cron (8am + 4pm on weekdays):
    0 8,16 * * 1-5 /path/to/.venv/bin/python -m apps.job_engine >> /path/to/audit.log 2>&1
"""

import argparse
import os
import sys
from datetime import date, timedelta
from pathlib import Path

# Load .env before any other imports so API keys are available
_ROOT = Path(__file__).resolve().parents[2]
try:
    from dotenv import load_dotenv
    load_dotenv(_ROOT / ".env", override=True)
except ImportError:
    pass

from packages.common.config import config
from packages.common.logger import get_logger, log_run_end, log_run_start

from apps.job_engine.apply_planner import build_apply_strategy, ensure_variant_files_exist
from apps.job_engine.deduper import (
    filter_new,
    get_apply_queue,
    get_semantic_duplicate_groups,
    get_jobs_seen_between,
    get_jobs_scored_on_date,
    get_jobs_needing_notes_rescore,
    get_latest_scored_date,
    get_reprocessable,
    mark_apply_strategy,
    mark_notes_applied,
    mark_scored,
    reset_for_reprocessing,
    suppress_semantic_duplicate,
)
from apps.job_engine.digest import run_digest
from apps.job_engine.enricher import enrich_linkedin_alert_stubs
from apps.job_engine.ingestor import ingest_all
from apps.job_engine.notion_sync import sync_feedback_from_notion, sync_jobs_to_notion
from apps.job_engine.reporter import write_report, write_window_report
from apps.job_engine.run_stats import RunStats
from apps.job_engine.scorer import score_batch
from apps.job_engine.tracker import run_tracker
from packages.connectors.notion import _get_client

log = get_logger(__name__)

LOCKFILE = config.data_dir / "job_engine.lock"


def _acquire_lock() -> bool:
    """Return True if lock acquired. False if another run is in progress."""
    config.data_dir.mkdir(parents=True, exist_ok=True)
    if LOCKFILE.exists():
        # Check if the lock is stale (> 2 hours old)
        import time
        age = time.time() - LOCKFILE.stat().st_mtime
        if age < 7200:
            log.warning("Job engine already running (lockfile age: %.0fs). Exiting.", age)
            return False
        log.warning("Stale lockfile (%.0fs old) — removing and proceeding.", age)
    LOCKFILE.write_text(str(sys.argv))
    return True


def _release_lock() -> None:
    try:
        LOCKFILE.unlink(missing_ok=True)
    except Exception:
        pass


def _run_backfill_stubs(args) -> None:
    """Re-enrich linkedin stubs with full descriptions, re-score, sync to Notion."""
    import sqlite3 as _sqlite3

    db_path = str(config.data_dir / "jobs.db")
    conn = _sqlite3.connect(db_path)
    conn.row_factory = _sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, title, company, location, url, source FROM jobs "
            "WHERE source IN ('linkedin_alert','linkedin_search') AND LENGTH(COALESCE(raw,'')) < 300 AND url IS NOT NULL"
        ).fetchall()

        stub_jobs = [
            {"id": r["id"], "title": r["title"], "company": r["company"],
             "location": r["location"] or "", "url": r["url"], "source": r["source"], "raw": ""}
            for r in rows
        ]
        log.info("backfill-stubs: found %d stubs to re-enrich (linkedin_alert + linkedin_search)", len(stub_jobs))

        enriched = enrich_linkedin_alert_stubs(stub_jobs)
        to_score = [j for j in enriched if len(j.get("raw", "")) >= 300]
        log.info("backfill-stubs: %d/%d enriched successfully (raw>=300 chars)", len(to_score), len(stub_jobs))

        if not to_score:
            log.info("backfill-stubs: nothing to score, done")
            log_run_end(log, "job_engine", success=True)
            return

        scored = score_batch(to_score)

        # Batch-fetch previous labels to avoid N+1 queries
        scored_ids = [job["id"] for job, _ in scored]
        placeholders = ",".join("?" * len(scored_ids))
        prev_labels = {
            row["id"]: row["label"]
            for row in conn.execute(
                f"SELECT id, label FROM jobs WHERE id IN ({placeholders})", scored_ids
            ).fetchall()
        }

        newly_eligible = []
        for job, result in scored:
            old_label = prev_labels.get(job["id"])
            if not args.dry_run:
                mark_scored(
                    job_id=job["id"],
                    label=result["label"],
                    score=result["score"],
                    reasoning=result.get("reasoning", ""),
                )
                strategy = build_apply_strategy(job, result)
                mark_apply_strategy(
                    job["id"],
                    recommended_resume=strategy["recommended_resume"],
                    apply_priority=strategy["apply_priority"],
                    apply_plan=strategy["apply_plan"],
                    resume_clean_path=strategy["resume_clean_path"],
                )
            if old_label == "SKIP" and result["label"] in ("APPLY", "SELECTIVE"):
                newly_eligible.append({**job, "label": result["label"], "score": result["score"]})

        log.info(
            "backfill-stubs: re-scored %d jobs. %d moved SKIP→APPLY/SELECTIVE",
            len(scored), len(newly_eligible),
        )

        if newly_eligible and not args.dry_run:
            log.info("backfill-stubs: syncing %d newly eligible jobs to Notion", len(newly_eligible))
            sync_jobs_to_notion()

        log.info("backfill-stubs: complete")
        log_run_end(log, "job_engine", success=True)
    finally:
        conn.close()


def _rescore_noted_jobs(dry_run: bool = False) -> int:
    """Re-score jobs whose user_notes have changed since last scoring.

    Called every run so notes written in Notion take effect immediately on the
    next engine run — not just for brand-new jobs.

    Returns:
        Number of jobs re-scored.
    """
    jobs_to_rescore = get_jobs_needing_notes_rescore()
    if not jobs_to_rescore:
        return 0

    log.info("Notes rescore: %d job(s) with updated notes queued", len(jobs_to_rescore))
    scored = score_batch(jobs_to_rescore)

    for job, result in scored:
        if not dry_run:
            mark_scored(
                job_id=job["id"],
                label=result["label"],
                score=result["score"],
                reasoning=result.get("reasoning", ""),
                cover_bullets=result.get("cover_bullets", []),
                comp_fit=result.get("comp_fit", ""),
                role_fit=result.get("role_fit", ""),
                tech_fit=result.get("tech_fit", ""),
                risks=result.get("risks", []),
                best_angles=result.get("best_angles", []),
            )
            strategy = build_apply_strategy(job, result)
            mark_apply_strategy(
                job["id"],
                recommended_resume=strategy["recommended_resume"],
                apply_priority=strategy["apply_priority"],
                apply_plan=strategy["apply_plan"],
                resume_clean_path=strategy["resume_clean_path"],
            )
            mark_notes_applied(job["id"])
        log.info(
            "Notes rescore: %s | %s → %s (%d/100)",
            job.get("company", "?")[:20],
            job.get("title", "?")[:40],
            result.get("label"),
            result.get("score", 0),
        )

    log.info("Notes rescore complete: %d job(s) re-scored", len(scored))
    return len(scored)


def _run_rescore_last_skips(args) -> None:
    """
    Re-score SKIP jobs from the latest scored day (or explicit --rescore-date) without ingest.
    Useful after scorer logic changes to recover false-negative SKIPs immediately.
    """
    target_date = (args.rescore_date or "").strip() or get_latest_scored_date()
    if not target_date:
        log.info("rescore-last-skips: no scored jobs found in DB")
        log_run_end(log, "job_engine", success=True)
        return

    jobs_to_rescore = get_jobs_scored_on_date(target_date, labels=["SKIP"])
    if args.limit and args.limit > 0:
        jobs_to_rescore = jobs_to_rescore[:args.limit]
        log.info("rescore-last-skips: --limit %d applied", args.limit)

    if not jobs_to_rescore:
        log.info("rescore-last-skips: no SKIP jobs found for %s", target_date)
        log_run_end(log, "job_engine", success=True)
        return

    log.info(
        "rescore-last-skips: re-scoring %d SKIP jobs from %s%s",
        len(jobs_to_rescore),
        target_date,
        " [DRY RUN]" if args.dry_run else "",
    )
    rescored = score_batch(jobs_to_rescore)

    changed: list[tuple[dict, dict, str, int]] = []
    promoted_count = 0
    for job, result in rescored:
        old_label = str(job.get("label") or "SKIP")
        old_score = int(job.get("score") or 0)
        new_label = str(result.get("label") or "SKIP")
        new_score = int(result.get("score") or 0)

        if old_label != new_label or old_score != new_score:
            changed.append((job, result, old_label, old_score))
        if old_label == "SKIP" and new_label in ("APPLY", "SELECTIVE", "NEEDS_REVIEW"):
            promoted_count += 1

        if not args.dry_run:
            mark_scored(
                job_id=job["id"],
                label=new_label,
                score=new_score,
                reasoning=result.get("reasoning", ""),
                cover_bullets=result.get("cover_bullets", []),
                comp_fit=result.get("comp_fit", ""),
                role_fit=result.get("role_fit", ""),
                tech_fit=result.get("tech_fit", ""),
                risks=result.get("risks", []),
                best_angles=result.get("best_angles", []),
            )
            strategy = build_apply_strategy(job, result)
            mark_apply_strategy(
                job["id"],
                recommended_resume=strategy["recommended_resume"],
                apply_priority=strategy["apply_priority"],
                apply_plan=strategy["apply_plan"],
                resume_clean_path=strategy["resume_clean_path"],
            )

    if changed:
        print(f"\nRescore changes ({len(changed)}):")
        for job, result, old_label, old_score in sorted(
            changed,
            key=lambda item: (
                0 if item[2] == "SKIP" and item[1].get("label") in ("APPLY", "SELECTIVE", "NEEDS_REVIEW") else 1,
                -int(item[1].get("score") or 0),
            ),
        )[:40]:
            print(
                f"- {job.get('company', '?')[:24]:24} | "
                f"{job.get('title', '?')[:58]} | "
                f"{old_label}:{old_score} -> {result.get('label')}:{result.get('score', 0)}"
            )

    notion_synced = 0
    if not args.dry_run and promoted_count:
        notion_synced = sync_jobs_to_notion()

    log.info(
        "rescore-last-skips complete: date=%s rescored=%d changed=%d promoted=%d notion_synced=%d",
        target_date,
        len(rescored),
        len(changed),
        promoted_count,
        notion_synced,
    )
    log_run_end(log, "job_engine", success=True)


def _run_check() -> None:
    """Validate configuration and credentials without running the pipeline."""
    print("\n  Career Orchestrator — Configuration Check\n  " + "=" * 44 + "\n")
    all_ok = True

    def _check(label: str, ok: bool, hint: str = "") -> bool:
        nonlocal all_ok
        status = "  OK " if ok else "  FAIL "
        print(f"  {status}  {label}")
        if not ok and hint:
            print(f"          {hint}")
        if not ok:
            all_ok = False
        return ok

    def _warn(label: str, hint: str = "") -> None:
        print(f"  WARN  {label}")
        if hint:
            print(f"          {hint}")

    # API Keys
    print("  API Keys:")
    _check("ANTHROPIC_API_KEY", bool(config.anthropic_api_key),
           "Set in .env — get yours at console.anthropic.com")
    _check("OPENAI_API_KEY", bool(config.openai_api_key),
           "Set in .env — get yours at platform.openai.com")

    # Google
    print("\n  Google Integration:")
    creds_exist = config.google_credentials_path.exists()
    _check("credentials.json exists", creds_exist,
           "Download from Google Cloud Console → data/credentials.json")
    token_exist = config.google_token_path.exists()
    if token_exist:
        _check("Google OAuth token", True)
    else:
        _warn("Google OAuth token not found",
              "Will be created on first run via browser auth flow")

    # Notion
    print("\n  Notion:")
    _check("NOTION_API_KEY", bool(config.notion_api_key),
           "Create integration at notion.so/my-integrations")
    db_id = config.notion_jobs_database_id
    has_db = bool(db_id) and "YOUR_NOTION" not in db_id
    _check("Notion database ID", has_db,
           "Set in config.json → job_engine → notion_sync → database_id")

    # Profile
    print("\n  Profile Files:")
    for name in ["PROFILE.md", "GOALS.md", "RESUME.md"]:
        path = config.profile_dir / name
        exists = path.exists()
        is_template = exists and "[Your" in path.read_text()[:200]
        if not exists:
            _check(name, False, f"Create at profile/{name}")
        elif is_template:
            _warn(f"{name} exists but still has template placeholders",
                  f"Edit profile/{name} with your info")
        else:
            _check(name, True)

    # Policy
    print("\n  Decision Policy:")
    policy_path = config.root / "policies" / "decision_policy.yaml"
    _check("decision_policy.yaml", policy_path.exists(),
           "Should exist at policies/decision_policy.yaml")
    thresholds = config.policy.get("global_thresholds", {})
    if thresholds:
        floor = thresholds.get("salary_floor", "?")
        apply = thresholds.get("apply_score", "?")
        print(f"          Salary floor: ${floor:,}" if isinstance(floor, int) else f"          Salary floor: {floor}")
        print(f"          APPLY threshold: {apply}")

    # Config
    print("\n  Search Config:")
    queries = config.job_engine.get("gmail_queries", [])
    _check("Gmail search queries configured", len(queries) > 0,
           "Add Gmail search queries in config.json → job_engine → gmail_queries")

    # Optional
    print("\n  Optional Features:")
    if config.jobspy_enabled:
        _check("JobSpy enabled", True)
    else:
        _warn("JobSpy disabled (optional)",
              "Enable with JOBSPY_ENABLED=true in .env")
    variant_urls = config.job_engine.get("resume_variant_urls", {})
    populated = sum(1 for v in variant_urls.values() if v)
    if populated:
        _check(f"Resume variant URLs ({populated}/{len(variant_urls)} configured)", True)
    else:
        _warn("Resume variant URLs empty (optional)",
              "Add Google Doc URLs in config.json → job_engine → resume_variant_urls")

    # Summary
    print(f"\n  {'=' * 44}")
    if all_ok:
        print("  All required checks passed!")
        print("  Next: python -m apps.job_engine --dry-run --limit 5")
    else:
        print("  Some checks failed. Fix the issues above and re-run --check")
    print()


def _run_window_report(args) -> None:
    """Generate a rolling market/funnel report based on first-seen date."""
    end_date = date.fromisoformat(args.window_report_end_date) if args.window_report_end_date else date.today()
    days = max(int(args.window_report_days), 1)
    start_date = end_date - timedelta(days=days - 1)

    jobs = get_jobs_seen_between(start_date.isoformat(), end_date.isoformat())
    report_path = write_window_report(
        jobs,
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
        shortlist_priority=args.window_shortlist_priority,
        apply_now_priority=args.window_apply_now_priority,
    )

    shortlist = [job for job in jobs if job.get("label") in ("APPLY", "SELECTIVE")]
    strong_queue = [
        job for job in shortlist
        if int(job.get("apply_priority") or 0) >= args.window_shortlist_priority
    ]
    apply_now = [
        job for job in shortlist
        if int(job.get("apply_priority") or 0) >= args.window_apply_now_priority
    ]

    print(
        f"\nWINDOW REPORT ({start_date.isoformat()} to {end_date.isoformat()})\n"
        f"- seen={len(jobs)}\n"
        f"- shortlisted={len(shortlist)}\n"
        f"- apply_now={len([job for job in jobs if job.get('label') == 'APPLY'])}\n"
        f"- priority_{args.window_shortlist_priority}_plus={len(strong_queue)}\n"
        f"- priority_{args.window_apply_now_priority}_plus={len(apply_now)}\n"
        f"- report={report_path}\n"
    )


def _run_cleanup_semantic_duplicates(args) -> None:
    """Archive duplicate Notion pages and downgrade duplicate DB rows."""
    groups = get_semantic_duplicate_groups()
    if not groups:
        print("\nNo semantic duplicate shortlist groups found.\n")
        return

    client = None
    if not args.dry_run and config.notion_sync_enabled and config.notion_jobs_database_id:
        client = _get_client()

    archived_count = 0
    suppressed_count = 0

    print(f"\nSEMANTIC DUPLICATE CLEANUP — {len(groups)} group(s)\n")
    for idx, group in enumerate(groups, 1):
        canonical = group[0]
        losers = group[1:]
        print(
            f"{idx}. KEEP {canonical.get('company','?')} | {canonical.get('title','?')} | "
            f"{canonical.get('location','?')} | p={int(canonical.get('apply_priority') or 0)} "
            f"s={int(canonical.get('score') or 0)} | id={canonical.get('id','')[:12]}"
        )

        for loser in losers:
            print(
                f"   ARCHIVE {loser.get('company','?')} | {loser.get('title','?')} | "
                f"{loser.get('location','?')} | p={int(loser.get('apply_priority') or 0)} "
                f"s={int(loser.get('score') or 0)} | id={loser.get('id','')[:12]}"
            )
            if args.dry_run:
                continue

            page_id = loser.get("notion_page_id")
            if page_id:
                if client is None:
                    log.warning(
                        "Skipping duplicate suppression for %s because Notion is not configured",
                        loser.get("id", "")[:12],
                    )
                    continue
                try:
                    client.pages.update(page_id=page_id, archived=True)
                    archived_count += 1
                except Exception as e:
                    log.warning(
                        "Failed to archive duplicate Notion page %s for job %s: %s",
                        str(page_id)[:8],
                        loser.get("id", "")[:12],
                        e,
                    )
                    continue

            suppress_semantic_duplicate(
                loser["id"],
                canonical_job_id=canonical["id"],
                archived_notion_page_id=page_id,
            )
            suppressed_count += 1

    print(
        f"\nCleanup complete{' [DRY RUN]' if args.dry_run else ''}: "
        f"{suppressed_count} duplicate row(s) suppressed, {archived_count} Notion page(s) archived.\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Job Engine")
    parser.add_argument("--dry-run", action="store_true",
                        help="Ingest + score but don't persist to DB or write files")
    parser.add_argument("--limit", type=int, default=0,
                        help="Max new jobs to score (0 = no limit). Useful for first-run testing.")
    parser.add_argument("--include-skip", action="store_true",
                        help="Include SKIP jobs in the Markdown report")
    parser.add_argument(
        "--backfill-stubs",
        action="store_true",
        help="Re-enrich linkedin_alert stubs (raw<300 chars) and re-score; syncs new APPLY/SELECTIVE to Notion",
    )
    parser.add_argument(
        "--print-queue",
        action="store_true",
        help="Print uncapped apply queue sorted by apply_priority (uses --min-priority).",
    )
    parser.add_argument(
        "--min-priority",
        type=int,
        default=75,
        help="Priority threshold for --print-queue (default: 75).",
    )
    parser.add_argument(
        "--rescore-last-skips",
        action="store_true",
        help="Re-score SKIP jobs from latest scored date (or --rescore-date) without ingest.",
    )
    parser.add_argument(
        "--rescore-date",
        type=str,
        default="",
        help="YYYY-MM-DD date to use with --rescore-last-skips (defaults to latest scored date).",
    )
    parser.add_argument(
        "--skip-resume",
        action="store_true",
        help="Skip the resume tailoring step.",
    )
    parser.add_argument(
        "--full-tailor",
        action="store_true",
        help="Force full LLM resume tailoring for all APPLY jobs (not just top-tier).",
    )
    parser.add_argument(
        "--window-report-days",
        type=int,
        default=0,
        help="Generate a rolling report from persisted jobs by seen_at and exit.",
    )
    parser.add_argument(
        "--window-report-end-date",
        type=str,
        default="",
        help="YYYY-MM-DD end date for --window-report-days (defaults to today).",
    )
    parser.add_argument(
        "--window-shortlist-priority",
        type=int,
        default=60,
        help="Priority threshold for the strong-queue section in window reports.",
    )
    parser.add_argument(
        "--window-apply-now-priority",
        type=int,
        default=75,
        help="Priority threshold for the apply-now section in window reports.",
    )
    parser.add_argument(
        "--cleanup-semantic-duplicates",
        action="store_true",
        help="Archive duplicate shortlist Notion pages and suppress duplicate DB rows.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate configuration and credentials without running the pipeline.",
    )
    args = parser.parse_args()

    if args.check:
        _run_check()
        return

    if args.print_queue:
        rows = get_apply_queue(min_priority=args.min_priority)
        print(f"\nAPPLY QUEUE (min_priority={args.min_priority}) — {len(rows)} job(s)\n")
        for i, r in enumerate(rows, 1):
            print(
                f"{i:>2}. [{str(r.get('label','?')):9}] "
                f"p={int(r.get('apply_priority') or 0):>3} "
                f"s={int(r.get('score') or 0):>3} "
                f"| {str(r.get('company','?'))[:22]:<22} | {str(r.get('title','?'))[:55]}"
            )
            print(f"    resume={r.get('recommended_resume') or 'N/A'}")
            if r.get("url"):
                print(f"    url={r['url']}")
        return

    if args.window_report_days:
        _run_window_report(args)
        return

    if args.cleanup_semantic_duplicates:
        _run_cleanup_semantic_duplicates(args)
        return

    if args.dry_run:
        log.info("DRY RUN — no DB writes, no report files")
    else:
        missing = ensure_variant_files_exist()
        if missing:
            log.warning(
                "Missing resume variant files (%d). Strategy mapping still runs.",
                len(missing),
            )

    if not _acquire_lock():
        sys.exit(1)

    log_run_start("job_engine")

    try:
        if args.backfill_stubs:
            _run_backfill_stubs(args)
            return
        if args.rescore_last_skips:
            _run_rescore_last_skips(args)
            return

        stats = RunStats()

        # 0. Sync user feedback from Notion (Applied checkbox + Fit rating)
        if not args.dry_run:
            try:
                sync_feedback_from_notion()
            except Exception as e:
                log.error("Notion feedback sync failed (non-fatal): %s", e)

        # 0.5. Re-score jobs whose user_notes have changed since last scoring
        if not args.dry_run:
            try:
                _rescore_noted_jobs(dry_run=False)
            except Exception as e:
                log.error("Notes rescore failed (non-fatal): %s", e)

        # 1. Ingest from all enabled sources
        all_jobs, source_stats = ingest_all()
        stats.sources = source_stats
        stats.total_ingested = len(all_jobs)

        if not all_jobs:
            log.info("No jobs ingested — nothing to score.")
            log_run_end(log, "job_engine", success=True)
            return

        # 2. Deduplicate — skip jobs already in the DB (skip in dry-run too)
        if args.dry_run:
            new_jobs = all_jobs  # dry-run: show everything
            stats.deduped_count = 0
        else:
            new_jobs = filter_new(all_jobs)
            stats.deduped_count = len(all_jobs) - len(new_jobs)
        stats.new_count = len(new_jobs)

        # 2.1. Recover reprocessable jobs (API errors, stale pending)
        if not args.dry_run:
            reprocessable = get_reprocessable()
            if reprocessable:
                log.info("Recovered %d reprocessable jobs (errors/stale pending)", len(reprocessable))
                reset_for_reprocessing([j["id"] for j in reprocessable])
                new_jobs = new_jobs + reprocessable
                stats.new_count = len(new_jobs)

        if not new_jobs:
            log.info("All %d jobs already seen — nothing new to score.", len(all_jobs))
            log_run_end(log, "job_engine", success=True)
            return

        # 2.5. Enrich linkedin_alert stub descriptions (title-gate → guest API fetch)
        try:
            new_jobs = enrich_linkedin_alert_stubs(new_jobs)
        except Exception as e:
            log.error("Enrichment failed (non-fatal): %s", e)

        # 3. Apply limit (for testing / first-run validation)
        if args.limit and args.limit > 0:
            log.info("--limit %d: capping at %d of %d new jobs", args.limit, args.limit, len(new_jobs))
            new_jobs = new_jobs[:args.limit]
            stats.limited = True
            stats.limit_value = args.limit

        log.info("Scoring %d new jobs%s...", len(new_jobs), " (dry-run)" if args.dry_run else "")

        # 4. Score each new job (stats accumulates gate firings)
        scored = score_batch(new_jobs, stats=stats)
        stats.scored_count = len(scored)

        # 5. Persist scores to DB (skip in dry-run)
        if not args.dry_run:
            for job, result in scored:
                mark_scored(
                    job_id=job["id"],
                    label=result["label"],
                    score=result.get("score", result.get("fit_score", 0)),
                    reasoning=result.get("reasoning", ""),
                    cover_bullets=result.get("cover_bullets", []),
                    comp_fit=result.get("comp_fit", ""),
                    role_fit=result.get("role_fit", ""),
                    tech_fit=result.get("tech_fit", ""),
                    risks=result.get("risks", []),
                    best_angles=result.get("best_angles", []),
                )
                strategy = build_apply_strategy(job, result)
                mark_apply_strategy(
                    job["id"],
                    recommended_resume=strategy["recommended_resume"],
                    apply_priority=strategy["apply_priority"],
                    apply_plan=strategy["apply_plan"],
                    resume_clean_path=strategy["resume_clean_path"],
                )

        # 6. Tally label counts for diagnostics
        apply_count = sum(1 for _, r in scored if r.get("label") == "APPLY")
        selective_count = sum(1 for _, r in scored if r.get("label") == "SELECTIVE")
        skip_count = sum(1 for _, r in scored if r.get("label") == "SKIP")
        needs_review_count = sum(1 for _, r in scored if r.get("label") == "NEEDS_REVIEW")
        gate_count = sum(1 for _, r in scored if r.get("_code_gated") and r.get("label") == "SKIP")
        stats.label_counts = {"APPLY": apply_count, "SELECTIVE": selective_count, "SKIP": skip_count, "NEEDS_REVIEW": needs_review_count}

        # 7. Write report (skip in dry-run)
        report_path = None
        if not args.dry_run:
            report_path = write_report(scored, include_skip=args.include_skip, stats=stats)

        # 8. Notion sync — runs after report, independent of scoring results
        if not args.dry_run:
            notion_synced = sync_jobs_to_notion()
        else:
            notion_synced = 0

        # 8.5. Resume tailoring (LLM-based, top-tier jobs only)
        if not args.dry_run and not args.skip_resume:
            try:
                from apps.job_engine.resume_tailor import auto_tailor_selected_jobs
                from apps.job_engine.deduper import get_top_tier_untailored

                if args.full_tailor:
                    tailor_result = auto_tailor_selected_jobs(dry_run=False)
                    log.info(
                        "Resume tailor (full): %d jobs processed",
                        len(tailor_result.get("results", [])),
                    )
                else:
                    top_ids = get_top_tier_untailored()
                    if top_ids:
                        log.info("Resume tailor: %d top-tier jobs eligible", len(top_ids))
                        auto_tailor_selected_jobs(job_ids=top_ids, dry_run=False)
                    else:
                        log.debug("Resume tailor: no top-tier jobs to tailor")
            except Exception as e:
                log.error("Resume tailor failed (non-fatal): %s", e)

        # 9. Tracker — classify inbound emails + update Notion status
        tracking_result = None
        if not args.dry_run:
            try:
                tracking_result = run_tracker()
            except Exception as e:
                log.error("Tracker failed (non-fatal): %s", e)

        # 10. Digest — send daily email summary (runs regardless of tracker success)
        if not args.dry_run:
            try:
                new_apply_selective = [
                    job for job, result in scored
                    if result.get("label") in ("APPLY", "SELECTIVE")
                ]
                run_digest(tracking_result, new_jobs=new_apply_selective, stats=stats)
            except Exception as e:
                log.error("Digest failed (non-fatal): %s", e)

        log.info(
            "Done%s. APPLY=%d SELECTIVE=%d SKIP=%d NEEDS_REVIEW=%d (gate_skip=%d) notion_synced=%d%s",
            " [DRY RUN]" if args.dry_run else "",
            apply_count, selective_count, skip_count, needs_review_count, gate_count,
            notion_synced,
            f" → {report_path}" if report_path else "",
        )

        # 11. Dry-run preview: print top results to stdout
        if args.dry_run:
            print(f"\n{'='*60}")
            print(f"DRY RUN RESULTS: {apply_count} APPLY · {selective_count} SELECTIVE · {needs_review_count} NEEDS_REVIEW · {skip_count} SKIP")
            print(f"{'='*60}")
            for job, result in sorted(scored, key=lambda x: -(x[1].get("score", 0))):
                label = result.get("label", "SKIP")
                score = result.get("score", 0)
                # Only show [gates: ...] for code-triggered gates, not LLM-inferred ones
                if result.get("_llm_error"):
                    gate_str = " [LLM error]"
                elif result.get("_code_gated"):
                    gates = result.get("hard_gates_triggered", [])
                    gate_str = f" [gates: {', '.join(gates)}]" if gates else ""
                else:
                    gate_str = ""
                print(f"[{label:9}] {score:3}/100 | {job.get('company','?')[:20]:<20} | {job.get('title','?')[:40]}{gate_str}")

        # 12. macOS notification (only for real runs with results)
        if not args.dry_run and report_path:
            _notify(apply_count, selective_count, str(report_path), tracking_result)

        log_run_end(log, "job_engine", success=True)

    except Exception as e:
        log.error("Job engine failed: %s", e, exc_info=True)
        log_run_end(log, "job_engine", success=False)
        sys.exit(1)

    finally:
        _release_lock()


def _notify(
    apply_count: int,
    selective_count: int,
    report_path: str,
    tracking_result=None,
) -> None:
    """Fire a macOS notification with the run summary."""
    try:
        import subprocess

        parts = []
        if tracking_result:
            if tracking_result.needs_reply:
                parts.append(f"{len(tracking_result.needs_reply)} reply")
            if tracking_result.auto_updated:
                parts.append(f"{len(tracking_result.auto_updated)} advanced")
            if tracking_result.total_tracked:
                parts.append(f"{tracking_result.total_tracked} active")

        if not parts:
            parts = [f"{apply_count} Apply · {selective_count} Selective"]

        message = " · ".join(parts)
        subtitle = report_path.split("/")[-1]
        subprocess.run(
            [
                "osascript", "-e",
                f'display notification "{message}" with title "Job Search" subtitle "{subtitle}"',
            ],
            check=False,
            capture_output=True,
        )
    except Exception:
        pass


if __name__ == "__main__":
    main()
