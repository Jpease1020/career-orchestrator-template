"""
outreach_email.py — Generate a short cold outreach message for a job.

Produces a 100–150 word LinkedIn message asking someone at the company
(a potential referrer or teammate) if they'd be willing to chat about
the role. Referrals are 10x more effective than cold applications.

Usage:
    from apps.job_engine.outreach_email import generate_outreach_email

    message = generate_outreach_email(job_dict)  # plain text, 100–150 words

Called during Notion sync alongside cover letter generation. The message
is embedded in the Notion page body so it's ready to copy-paste when
the user finds a contact at the company.
"""

import json

from packages.common.config import config
from packages.common.logger import get_logger
from packages.llm.prompt_runner import run_prompt

log = get_logger(__name__)

OUTREACH_SYSTEM = """\
You are writing a brief, professional LinkedIn cold outreach message on behalf of a \
software engineer who is job searching.

Goal: ask someone at the target company (a potential referrer, teammate, or hiring \
manager contact) if they'd be open to a 15-minute chat about the role or team.

Rules:
- 100–150 words maximum — keep it tight and easy to skim
- 3 short paragraphs:
    (1) One sentence about who the candidate is and their background angle
    (2) One or two sentences on why THIS company specifically — reference a real technical \
detail from the job posting
    (3) A direct, low-pressure ask for a brief chat
- Personable but not sycophantic — no "I am so excited" or "I would be honored"
- End with exactly this closing sentence: "Happy to share more context — no pressure either way."
- Return ONLY the message body. No subject line. No "Hi [Name]," salutation. \
No sign-off — the candidate will add that themselves.\
"""


def generate_outreach_email(job: dict) -> str:
    """
    Generate a 100–150 word cold outreach message for a job.

    Args:
        job: dict from deduper (DB columns: title, company, raw, role_fit, etc.)

    Returns:
        Plain text outreach message. Returns fallback text on LLM failure.
    """
    best_angles = json.loads(job.get("best_angles") or "[]")

    user_msg = f"""\
## JOB POSTING
Title: {job.get("title", "Unknown")}
Company: {job.get("company", "Unknown")}
Location: {job.get("location") or "Remote"}

Full Text (excerpt for technical context):
{(job.get("raw") or "")[:1500]}

## WHY THIS ROLE FITS THE CANDIDATE
Role fit: {job.get("role_fit") or "N/A"}
Tech fit: {job.get("tech_fit") or "N/A"}
Best angles: {" | ".join(best_angles) if best_angles else "N/A"}

Write the cold outreach message now. Remember: 100–150 words, 3 paragraphs, \
end with the standard closing."""

    try:
        result = run_prompt(
            system=OUTREACH_SYSTEM,
            user=user_msg,
            provider=config.llm_provider,
            model=config.reasoning_model,
            expect_json=False,
            max_tokens=300,
        )

        message = result.strip() if isinstance(result, str) else str(result).strip()
        log.info(
            "Outreach email generated for %s | %s (%d chars)",
            job.get("company", "?")[:20],
            job.get("title", "?")[:35],
            len(message),
        )
        return message

    except Exception as e:
        log.error(
            "Outreach email generation failed for %s | %s: %s",
            job.get("company", "?"),
            job.get("title", "?"),
            e,
        )
        return (
            "[Outreach email generation failed — write manually.]\n\n"
            f"Key angles: {' | '.join(best_angles) if best_angles else 'See scoring details.'}"
        )
