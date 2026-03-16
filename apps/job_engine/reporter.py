"""
reporter.py — write scored job results to Markdown + CSV.

Writes to job-reports/YYYY-MM-DD.md and job-reports/YYYY-MM-DD.csv.
APPLY jobs appear first, then SELECTIVE, then SKIP (if include_skip=True).
A Run Diagnostics section at the bottom captures source counts, gate filters,
and config snapshot — useful for tuning the system.

Usage:
    from apps.job_engine.reporter import write_report
    write_report(scored_jobs, stats=run_stats)
"""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from packages.common.config import config
from packages.common.logger import get_logger

if TYPE_CHECKING:
    from apps.job_engine.run_stats import RunStats

log = get_logger(__name__)

REPORT_DIR = config.root / "job-reports"
WINDOW_REPORT_DIR = REPORT_DIR / "windows"

LABEL_EMOJI = {"APPLY": "✅", "SELECTIVE": "🔸", "NEEDS_REVIEW": "⚠️", "SKIP": "⬜"}
LABEL_ORDER = {"APPLY": 0, "SELECTIVE": 1, "NEEDS_REVIEW": 2, "SKIP": 3}


def write_report(
    scored: list[tuple[dict, dict]],
    include_skip: bool = False,
    stats: RunStats | None = None,
) -> Path:
    """
    Write job scoring results to Markdown and CSV.

    Args:
        scored: List of (job, score_result) tuples from scorer.score_batch()
        include_skip: Whether to include SKIP jobs in the Markdown report

    Returns:
        Path to the written Markdown file.
    """
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).date().isoformat()
    md_path = REPORT_DIR / f"{today}.md"
    csv_path = REPORT_DIR / f"{today}.csv"

    # Sort: APPLY first, then SELECTIVE, then SKIP; within each label sort by score desc
    sorted_scored = sorted(
        scored,
        key=lambda x: (LABEL_ORDER.get(x[1].get("label", "SKIP"), 3), -(x[1].get("score", 0))),
    )

    _write_markdown(sorted_scored, md_path, today, include_skip, stats)
    _write_csv(sorted_scored, csv_path)

    log.info("Report written: %s (%d jobs)", md_path.name, len(scored))
    return md_path


def write_window_report(
    jobs: list[dict],
    *,
    start_date: str,
    end_date: str,
    shortlist_priority: int = 60,
    apply_now_priority: int = 75,
) -> Path:
    """
    Write a rolling market/funnel report from persisted jobs keyed by seen_at.

    Args:
        jobs: Job rows from the DB
        start_date: Inclusive UTC start date (YYYY-MM-DD)
        end_date: Inclusive UTC end date (YYYY-MM-DD)
        shortlist_priority: Threshold for "strong queue" jobs
        apply_now_priority: Threshold for "apply now" jobs
    """
    WINDOW_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stem = f"seen-window-{start_date}-to-{end_date}"
    md_path = WINDOW_REPORT_DIR / f"{stem}.md"
    csv_path = WINDOW_REPORT_DIR / f"{stem}.csv"

    sorted_jobs = sorted(
        jobs,
        key=lambda job: (
            str(job.get("seen_at") or ""),
            int(job.get("apply_priority") or 0),
            int(job.get("score") or 0),
        ),
        reverse=True,
    )

    _write_window_markdown(
        sorted_jobs,
        md_path,
        start_date=start_date,
        end_date=end_date,
        shortlist_priority=shortlist_priority,
        apply_now_priority=apply_now_priority,
    )
    _write_window_csv(sorted_jobs, csv_path)

    log.info("Window report written: %s (%d jobs)", md_path.name, len(sorted_jobs))
    return md_path


def _write_markdown(
    scored: list[tuple[dict, dict]],
    path: Path,
    today: str,
    include_skip: bool,
    stats: RunStats | None = None,
) -> None:
    apply_jobs = [(j, r) for j, r in scored if r.get("label") == "APPLY"]
    selective_jobs = [(j, r) for j, r in scored if r.get("label") == "SELECTIVE"]
    needs_review_jobs = [(j, r) for j, r in scored if r.get("label") == "NEEDS_REVIEW"]
    skip_jobs = [(j, r) for j, r in scored if r.get("label") == "SKIP"]

    nr_part = f" · **{len(needs_review_jobs)} NEEDS REVIEW**" if needs_review_jobs else ""
    lines = [
        f"# Job Report — {today}",
        "",
        f"**{len(apply_jobs)} APPLY** · **{len(selective_jobs)} SELECTIVE**{nr_part} · **{len(skip_jobs)} SKIP**",
        f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        "---",
        "",
    ]

    if apply_jobs:
        lines += ["## ✅ Apply Now", ""]
        for job, result in apply_jobs:
            lines += _job_section(job, result)

    if selective_jobs:
        lines += ["## 🔸 Selective", ""]
        for job, result in selective_jobs:
            lines += _job_section(job, result)

    if needs_review_jobs:
        lines += ["## ⚠️ Needs Review", ""]
        lines += ["*Insufficient description or LLM scoring error — check manually.*", ""]
        for job, result in needs_review_jobs:
            flag = "🤖 LLM error" if result.get("_llm_error") else "📄 No description"
            title = job.get("title", "Unknown Role")
            company = job.get("company", "?")
            url = job.get("url", "")
            title_link = f"[{title}]({url})" if url else title
            salary_min = job.get("salary_min")
            salary_max = job.get("salary_max")
            if salary_min and salary_max:
                salary_str = f"${salary_min:,}–${salary_max:,}"
            elif salary_min:
                salary_str = f"${salary_min:,}+"
            else:
                salary_str = "Salary not listed"
            note = result.get("reasoning", "")[:120]
            lines += [
                f"### {flag} — {title_link}",
                f"**{company}** · {salary_str}",
                f"> {note}",
                "",
                "---",
                "",
            ]

    if include_skip and skip_jobs:
        lines += ["## ⬜ Skip", ""]
        for job, result in skip_jobs:
            lines += _job_section(job, result, brief=True)

    if stats is not None:
        lines += _diagnostics_section(stats, len(scored))

    path.write_text("\n".join(lines), encoding="utf-8")


def _job_section(job: dict, result: dict, brief: bool = False) -> list[str]:
    """Format a single job entry for the Markdown report."""
    title = job.get("title", "Unknown Role")
    company = job.get("company", "Unknown Company")
    score = result.get("score", 0)
    label = result.get("label", "SKIP")
    emoji = LABEL_EMOJI.get(label, "")

    url = job.get("url", "")
    title_link = f"[{title}]({url})" if url else title

    salary_min = job.get("salary_min")
    salary_max = job.get("salary_max")
    if salary_min and salary_max:
        salary_str = f"${salary_min:,}–${salary_max:,}"
    elif salary_min:
        salary_str = f"${salary_min:,}+"
    else:
        salary_str = "Salary not listed"

    location = job.get("location", "") or "Remote"
    source = job.get("source", "")

    lines = [
        f"### {emoji} {title_link}",
        f"**{company}** · {location} · Score: **{score}/100** · {salary_str} · _{source}_",
        "",
    ]

    if not brief:
        comp_fit = result.get("comp_fit", "")
        role_fit = result.get("role_fit", "")
        tech_fit = result.get("tech_fit", "")
        reasoning = result.get("reasoning", "")
        risks = result.get("risks", [])
        best_angles = result.get("best_angles", [])
        cover_bullets = result.get("cover_bullets", [])
        resume_customizations = result.get("resume_customizations", [])
        missing_info = result.get("missing_info_questions", [])
        hard_gates = result.get("hard_gates_triggered", [])

        if reasoning:
            lines += [f"> {reasoning}", ""]

        if hard_gates:
            lines += ["**Hard Gates Triggered:**"]
            for gate in hard_gates:
                lines.append(f"- 🚫 {gate}")
            lines.append("")

        if comp_fit or role_fit or tech_fit:
            lines += ["**Fit Analysis:**"]
            if comp_fit:
                lines.append(f"- 💰 Comp: {comp_fit}")
            if role_fit:
                lines.append(f"- 🎯 Role: {role_fit}")
            if tech_fit:
                lines.append(f"- 🛠 Tech: {tech_fit}")
            lines.append("")

        if best_angles:
            lines += ["**Best Angles:**"]
            for angle in best_angles:
                lines.append(f"- ✨ {angle}")
            lines.append("")

        if risks:
            lines += ["**Risks:**"]
            for risk in risks:
                lines.append(f"- ⚠️ {risk}")
            lines.append("")

        if cover_bullets:
            lines += ["**Cover Letter Bullets:**"]
            for bullet in cover_bullets:
                lines.append(f"- {bullet}")
            lines.append("")

        if resume_customizations:
            lines += ["**Resume Customizations:**"]
            for suggestion in resume_customizations:
                lines.append(f"- {suggestion}")
            lines.append("")

        if missing_info:
            lines += ["**Questions to Confirm Before Applying:**"]
            for q in missing_info:
                lines.append(f"- ❓ {q}")
            lines.append("")

    lines.append("---")
    lines.append("")
    return lines


def _diagnostics_section(stats: RunStats, total_scored: int) -> list[str]:
    """Render the run diagnostics block appended to the Markdown report."""
    lines = [
        "",
        "---",
        "",
        f"## Run Diagnostics — {stats.run_at}",
        "",
    ]

    # Ingestion sources table
    lines += [
        "### Ingestion sources",
        "",
        "| Source | Search / Query | Sites | Results |",
        "|--------|----------------|-------|---------|",
    ]
    for s in stats.sources:
        warning = f" ⚠️ {s['warning']}" if s.get("warning") else ""
        lines.append(
            f"| {s['source']} | {s['query']} | {s['sites']} | {s['count']}{warning} |"
        )
    deduped = stats.deduped_count
    new = stats.new_count
    total = stats.total_ingested
    lines.append(
        f"| **Total** | | | **{total} ingested → {new} new** ({deduped} already seen) |"
    )
    lines.append("")

    # Hard gate summary
    if stats.gates:
        lines += [
            "### Hard gate filter (auto-SKIP, no LLM cost)",
            "",
            "| Gate | Jobs filtered | Examples |",
            "|------|:---:|---------|",
        ]
        for gate, jobs in sorted(stats.gates.items()):
            examples = "; ".join(jobs[:3])
            if len(jobs) > 3:
                examples += f" (+{len(jobs) - 3} more)"
            lines.append(f"| {gate} | {len(jobs)} | {examples} |")
        lines.append(f"| **Total gate-filtered** | **{stats.total_gate_filtered}** | (no LLM cost) |")
        lines.append("")
    else:
        lines += ["### Hard gate filter", "", "_No hard gates triggered this run._", ""]

    # Scoring summary
    apply_n = stats.label_counts.get("APPLY", 0)
    sel_n = stats.label_counts.get("SELECTIVE", 0)
    skip_n = stats.label_counts.get("SKIP", 0)
    nr_n = stats.label_counts.get("NEEDS_REVIEW", 0)
    limit_note = f" (limited to {stats.limit_value})" if stats.limited else ""
    lines += [
        "### Scoring summary",
        "",
        "| Label | Count |",
        "|-------|-------|",
        f"| APPLY | {apply_n} |",
        f"| SELECTIVE | {sel_n} |",
        f"| NEEDS REVIEW | {nr_n} |",
        f"| SKIP | {skip_n} |",
        f"| **Total scored** | **{total_scored}**{limit_note} |",
        "",
    ]

    # Config snapshot
    lines += [
        "### Config snapshot",
        "",
        f"- Salary hard floor: ${stats.salary_floor:,}",
        f"- LLM provider: {stats.provider_label}",
        "",
    ]

    return lines


def _write_window_markdown(
    jobs: list[dict],
    path: Path,
    *,
    start_date: str,
    end_date: str,
    shortlist_priority: int,
    apply_now_priority: int,
) -> None:
    total_jobs = len(jobs)
    apply_jobs = [job for job in jobs if job.get("label") == "APPLY"]
    selective_jobs = [job for job in jobs if job.get("label") == "SELECTIVE"]
    shortlist_jobs = [job for job in jobs if job.get("label") in ("APPLY", "SELECTIVE")]
    needs_review_jobs = [job for job in jobs if job.get("label") == "NEEDS_REVIEW"]
    skip_jobs = [job for job in jobs if job.get("label") == "SKIP"]
    unscored_jobs = [job for job in jobs if job.get("label") == "PENDING"]
    shortlist_rate = (len(shortlist_jobs) / total_jobs * 100) if total_jobs else 0.0
    apply_now_jobs = [
        job for job in shortlist_jobs if int(job.get("apply_priority") or 0) >= apply_now_priority
    ]
    strong_queue_jobs = [
        job for job in shortlist_jobs if int(job.get("apply_priority") or 0) >= shortlist_priority
    ]
    synced_shortlist = sum(1 for job in shortlist_jobs if job.get("notion_page_id"))

    daily_summary = _group_by_seen_date(
        jobs,
        shortlist_priority=shortlist_priority,
        apply_now_priority=apply_now_priority,
    )
    source_summary = _group_by_source(jobs, shortlist_priority=shortlist_priority)

    lines = [
        f"# Job Market Window — {start_date} to {end_date}",
        "",
        (
            f"**{total_jobs} seen** · **{len(shortlist_jobs)} shortlisted** "
            f"({shortlist_rate:.1f}%) · **{len(apply_jobs)} APPLY** · "
            f"**{len(strong_queue_jobs)} priority {shortlist_priority}+** · "
            f"**{len(apply_now_jobs)} priority {apply_now_priority}+**"
        ),
        f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        "## Snapshot",
        "",
        f"- Notion synced: {synced_shortlist}/{len(shortlist_jobs)} shortlisted jobs",
        f"- Needs review: {len(needs_review_jobs)}",
        f"- Skipped: {len(skip_jobs)}",
        f"- Unscored/PENDING: {len(unscored_jobs)}",
        "",
        "## Daily Breakdown",
        "",
        (
            f"| Seen date | Total | APPLY | SELECTIVE | Priority {shortlist_priority}+ | "
            f"Priority {apply_now_priority}+ | Needs review | Skip |"
        ),
        "|-----------|------:|------:|----------:|-------------:|-------------:|-------------:|-----:|",
    ]

    for day, summary in daily_summary.items():
        lines.append(
            f"| {day} | {summary['total']} | {summary['apply']} | {summary['selective']} | "
            f"{summary['priority_shortlist_plus']} | {summary['priority_apply_now_plus']} | "
            f"{summary['needs_review']} | {summary['skip']} |"
        )

    lines += [
        "",
        "## Source Yield",
        "",
        "| Source | Seen | Shortlisted | APPLY | Priority 60+ | Shortlist rate |",
        "|--------|-----:|------------:|------:|-------------:|---------------:|",
    ]

    for source, summary in source_summary.items():
        lines.append(
            f"| {source} | {summary['total']} | {summary['shortlisted']} | {summary['apply']} | "
            f"{summary['priority_shortlist_plus']} | {summary['shortlist_rate']:.1f}% |"
        )

    lines += ["", "## Apply This Week", ""]
    if apply_now_jobs:
        for idx, job in enumerate(_sort_window_jobs(apply_now_jobs), 1):
            lines += _window_job_lines(job, idx)
    else:
        lines += ["_No jobs cleared the apply-now threshold in this window._", ""]

    lines += [f"## Strong Queue (Priority {shortlist_priority}+)", ""]
    if strong_queue_jobs:
        for idx, job in enumerate(_sort_window_jobs(strong_queue_jobs), 1):
            lines += _window_job_lines(job, idx)
    else:
        lines += ["_No jobs cleared the strong-queue threshold in this window._", ""]

    lines += ["## All Shortlisted Jobs", ""]
    if shortlist_jobs:
        for idx, job in enumerate(_sort_window_jobs(shortlist_jobs), 1):
            lines += _window_job_lines(job, idx, include_plan=False)
    else:
        lines += ["_No APPLY or SELECTIVE jobs in this window._", ""]

    path.write_text("\n".join(lines), encoding="utf-8")


def _write_csv(scored: list[tuple[dict, dict]], path: Path) -> None:
    """Write scored jobs to CSV for spreadsheet review."""
    fieldnames = [
        "label", "score", "title", "company", "location", "source",
        "salary_min", "salary_max", "url", "comp_fit", "role_fit",
        "tech_fit", "reasoning", "hard_gates_triggered", "risks",
        "best_angles", "cover_bullets", "missing_info_questions",
    ]

    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for job, result in scored:
            writer.writerow({
                "label": result.get("label", ""),
                "score": result.get("score", 0),
                "title": job.get("title", ""),
                "company": job.get("company", ""),
                "location": job.get("location", ""),
                "source": job.get("source", ""),
                "salary_min": job.get("salary_min", ""),
                "salary_max": job.get("salary_max", ""),
                "url": job.get("url", ""),
                "comp_fit": result.get("comp_fit", ""),
                "role_fit": result.get("role_fit", ""),
                "tech_fit": result.get("tech_fit", ""),
                "reasoning": result.get("reasoning", ""),
                "hard_gates_triggered": "; ".join(result.get("hard_gates_triggered", [])),
                "risks": "; ".join(result.get("risks", [])),
                "best_angles": "; ".join(result.get("best_angles", [])),
                "cover_bullets": " | ".join(result.get("cover_bullets", [])),
                "missing_info_questions": "; ".join(result.get("missing_info_questions", [])),
            })

    log.info("CSV written: %s", path.name)


def _write_window_csv(jobs: list[dict], path: Path) -> None:
    """Write rolling window jobs to CSV for spreadsheet review."""
    fieldnames = [
        "seen_date",
        "seen_at",
        "label",
        "apply_priority",
        "score",
        "recommended_resume",
        "company",
        "title",
        "location",
        "source",
        "salary_min",
        "salary_max",
        "notion_synced",
        "notion_page_id",
        "url",
        "reasoning",
        "apply_plan",
    ]

    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for job in jobs:
            writer.writerow(
                {
                    "seen_date": str(job.get("seen_at") or "")[:10],
                    "seen_at": job.get("seen_at", ""),
                    "label": job.get("label", ""),
                    "apply_priority": int(job.get("apply_priority") or 0),
                    "score": int(job.get("score") or 0),
                    "recommended_resume": job.get("recommended_resume", ""),
                    "company": job.get("company", ""),
                    "title": job.get("title", ""),
                    "location": job.get("location", ""),
                    "source": job.get("source", ""),
                    "salary_min": job.get("salary_min", ""),
                    "salary_max": job.get("salary_max", ""),
                    "notion_synced": "yes" if job.get("notion_page_id") else "no",
                    "notion_page_id": job.get("notion_page_id", ""),
                    "url": job.get("url", ""),
                    "reasoning": job.get("reasoning", ""),
                    "apply_plan": job.get("apply_plan", ""),
                }
            )

    log.info("Window CSV written: %s", path.name)


def _group_by_seen_date(
    jobs: list[dict],
    *,
    shortlist_priority: int,
    apply_now_priority: int,
) -> dict[str, dict[str, int]]:
    daily: defaultdict[str, dict[str, int]] = defaultdict(
        lambda: {
            "total": 0,
            "apply": 0,
            "selective": 0,
            "priority_shortlist_plus": 0,
            "priority_apply_now_plus": 0,
            "needs_review": 0,
            "skip": 0,
        }
    )

    for job in jobs:
        seen_date = str(job.get("seen_at") or "")[:10] or "unknown"
        summary = daily[seen_date]
        label = str(job.get("label") or "")
        priority = int(job.get("apply_priority") or 0)

        summary["total"] += 1
        if label == "APPLY":
            summary["apply"] += 1
        elif label == "SELECTIVE":
            summary["selective"] += 1
        elif label == "NEEDS_REVIEW":
            summary["needs_review"] += 1
        elif label == "SKIP":
            summary["skip"] += 1

        if label in ("APPLY", "SELECTIVE") and priority >= shortlist_priority:
            summary["priority_shortlist_plus"] += 1
        if label in ("APPLY", "SELECTIVE") and priority >= apply_now_priority:
            summary["priority_apply_now_plus"] += 1

    return dict(sorted(daily.items()))


def _group_by_source(
    jobs: list[dict],
    *,
    shortlist_priority: int,
) -> dict[str, dict[str, float]]:
    sources: defaultdict[str, dict[str, float]] = defaultdict(
        lambda: {
            "total": 0,
            "shortlisted": 0,
            "apply": 0,
            "priority_shortlist_plus": 0,
            "shortlist_rate": 0.0,
        }
    )

    for job in jobs:
        source = str(job.get("source") or "unknown")
        summary = sources[source]
        label = str(job.get("label") or "")
        priority = int(job.get("apply_priority") or 0)

        summary["total"] += 1
        if label in ("APPLY", "SELECTIVE"):
            summary["shortlisted"] += 1
        if label == "APPLY":
            summary["apply"] += 1
        if label in ("APPLY", "SELECTIVE") and priority >= shortlist_priority:
            summary["priority_shortlist_plus"] += 1

    for summary in sources.values():
        total = summary["total"] or 1
        summary["shortlist_rate"] = (summary["shortlisted"] / total) * 100

    return dict(
        sorted(
            sources.items(),
            key=lambda item: (
                -item[1]["shortlisted"],
                -item[1]["priority_shortlist_plus"],
                item[0],
            ),
        )
    )


def _sort_window_jobs(jobs: list[dict]) -> list[dict]:
    return sorted(
        jobs,
        key=lambda job: (
            int(job.get("apply_priority") or 0),
            int(job.get("score") or 0),
            str(job.get("seen_at") or ""),
        ),
        reverse=True,
    )


def _window_job_lines(job: dict, index: int, *, include_plan: bool = True) -> list[str]:
    title = job.get("title", "Unknown Role")
    company = job.get("company", "Unknown Company")
    label = job.get("label", "?")
    score = int(job.get("score") or 0)
    priority = int(job.get("apply_priority") or 0)
    seen_date = str(job.get("seen_at") or "")[:10] or "unknown"
    source = job.get("source", "unknown")
    resume = job.get("recommended_resume") or "N/A"
    url = job.get("url", "")
    title_link = f"[{title}]({url})" if url else title

    lines = [
        (
            f"{index}. **{company}** — {title_link} "
            f"({label} · priority {priority} · score {score} · {source} · seen {seen_date})"
        )
    ]
    if include_plan and job.get("apply_plan"):
        plan = " ".join(str(job["apply_plan"]).split())
        lines.append(f"   Plan: {plan}")
    lines.append(f"   Resume: {resume}")
    if job.get("reasoning"):
        reasoning = " ".join(str(job["reasoning"]).split())
        lines.append(f"   Why: {reasoning[:180]}")
    lines.append("")
    return lines
