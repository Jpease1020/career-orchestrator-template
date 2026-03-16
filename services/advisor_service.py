"""
advisor_service.py — The "Senior Architect" (GPT-4o) review layer.

This service performs a "Stress Test" on the Builder's initial assessment.
It identifies hidden risks, title inflation, and stack mismatches that
a first-pass model might miss.
"""

import os
from typing import Union

from packages.llm.prompt_runner import run_prompt
from packages.common.logger import get_logger
from packages.common.config import load_profile
from packages.schemas.advisor_review import AdvisorReview
from packages.schemas.builder_output import BuilderOutput

log = get_logger(__name__)

_PROMPT_PATH = os.path.join(os.path.dirname(__file__), "..", "prompts", "advisor_prompt.md")


def _load_advisor_prompt() -> str:
    with open(_PROMPT_PATH, "r") as f:
        return f.read()


def run_advisor_review(
    job_record: dict,
    builder_output: Union[dict, BuilderOutput],
) -> AdvisorReview:
    """Execute the second-opinion review pass using GPT-4o.

    Returns an AdvisorReview instance. On error, returns a safe NEEDS_REVIEW.
    """
    profile = load_profile()
    system_prompt = _load_advisor_prompt()

    # Normalize builder_output to dict for prompt construction
    if isinstance(builder_output, BuilderOutput):
        bo_label = builder_output.proposed_label
        bo_score = builder_output.fit_score
        bo_rationale = builder_output.rationale
        bo_flags = builder_output.ambiguity_flags
    else:
        bo_label = builder_output.get("proposed_label") or builder_output.get("label")
        bo_score = builder_output.get("fit_score")
        bo_rationale = builder_output.get("rationale") or builder_output.get("reasoning")
        bo_flags = builder_output.get("ambiguity_flags", [])

    user_prompt = f"""## CANDIDATE PROFILE
{profile}

## JOB RECORD
Title: {job_record.get('title')}
Company: {job_record.get('company')}
Description: {job_record.get('raw', '')[:2000]}

## BUILDER ASSESSMENT (Claude)
Label: {bo_label}
Score: {bo_score}
Rationale: {bo_rationale}
Ambiguity Flags: {bo_flags}

Perform your stress test. Focus on the judgment a high-volume scorer might miss.
"""

    log.info(f"Running Advisor Review (GPT-4o) for {job_record.get('company')}...")

    try:
        raw = run_prompt(
            system=system_prompt,
            user=user_prompt,
            provider="openai",
            expect_json=True,
        )
        return AdvisorReview.from_legacy(raw)
    except Exception as e:
        log.error(f"Advisor Review failed: {e}")
        return AdvisorReview(
            recommended_label="NEEDS_REVIEW",
            critique_summary=f"Advisor service error: {str(e)}",
            disagreement_type="NONE",
            risk_notes=["System error during review phase"],
            adjusted_score=builder_output.get("fit_score", 0) if isinstance(builder_output, dict) else builder_output.fit_score,
        )
