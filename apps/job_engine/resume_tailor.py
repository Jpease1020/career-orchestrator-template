"""
resume_tailor.py — automatic, DB-backed resume generation + verification.

This module runs on top of existing job-engine outputs:
- pulls selected APPLY jobs from data/jobs.db
- generates a job-tailored markdown resume from profile/RESUME.md facts
- verifies claims against the fact ledger (anti-exaggeration gate)
- stores artifacts under resume/out/<run>/
- records run metadata back onto the jobs row
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from apps.job_engine.apply_planner import get_variant_path
from packages.common.config import config
from packages.common.logger import get_logger
from packages.llm.prompt_runner import run_prompt

log = get_logger(__name__)

_RESUME_PATH = config.profile_dir / "RESUME.md"
_OUTPUT_ROOT = config.root / "resume" / "out"
_DOCX_OUTPUT_DIR = config.root / "job-resumes"
_DB_PATH = config.data_dir / "jobs.db"
_MAX_JOB_DESC_CHARS = 6000
_MAX_REPAIR_ATTEMPTS = 1
_QUALITY_MIN_SCORE = 80
_MIN_FULL_RESUME_LINES = 35
_RESUME_COLUMNS = [
    ("resume_status", "TEXT"),
    ("resume_run_dir", "TEXT"),
    ("resume_final_path", "TEXT"),
    ("resume_verification_path", "TEXT"),
    ("resume_issue_count", "INTEGER DEFAULT 0"),
    ("resume_verified", "INTEGER DEFAULT 0"),
    ("resume_generated_at", "TEXT"),
    ("resume_model", "TEXT"),
    ("resume_error", "TEXT"),
    ("resume_quality_score", "INTEGER"),
    ("resume_quality_decision", "TEXT"),
    ("resume_quality_path", "TEXT"),
    ("resume_clean_path", "TEXT"),
    ("resume_docx_path", "TEXT"),
]


@dataclass
class TailorRunResult:
    job_id: str
    company: str
    title: str
    status: str
    issue_count: int
    run_dir: Path | None = None
    final_path: Path | None = None
    clean_path: Path | None = None
    docx_path: Path | None = None
    verification_path: Path | None = None
    quality_path: Path | None = None
    model: str = ""
    error: str = ""
    quality_score: int | None = None
    quality_decision: str = ""


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_DB_PATH))
    conn.row_factory = sqlite3.Row
    existing = [r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()]
    for col, typ in _RESUME_COLUMNS:
        if col not in existing:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")
    conn.commit()
    return conn


def _get_jobs_for_resume_tailor(job_ids: list[str] | None = None) -> list[dict]:
    conn = _get_conn()
    try:
        if job_ids:
            placeholders = ",".join("?" * len(job_ids))
            rows = conn.execute(
                f"""
                SELECT *
                FROM jobs
                WHERE id IN ({placeholders})
                  AND label = 'APPLY'
                  AND scored_at IS NOT NULL
                  AND LENGTH(COALESCE(raw,'')) >= 300
                ORDER BY score DESC
                """,
                job_ids,
            ).fetchall()
            return [dict(r) for r in rows]

        rows = conn.execute(
            """
            SELECT *
            FROM jobs
            WHERE label = 'APPLY'
              AND scored_at IS NOT NULL
              AND LENGTH(COALESCE(raw,'')) >= 300
              AND (
                    resume_generated_at IS NULL
                    OR scored_at > resume_generated_at
                    OR COALESCE(resume_status, '') IN ('ERROR', 'BLOCKED')
              )
            ORDER BY score DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _mark_resume_tailor_result(
    job_id: str,
    *,
    status: str,
    run_dir: str = "",
    final_path: str = "",
    verification_path: str = "",
    issue_count: int = 0,
    verified: bool = False,
    model: str = "",
    error: str = "",
    quality_score: int | None = None,
    quality_decision: str = "",
    quality_path: str = "",
    clean_path: str = "",
    docx_path: str = "",
) -> None:
    conn = _get_conn()
    try:
        conn.execute(
            """
            UPDATE jobs
            SET resume_status = ?,
                resume_run_dir = ?,
                resume_final_path = ?,
                resume_verification_path = ?,
                resume_issue_count = ?,
                resume_verified = ?,
                resume_generated_at = ?,
                resume_model = ?,
                resume_error = ?,
                resume_quality_score = ?,
                resume_quality_decision = ?,
                resume_quality_path = ?,
                resume_clean_path = ?,
                resume_docx_path = ?
            WHERE id = ?
            """,
            (
                status,
                run_dir or None,
                final_path or None,
                verification_path or None,
                max(int(issue_count), 0),
                1 if verified else 0,
                datetime.now(timezone.utc).isoformat(),
                model or "",
                (error or "")[:500],
                quality_score if quality_score is not None else None,
                quality_decision or None,
                quality_path or None,
                clean_path or None,
                docx_path or None,
                job_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _slug(value: str, max_len: int = 48) -> str:
    out = re.sub(r"[^a-z0-9]+", "-", (value or "").strip().lower())
    return out.strip("-")[:max_len] or "unknown"


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _load_resume_text(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(f"Missing resume source: {path}")
    return path.read_text(encoding="utf-8")


def _resolve_base_resume_path(job: dict) -> Path:
    variant_key = str(job.get("recommended_resume") or "").strip()
    if variant_key:
        variant_path = get_variant_path(variant_key)
        if variant_path:
            vp = Path(variant_path)
            if vp.exists():
                return vp
    return _RESUME_PATH


def _build_fact_ledger(resume_text: str) -> dict:
    candidate_name = "Candidate"
    section = "General"
    facts: list[dict] = []

    for raw_line in resume_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("# ") and candidate_name == "Candidate":
            candidate_name = line[2:].strip()
            continue

        if line.startswith("## "):
            section = line[3:].strip()
            continue

        if line.startswith("- "):
            statement = line[2:].strip()
            if statement:
                fact_id = f"R{len(facts) + 1:03d}"
                facts.append(
                    {
                        "id": fact_id,
                        "statement": statement,
                        "context": section,
                    }
                )

    if not facts:
        raise ValueError("No resume bullet facts found in profile/RESUME.md")

    return {
        "candidate": {
            "name": candidate_name,
            "source": str(_RESUME_PATH),
        },
        "constraints": {
            "do_not_claim": [
                "Experience, scope, or outcomes not explicitly present in resume facts",
                "Team size, management responsibility, or ownership claims not grounded in facts",
                "Hands-on technologies or certifications that are not present in resume facts",
            ]
        },
        "facts": facts,
    }


def _json_list(value: str | None) -> list[str]:
    if not value:
        return []
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def _job_description(job: dict) -> str:
    raw = (job.get("raw") or "").strip()
    if raw:
        return raw[:_MAX_JOB_DESC_CHARS]

    title = job.get("title") or "Unknown title"
    company = job.get("company") or "Unknown company"
    return f"{title} at {company}\n\n[No raw description available in DB.]"


def _build_generation_prompt(*, ledger: dict, job: dict, base_resume: str) -> tuple[str, str]:
    system = "\n".join(
        [
            "You write ATS-friendly resumes with strict factual integrity.",
            "Rules:",
            "1) Use only facts in FACT_LEDGER.",
            "2) Never invent, infer, or exaggerate scope or outcomes.",
            "3) Every resume bullet must include at least one supporting fact id citation like [R012].",
            "4) claims[] must be exhaustive: include every bullet/sentence claim from resume_markdown.",
            "5) evidence_ids must only reference ids that exist in FACT_LEDGER.",
            "6) Keep output concise, role-specific, and truthful.",
            "7) Return valid JSON only.",
            "8) Prefer bullets with specific, verifiable outcomes over generic capability claims.",
            "   WEAK: 'Applied AI tools to improve developer workflows'",
            "   STRONG: 'Implemented LLM-based summarisation reducing manual review overhead in CI/CD'",
            "9) Every bullet should answer: what did you build, why, and what happened?",
            "   Lead with the system or outcome, not the technology.",
        ]
    )

    best_angles = _json_list(job.get("best_angles"))
    user = "\n".join(
        [
            "Return exactly this JSON schema:",
            "{",
            '  "resume_markdown": "string",',
            '  "claims": [{"claim": "string", "evidence_ids": ["R001"]}],',
            '  "missing_requirements": ["string"]',
            "}",
            "resume_markdown format requirements:",
            "- Plain markdown suitable for ATS review",
            "- Every bullet/sentence claim must end with one or more fact citations like [R001] or [R002,R010]",
            "- If a requirement is unsupported, do not claim it",
            "- Keep a full resume structure, not a short profile snippet",
            "- Preserve all major resume sections from BASE_RESUME",
            "",
            "JOB_CONTEXT:",
            json.dumps(
                {
                    "id": job.get("id"),
                    "title": job.get("title"),
                    "company": job.get("company"),
                    "location": job.get("location"),
                    "score": job.get("score"),
                    "role_fit": job.get("role_fit") or "",
                    "tech_fit": job.get("tech_fit") or "",
                    "best_angles": best_angles,
                },
                indent=2,
            ),
            "",
            "JOB_DESCRIPTION:",
            _job_description(job),
            "",
            "BASE_RESUME (must remain structurally complete):",
            base_resume,
            "",
            "FACT_LEDGER:",
            json.dumps(ledger, indent=2),
        ]
    )
    return system, user


def _build_verifier_prompt(
    *,
    ledger: dict,
    job: dict,
    draft: dict,
    base_resume: str,
) -> tuple[str, str]:
    system = "\n".join(
        [
            "You are a strict resume auditor.",
            "Detect unsupported claims and overstatement.",
            "A claim is unsupported unless it maps to FACT_LEDGER evidence IDs.",
            "Citations in the form [R###] or [R###,R###] count as evidence references only if those IDs exist in FACT_LEDGER.",
            "Reject drafts that collapse the resume into a short snippet and drop major sections from BASE_RESUME.",
            "Return valid JSON only.",
        ]
    )

    user = "\n".join(
        [
            "Return exactly this JSON schema:",
            "{",
            '  "approved": true,',
            "  \"issues\": [",
            "    {",
            '      "claim": "string",',
            '      "reason": "string",',
            '      "suggested_fix": "string",',
            '      "severity": "high|medium|low"',
            "    }",
            "  ],",
            '  "corrected_resume_markdown": "string"',
            "}",
            "",
            "JOB_CONTEXT:",
            json.dumps(
                {
                    "id": job.get("id"),
                    "title": job.get("title"),
                    "company": job.get("company"),
                },
                indent=2,
            ),
            "",
            "BASE_RESUME:",
            base_resume,
            "",
            "FACT_LEDGER:",
            json.dumps(ledger, indent=2),
            "",
            "DRAFT:",
            json.dumps(draft, indent=2),
        ]
    )
    return system, user


def _build_repair_prompt(
    *,
    ledger: dict,
    job: dict,
    generation: dict,
    verification: dict,
    base_resume: str,
) -> tuple[str, str]:
    system = "\n".join(
        [
            "You are repairing a resume draft that failed factual verification.",
            "Keep anti-exaggeration strict: use only FACT_LEDGER facts and valid evidence IDs.",
            "Return valid JSON only with the same generator schema.",
        ]
    )
    user = "\n".join(
        [
            "Return exactly this JSON schema:",
            "{",
            '  "resume_markdown": "string",',
            '  "claims": [{"claim": "string", "evidence_ids": ["R001"]}],',
            '  "missing_requirements": ["string"]',
            "}",
            "",
            "Fix all verifier issues below. Remove or rewrite unsupported claims.",
            "Ensure every claim has evidence ids and every id exists in FACT_LEDGER.",
            "",
            "JOB_CONTEXT:",
            json.dumps(
                {
                    "id": job.get("id"),
                    "title": job.get("title"),
                    "company": job.get("company"),
                },
                indent=2,
            ),
            "",
            "BASE_RESUME (keep full structure):",
            base_resume,
            "",
            "FACT_LEDGER:",
            json.dumps(ledger, indent=2),
            "",
            "PREVIOUS_GENERATION:",
            json.dumps(generation, indent=2),
            "",
            "VERIFIER_FEEDBACK:",
            json.dumps(verification, indent=2),
        ]
    )
    return system, user


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _looks_truncated(candidate_resume: str, base_resume: str) -> bool:
    base_lines = [ln for ln in base_resume.splitlines() if ln.strip()]
    cand_lines = [ln for ln in candidate_resume.splitlines() if ln.strip()]
    if len(base_lines) < 20:
        return False
    return len(cand_lines) < max(_MIN_FULL_RESUME_LINES, int(len(base_lines) * 0.55))


def _replace_section_value(markdown: str, section_header: str, new_value: str) -> str:
    """Replace single-line value under a section like '## HEADLINE'."""
    if not new_value.strip():
        return markdown
    lines = markdown.splitlines()
    target = section_header.strip()
    for i, line in enumerate(lines):
        if line.strip() == target:
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines) and not lines[j].lstrip().startswith("## "):
                lines[j] = new_value.strip()
                return "\n".join(lines) + ("\n" if markdown.endswith("\n") else "")
    return markdown


def _build_safe_full_resume(base_resume: str, job: dict) -> str:
    """
    Guaranteed full-length fallback.
    Keeps the full base resume structure and only updates headline to role title.
    """
    headline = (job.get("title") or "").strip()
    if not headline:
        return base_resume
    return _replace_section_value(base_resume, "## HEADLINE", headline)


def _strip_fact_citations(markdown: str) -> str:
    """Create a submission-friendly version by removing [R###] citations."""
    cleaned = re.sub(r"\s*\[R\d{3}(?:,R\d{3})*\]", "", markdown)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    return cleaned


def _docx_display_name(company: str, title: str) -> str:
    """Sanitised filename for the job-resumes/ copy of the DOCX."""
    safe = re.sub(r'[<>:"/\\|?*]', "", f"{company} - {title}")
    return safe[:80].strip() + ".docx"


def _md_to_docx(markdown: str, output_path: Path) -> None:
    """Convert a cleaned markdown resume to a Word document (.docx)."""
    from docx import Document  # python-docx; import lazily to keep startup fast
    from docx.shared import Pt

    doc = Document()
    # Remove the default empty paragraph that python-docx inserts
    if doc.paragraphs:
        elem = doc.paragraphs[0]._element
        elem.getparent().remove(elem)

    for line in markdown.splitlines():
        stripped = line.rstrip()
        if stripped.startswith("# "):
            p = doc.add_paragraph()
            run = p.add_run(stripped[2:].strip())
            run.bold = True
            run.font.size = Pt(14)
        elif stripped.startswith("## "):
            doc.add_heading(stripped[3:].strip(), level=1)
        elif stripped.startswith("### "):
            doc.add_heading(stripped[4:].strip(), level=2)
        elif stripped.startswith("- "):
            doc.add_paragraph(stripped[2:].strip(), style="List Bullet")
        elif stripped == "":
            pass  # skip blank lines between sections
        else:
            doc.add_paragraph(stripped)

    doc.save(str(output_path))


def _build_quality_prompt(*, job: dict, resume_markdown: str) -> tuple[str, str]:
    system = "\n".join(
        [
            "You are a strict resume quality reviewer.",
            "A great resume is role-targeted, factual, impact-oriented, scannable, and specific.",
            "Score quality dimensions independently and provide objective revision guidance.",
            "Return valid JSON only.",
        ]
    )

    user = "\n".join(
        [
            "Evaluate this resume against the GREAT RESUME rubric.",
            "Return exactly this JSON schema:",
            "{",
            '  "overall_score": 0,',
            '  "decision": "STRONG|REVISE|REJECT",',
            "  \"dimension_scores\": {",
            '    "role_alignment": 0,',
            '    "evidence_integrity": 0,',
            '    "impact_specificity": 0,',
            '    "clarity_scannability": 0,',
            '    "conciseness_signal": 0',
            "  },",
            '  "must_fix": ["string"],',
            '  "nice_to_have": ["string"],',
            '  "summary": "string"',
            "}",
            "Scoring guidance:",
            "- 90-100: exceptionally strong and ready",
            "- 80-89: strong but with minor edits",
            "- 65-79: mixed quality, revise before use",
            "- <65: weak/unclear positioning",
            "",
            "JOB_CONTEXT:",
            json.dumps(
                {
                    "id": job.get("id"),
                    "title": job.get("title"),
                    "company": job.get("company"),
                    "location": job.get("location"),
                },
                indent=2,
            ),
            "",
            "RESUME_TO_REVIEW:",
            resume_markdown,
        ]
    )
    return system, user


def _run_for_job(job: dict, *, dry_run: bool = False) -> TailorRunResult:
    model = config.reasoning_model
    company = job.get("company") or "Unknown"
    title = job.get("title") or "Unknown"
    job_id = job.get("id") or "unknown"

    run_dir = _OUTPUT_ROOT / f"{_slug(company)}-{_slug(title)}-{job_id[:8]}-{_stamp()}"
    run_dir.mkdir(parents=True, exist_ok=True)

    base_resume_path = _resolve_base_resume_path(job)
    base_resume = _load_resume_text(base_resume_path)
    ledger = _build_fact_ledger(base_resume)

    gen_system, gen_user = _build_generation_prompt(ledger=ledger, job=job, base_resume=base_resume)
    ver_system, ver_user = _build_verifier_prompt(
        ledger=ledger,
        job=job,
        draft={"pending": True},
        base_resume=base_resume,
    )

    (run_dir / "job-description.txt").write_text(_job_description(job), encoding="utf-8")
    _write_json(run_dir / "job.json", job)
    _write_json(run_dir / "ledger.json", ledger)
    (run_dir / "prompt-generate.txt").write_text(f"{gen_system}\n\n{gen_user}\n", encoding="utf-8")
    (run_dir / "prompt-verify.txt").write_text(f"{ver_system}\n\n{ver_user}\n", encoding="utf-8")

    if dry_run:
        (run_dir / "summary.txt").write_text(
            "status=DRY_RUN\nissues=0\nprovider={provider}\nmodel={model}\n".format(
                provider=config.llm_provider,
                model=model,
            ),
            encoding="utf-8",
        )
        return TailorRunResult(
            job_id=job_id,
            company=company,
            title=title,
            status="DRY_RUN",
            issue_count=0,
            run_dir=run_dir,
            model=model,
        )

    generation = run_prompt(
        system=gen_system,
        user=gen_user,
        provider=config.llm_provider,
        model=model,
        expect_json=True,
        max_tokens=2000,
    )
    if not isinstance(generation, dict):
        raise ValueError("Resume generator did not return JSON object")

    generated_resume = generation.get("resume_markdown") if isinstance(generation, dict) else ""
    if isinstance(generated_resume, str) and _looks_truncated(generated_resume, base_resume):
        verification = {
            "approved": False,
            "issues": [
                {
                    "claim": "Resume is structurally incomplete",
                    "reason": "Generated output is far shorter than base resume and appears truncated.",
                    "suggested_fix": "Regenerate as a full structured resume preserving major sections.",
                    "severity": "high",
                }
            ],
            "corrected_resume_markdown": generated_resume,
        }
    else:
        ver_system, ver_user = _build_verifier_prompt(
            ledger=ledger,
            job=job,
            draft=generation,
            base_resume=base_resume,
        )
        verification = run_prompt(
            system=ver_system,
            user=ver_user,
            provider=config.llm_provider,
            model=model,
            expect_json=True,
            max_tokens=1600,
        )
        if not isinstance(verification, dict):
            raise ValueError("Resume verifier did not return JSON object")

    for attempt in range(_MAX_REPAIR_ATTEMPTS):
        issues = verification.get("issues") if isinstance(verification.get("issues"), list) else []
        approved = bool(verification.get("approved")) and len(issues) == 0
        if approved:
            break
        rep_system, rep_user = _build_repair_prompt(
            ledger=ledger,
            job=job,
            generation=generation,
            verification=verification,
            base_resume=base_resume,
        )
        repaired = run_prompt(
            system=rep_system,
            user=rep_user,
            provider=config.llm_provider,
            model=model,
            expect_json=True,
            max_tokens=2000,
        )
        if not isinstance(repaired, dict):
            break
        generation = repaired
        _write_json(run_dir / f"generation.repair.{attempt + 1}.json", generation)
        ver_system, ver_user = _build_verifier_prompt(
            ledger=ledger,
            job=job,
            draft=generation,
            base_resume=base_resume,
        )
        verification = run_prompt(
            system=ver_system,
            user=ver_user,
            provider=config.llm_provider,
            model=model,
            expect_json=True,
            max_tokens=1600,
        )
        if not isinstance(verification, dict):
            raise ValueError("Resume verifier did not return JSON object after repair")
        _write_json(run_dir / f"verification.repair.{attempt + 1}.json", verification)

    issues = verification.get("issues") if isinstance(verification.get("issues"), list) else []
    approved = bool(verification.get("approved")) and len(issues) == 0
    final_md = (
        verification.get("corrected_resume_markdown")
        or generation.get("resume_markdown")
        or ""
    )

    if not final_md.strip():
        raise ValueError("Final resume markdown is empty")

    if _looks_truncated(final_md, base_resume):
        # Never emit a tiny unusable resume; preserve full base structure.
        final_md = _build_safe_full_resume(base_resume, job)
        approved = False
        issues = issues + [
            {
                "claim": "Generated resume was too short",
                "reason": "Output collapsed below full-resume threshold; fallback full resume applied.",
                "suggested_fix": "Refine prompts and rerun for stronger role-specific bullet rewrites.",
                "severity": "medium",
            }
        ]

    (run_dir / "resume.generated.md").write_text(
        (generation.get("resume_markdown") or "") + "\n",
        encoding="utf-8",
    )
    (run_dir / "resume.final.md").write_text(final_md + "\n", encoding="utf-8")
    clean_md = _strip_fact_citations(final_md).rstrip() + "\n"
    (run_dir / "resume.final.clean.md").write_text(clean_md, encoding="utf-8")

    # DOCX output — one copy in the run dir, one named copy in job-resumes/
    docx_run_path = run_dir / "resume.final.clean.docx"
    docx_named_path: Path | None = None
    try:
        _md_to_docx(clean_md, docx_run_path)
        _DOCX_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        named = _DOCX_OUTPUT_DIR / _docx_display_name(company, title)
        shutil.copy2(docx_run_path, named)
        docx_named_path = named
        log.info("  DOCX: %s", named.name)
    except Exception as exc:
        log.warning("DOCX generation failed (non-fatal): %s", exc)

    _write_json(run_dir / "generation.json", generation)
    _write_json(run_dir / "verification.json", verification)
    (run_dir / "summary.txt").write_text(
        "\n".join(
            [
                f"status={'VERIFIED' if approved else 'BLOCKED'}",
                f"issues={len(issues)}",
                f"provider={config.llm_provider}",
                f"model={model}",
                f"job_id={job_id}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    quality_review: dict | None = None
    quality_score: int | None = None
    quality_decision = ""
    quality_path: Path | None = None

    if approved:
        qs, qu = _build_quality_prompt(job=job, resume_markdown=final_md)
        quality_review = run_prompt(
            system=qs,
            user=qu,
            provider=config.llm_provider,
            model=model,
            expect_json=True,
            max_tokens=900,
        )
        if not isinstance(quality_review, dict):
            raise ValueError("Quality reviewer did not return JSON object")
        quality_score = _safe_int(quality_review.get("overall_score"), default=0)
        quality_decision = str(quality_review.get("decision") or "").upper()
        must_fix = quality_review.get("must_fix") if isinstance(quality_review.get("must_fix"), list) else []
        quality_ok = (
            quality_decision == "STRONG"
            and quality_score >= _QUALITY_MIN_SCORE
            and len(must_fix) == 0
        )
        if not quality_ok:
            approved = False
            issues = issues + [
                {
                    "claim": "Resume quality below threshold",
                    "reason": f"quality_decision={quality_decision or 'N/A'} overall_score={quality_score}",
                    "suggested_fix": "; ".join(str(x) for x in must_fix[:3]) or "Revise based on quality review.",
                    "severity": "medium",
                }
            ]
        quality_path = run_dir / "quality_review.json"
        _write_json(quality_path, quality_review)

    return TailorRunResult(
        job_id=job_id,
        company=company,
        title=title,
        status="VERIFIED" if approved else "BLOCKED",
        issue_count=len(issues),
        run_dir=run_dir,
        final_path=run_dir / "resume.final.md",
        clean_path=run_dir / "resume.final.clean.md",
        docx_path=docx_named_path,
        verification_path=run_dir / "verification.json",
        quality_path=quality_path,
        model=model,
        quality_score=quality_score,
        quality_decision=quality_decision,
    )


def auto_tailor_selected_jobs(
    job_ids: list[str] | None = None,
    *,
    dry_run: bool = False,
    limit: int = 0,
) -> dict:
    """Run resume generation+verification for selected APPLY jobs."""
    jobs = _get_jobs_for_resume_tailor(job_ids=job_ids)
    if limit > 0:
        jobs = jobs[:limit]

    results: list[TailorRunResult] = []

    for job in jobs:
        jid = job.get("id", "")
        company = job.get("company", "?")
        title = job.get("title", "?")
        try:
            result = _run_for_job(job, dry_run=dry_run)
            _mark_resume_tailor_result(
                jid,
                status=result.status,
                run_dir=str(result.run_dir) if result.run_dir else "",
                final_path=str(result.final_path) if result.final_path else "",
                verification_path=str(result.verification_path) if result.verification_path else "",
                issue_count=result.issue_count,
                verified=result.status == "VERIFIED",
                model=result.model,
                quality_score=result.quality_score,
                quality_decision=result.quality_decision,
                quality_path=str(result.quality_path) if result.quality_path else "",
                clean_path=str(result.clean_path) if result.clean_path else "",
                docx_path=str(result.docx_path) if result.docx_path else "",
            )
            results.append(result)
            log.info(
                "Resume tailor: %s | %s → %s (issues=%d)",
                company[:20],
                title[:40],
                result.status,
                result.issue_count,
            )
        except Exception as exc:
            msg = str(exc)[:400]
            _mark_resume_tailor_result(
                jid,
                status="ERROR",
                issue_count=0,
                verified=False,
                model=config.reasoning_model,
                error=msg,
                quality_score=None,
                quality_decision="",
                quality_path="",
                clean_path="",
            )
            log.error("Resume tailor failed for %s | %s: %s", company, title, msg)
            results.append(
                TailorRunResult(
                    job_id=jid,
                    company=company,
                    title=title,
                    status="ERROR",
                    issue_count=0,
                    error=msg,
                )
            )

    summary = {
        "selected": len(jobs),
        "verified": sum(1 for r in results if r.status == "VERIFIED"),
        "blocked": sum(1 for r in results if r.status == "BLOCKED"),
        "errors": sum(1 for r in results if r.status == "ERROR"),
        "dry_run": sum(1 for r in results if r.status == "DRY_RUN"),
    }
    return {"summary": summary, "results": results}


def _cli() -> None:
    parser = argparse.ArgumentParser(
        description="Generate + verify tailored resumes for APPLY jobs from jobs.db",
    )
    parser.add_argument(
        "--job-id",
        action="append",
        default=[],
        help="Specific job ID to process (repeat flag for multiple IDs)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Write prompts/artifacts but skip LLM calls")
    parser.add_argument("--limit", type=int, default=0, help="Max jobs to process")
    args = parser.parse_args()

    res = auto_tailor_selected_jobs(
        job_ids=args.job_id or None,
        dry_run=args.dry_run,
        limit=args.limit,
    )
    s = res["summary"]
    print(
        "Resume tailor complete: "
        f"selected={s['selected']} verified={s['verified']} blocked={s['blocked']} "
        f"errors={s['errors']} dry_run={s['dry_run']}"
    )


if __name__ == "__main__":
    _cli()
