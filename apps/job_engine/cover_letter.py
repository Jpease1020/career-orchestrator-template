"""
cover_letter.py — Generate a 4-paragraph cover letter for a scored job.

Usage:
    from apps.job_engine.cover_letter import generate_cover_letter

    letter = generate_cover_letter(job_dict)  # plain text, 300-400 words

Called at Notion sync time for each APPLY/SELECTIVE job. Draws only from
PROFILE.md experience — never fabricates. Returns fallback text on LLM failure.
"""

import json

from packages.common.config import config, load_profile
from packages.common.logger import get_logger
from packages.llm.prompt_runner import run_prompt

log = get_logger(__name__)

# Load PROFILE.md once at module import time (same helper used by scorer.py)
_PROFILE = load_profile()

COVER_LETTER_SYSTEM = """\
You are a professional cover letter writer. Write a 4-paragraph cover letter in first person.

Paragraph 1 — Intro: Why THIS specific company/role is compelling. Reference one specific \
detail from the job posting. End with a clear statement of interest. No "I am excited to apply" \
or "I believe I would be a great fit" filler.

Paragraph 2 — Experience match: Lead with the single most relevant accomplishment that maps \
directly to the role's primary requirement. Be specific — include numbers and outcomes where \
available from the profile.

Paragraph 3 — Why them: Connect the candidate's current direction (building LLM-powered systems, \
applied AI workflows) to where this company is going. Show you understand their technical bet.

Paragraph 4 — Close: Confident. Offer to discuss specific technical details. No generic fluff. \
Sign off with the candidate's name from the profile.

Rules:
- Draw ONLY from the provided candidate profile — never fabricate experience or credentials
- No bullet points, no headers — paragraphs only
- 300-400 words total
- Do not use phrases like "I am writing to" or "I am thrilled"
- Return ONLY the letter text, nothing else\
"""


def _fmt_salary(job: dict) -> str:
    lo = job.get("salary_min")
    hi = job.get("salary_max")
    if lo and hi:
        return f"${lo:,}–${hi:,}"
    if lo:
        return f"${lo:,}+"
    return "Not listed"


def generate_cover_letter(job: dict) -> str:
    """
    Generate a 4-paragraph cover letter for a scored job.

    Args:
        job: dict from deduper (all DB columns, cover_bullets as JSON string)

    Returns:
        Plain text cover letter (4 paragraphs). Returns fallback message on failure.
    """
    try:
        cover_bullets = json.loads(job.get("cover_bullets") or "[]")
        risks = json.loads(job.get("risks") or "[]")
        best_angles = json.loads(job.get("best_angles") or "[]")

        user_msg = f"""\
## CANDIDATE PROFILE
{_PROFILE}

## JOB POSTING
Title: {job.get("title", "Unknown")}
Company: {job.get("company", "Unknown")}
Location: {job.get("location") or "Remote"}
Salary: {_fmt_salary(job)}

Full Description:
{(job.get("raw") or "")[:3000]}

## SCORING CONTEXT (use as input — rewrite as flowing prose, do not quote directly)
Reasoning: {job.get("reasoning") or ""}
Best Angles: {" | ".join(best_angles) if best_angles else "N/A"}
Cover Bullets: {" | ".join(cover_bullets) if cover_bullets else "N/A"}
Role Fit: {job.get("role_fit") or ""}
Tech Fit: {job.get("tech_fit") or ""}

Write the 4-paragraph cover letter now."""

        result = run_prompt(
            system=COVER_LETTER_SYSTEM,
            user=user_msg,
            provider=config.llm_provider,
            model=config.reasoning_model,
            expect_json=False,
            max_tokens=1024,
        )

        # run_prompt returns str when expect_json=False
        letter = result.strip() if isinstance(result, str) else str(result).strip()
        log.info(
            "Cover letter generated for %s | %s (%d chars)",
            job.get("company", "?")[:20],
            job.get("title", "?")[:35],
            len(letter),
        )
        return letter

    except Exception as e:
        log.error(
            "Cover letter generation failed for %s | %s: %s",
            job.get("company", "?"),
            job.get("title", "?"),
            e,
        )
        return (
            "[Cover letter generation failed — write manually using the cover bullets below.]\n\n"
            f"Cover bullets:\n"
            + "\n".join(f"- {b}" for b in json.loads(job.get("cover_bullets") or "[]"))
        )
