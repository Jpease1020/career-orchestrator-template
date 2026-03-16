"""apply_planner.py — choose resume variant + compute uncapped apply priority."""

from __future__ import annotations

import json
from pathlib import Path

from packages.common.config import config

VARIANT_CATALOG: dict[str, dict] = {
    "AI_SOLUTIONS_ENGINEER": {
        "file": "resume/variants/AI_SOLUTIONS_ENGINEER.md",
        "label": "AI Solutions Engineer",
    },
    "AI_SYSTEMS_ENGINEER": {
        "file": "resume/variants/AI_SYSTEMS_ENGINEER.md",
        "label": "AI Systems Engineer",
    },
    "STAFF_AI_PRODUCT": {
        "file": "resume/variants/STAFF_AI_PRODUCT.md",
        "label": "Staff Engineer (AI Product)",
    },
    "FORWARD_DEPLOYED_AI": {
        "file": "resume/variants/FORWARD_DEPLOYED_AI.md",
        "label": "Forward Deployed AI Engineer",
    },
    "AI_INTEGRATION_ENGINEER": {
        "file": "resume/variants/AI_INTEGRATION_ENGINEER.md",
        "label": "AI Integration Engineer",
    },
    "SENIOR_FULLSTACK_AI": {
        "file": "resume/variants/SENIOR_FULLSTACK_AI.md",
        "label": "Senior Full-Stack (AI-Enabled)",
    },
}


def _json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def get_variant_path(variant_key: str) -> str:
    cfg = VARIANT_CATALOG.get(variant_key)
    if not cfg:
        return ""
    path = config.root / cfg["file"]
    return str(path) if path.exists() else ""


def recommend_resume_variant(job: dict, result: dict | None = None) -> str:
    text = " ".join(
        [
            str(job.get("title") or ""),
            str(job.get("company") or ""),
            str(job.get("raw") or "")[:2000],
            str(job.get("description") or "")[:1000],
        ]
    ).lower()

    if any(k in text for k in ("forward deployed", "field engineer", "customer engineer", "solutions consultant")):
        return "FORWARD_DEPLOYED_AI"

    if any(k in text for k in ("solutions engineer", "solutions architect", "pre-sales", "presales", "customer adoption", "implementation")):
        return "AI_SOLUTIONS_ENGINEER"

    if any(k in text for k in ("staff", "principal")) and any(k in text for k in ("ai", "llm", "genai", "machine learning", "automation")):
        return "STAFF_AI_PRODUCT"

    if any(k in text for k in ("integration", "workflow", "automation", "enterprise ai")):
        return "AI_INTEGRATION_ENGINEER"

    if any(k in text for k in ("llm", "rag", "agent", "orchestration", "ai systems", "ai platform")):
        return "AI_SYSTEMS_ENGINEER"

    return "SENIOR_FULLSTACK_AI"


def compute_apply_priority(job: dict, result: dict | None = None) -> int:
    score = int((result or {}).get("score") if result and result.get("score") is not None else (job.get("score") or 0))
    label = (result or {}).get("label") if result else job.get("label", "")
    label = str(label or "")

    priority = score

    if label == "APPLY":
        priority += 10
    elif label == "SELECTIVE":
        priority -= 5

    posted = job.get("posted_days_ago")
    if isinstance(posted, int):
        if posted <= 3:
            priority += 10
        elif posted <= 7:
            priority += 6
        elif posted <= 14:
            priority += 2
        elif posted >= 30:
            priority -= 6

    salary_max = job.get("salary_max")
    salary_min = job.get("salary_min")
    if isinstance(salary_max, int):
        if salary_max >= 200_000:
            priority += 10
        elif salary_max >= 170_000:
            priority += 6
        elif salary_max < 150_000:
            priority -= 15
    elif isinstance(salary_min, int):
        if salary_min >= 170_000:
            priority += 4
        elif salary_min < 140_000:
            priority -= 8

    applicants = job.get("applicant_count")
    if isinstance(applicants, int):
        if applicants > 1000:
            priority -= 12
        elif applicants > 500:
            priority -= 8
        elif applicants > 250:
            priority -= 4
        elif applicants < 50:
            priority += 2

    risks = []
    if result and isinstance(result.get("risks"), list):
        risks = result.get("risks", [])
    elif isinstance(job.get("risks"), str):
        risks = _json_list(job.get("risks"))
    elif isinstance(job.get("risks"), list):
        risks = job.get("risks", [])

    priority -= min(len(risks) * 2, 12)

    return max(0, min(100, int(priority)))


def build_apply_plan(job: dict, variant_key: str, result: dict | None = None) -> str:
    resume_path = get_variant_path(variant_key)

    if result and isinstance(result.get("cover_bullets"), list):
        cover_bullets = result.get("cover_bullets", [])
    else:
        raw = job.get("cover_bullets")
        cover_bullets = raw if isinstance(raw, list) else _json_list(raw if isinstance(raw, str) else None)

    if result and isinstance(result.get("best_angles"), list):
        angles = result.get("best_angles", [])
    else:
        raw = job.get("best_angles")
        angles = raw if isinstance(raw, list) else _json_list(raw if isinstance(raw, str) else None)

    lines = [
        f"Use resume: {variant_key}",
        f"Resume file: {resume_path or '[variant file missing]'}",
    ]

    for idx, bullet in enumerate((cover_bullets or [])[:2], 1):
        lines.append(f"Highlight bullet {idx}: {bullet}")

    if angles:
        lines.append(f"Lead angle: {angles[0]}")

    url = job.get("url")
    if url:
        lines.append(f"Apply URL: {url}")

    lines.append("Timebox: 10 minutes (resume + custom top bullets + submit).")
    return "\n".join(lines)


def build_apply_strategy(job: dict, result: dict | None = None) -> dict:
    variant_key = recommend_resume_variant(job, result)
    return {
        "recommended_resume": variant_key,
        "apply_priority": compute_apply_priority(job, result),
        "apply_plan": build_apply_plan(job, variant_key, result),
        "resume_clean_path": get_variant_path(variant_key),
    }


def ensure_variant_files_exist() -> list[str]:
    missing: list[str] = []
    for cfg in VARIANT_CATALOG.values():
        path = config.root / cfg["file"]
        if not path.exists():
            missing.append(str(path))
    return missing


if __name__ == "__main__":
    import argparse
    from apps.job_engine.deduper import get_scored_jobs, mark_apply_strategy

    parser = argparse.ArgumentParser(description="Validate variants and optionally refresh strategy fields.")
    parser.add_argument("--refresh-db", action="store_true", help="Recompute apply strategy for scored jobs in DB.")
    args = parser.parse_args()

    missing = ensure_variant_files_exist()
    if missing:
        print("Missing variant files:")
        for m in missing:
            print(f"- {m}")
    else:
        print("All resume variants present.")

    if args.refresh_db:
        rows = get_scored_jobs(labels=["APPLY", "SELECTIVE"])
        for row in rows:
            strategy = build_apply_strategy(row)
            mark_apply_strategy(
                row["id"],
                recommended_resume=strategy["recommended_resume"],
                apply_priority=strategy["apply_priority"],
                apply_plan=strategy["apply_plan"],
                resume_clean_path=strategy["resume_clean_path"],
            )
        print(f"Refreshed apply strategy for {len(rows)} scored job(s).")
