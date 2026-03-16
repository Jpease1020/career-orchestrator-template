"""
enricher.py — post-ingestion description enrichment for stub job records.

Currently handles: LinkedIn Job Alert stubs (source="linkedin_alert")

LinkedIn alert emails only contain title + company + location + URL.
This module fetches the full job description from LinkedIn's guest API
so the scorer can do a proper LLM evaluation instead of routing everything
to NEEDS_REVIEW.

Also extracts two competitive signals from the same HTML response:
  - posted_days_ago: how recently the job was posted
  - applicant_count: number of applicants already in the pool

The enriched description is written back into the job dict in-place.
If a fetch fails the job is left as a stub — the scorer handles it gracefully.
"""

import re
import time

import requests

from packages.common.logger import get_logger

log = get_logger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────

_LINKEDIN_GUEST_API = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
_FETCH_DELAY_SEC = 1.0
_DESCRIPTION_MAX_CHARS = 3000
_STUB_RAW_THRESHOLD = 300   # raw < this → stub

_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)

_JOB_ID_RE = re.compile(r"/jobs/view/(\d+)/")

# Patterns for competitive signals
_POSTED_RE = re.compile(
    r"(?:posted|reposted)\s+(\d+)\s+(hour|day|week)s?\s+ago",
    re.IGNORECASE,
)
_APPLICANT_RE = re.compile(
    r"([\d,]+)\s+applicants?",
    re.IGNORECASE,
)


# ── Helpers ───────────────────────────────────────────────────────────────────


def _extract_job_id(url: str) -> str | None:
    m = _JOB_ID_RE.search(url)
    return m.group(1) if m else None


def _fetch_description(job_id: str) -> tuple[str | None, int | None, int | None]:
    """
    Fetch full job description + competitive signals from LinkedIn guest API.

    Returns:
        (description, posted_days_ago, applicant_count)
        Any element can be None on failure or if not found in the HTML.
    """
    url = _LINKEDIN_GUEST_API.format(job_id=job_id)
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": _USER_AGENT},
            timeout=10,
        )
    except requests.RequestException as exc:
        log.warning("LinkedIn guest API request error job_id=%s: %s", job_id, exc)
        return None, None, None

    if resp.status_code == 999:
        log.warning("LinkedIn guest API: bot-block (999) for job_id=%s — skipping", job_id)
        return None, None, None
    if resp.status_code != 200:
        log.warning("LinkedIn guest API: status %d for job_id=%s", resp.status_code, job_id)
        return None, None, None

    try:
        from bs4 import BeautifulSoup  # lazy import — only loaded when fetching
        soup = BeautifulSoup(resp.text, "html.parser")

        # ── Description ──────────────────────────────────────────────────────
        desc_div = soup.find("div", class_="show-more-less-html__markup")
        if desc_div:
            description = desc_div.get_text(separator="\n").strip()[:_DESCRIPTION_MAX_CHARS]
        else:
            # Fallback: strip all HTML and use body text
            body_text = soup.get_text(separator="\n").strip()
            description = body_text[:_DESCRIPTION_MAX_CHARS] if len(body_text) > 100 else None

        # ── Posting age ──────────────────────────────────────────────────────
        # "Posted 3 days ago" / "Reposted 2 weeks ago" / "Posted 4 hours ago"
        posted_days_ago = None
        m = _POSTED_RE.search(resp.text)
        if m:
            num = int(m.group(1))
            unit = m.group(2).lower()
            if unit == "hour":
                posted_days_ago = 0      # less than one full day
            elif unit == "day":
                posted_days_ago = num
            elif unit == "week":
                posted_days_ago = num * 7

        # ── Applicant count ──────────────────────────────────────────────────
        # "1,234 applicants" / "Over 200 applicants" / "Be an early applicant"
        applicant_count = None
        m = _APPLICANT_RE.search(resp.text)
        if m:
            raw_num = m.group(1).replace(",", "")
            try:
                applicant_count = int(raw_num)
            except ValueError:
                pass

        return description, posted_days_ago, applicant_count

    except Exception as exc:
        log.warning("LinkedIn guest API: parse error for job_id=%s: %s", job_id, exc)
        return None, None, None


# ── Main export ───────────────────────────────────────────────────────────────


def enrich_linkedin_alert_stubs(jobs: list[dict]) -> list[dict]:
    """
    Enrich linkedin_alert job records that have stub descriptions.

    Fetches the full job description (+ posting age and applicant count)
    from LinkedIn's guest API for every stub.
    Non-alert jobs and already-enriched jobs are untouched.
    Falls back gracefully on any fetch failure (job stays as stub).

    Returns the same list (mutations are in-place).
    """
    stubs = [
        j for j in jobs
        if j.get("source") in ("linkedin_alert", "linkedin_search")
        and len(j.get("raw", "")) < _STUB_RAW_THRESHOLD
    ]

    if not stubs:
        return jobs

    log.info("Enriching %d linkedin stub jobs (linkedin_alert + linkedin_search)...", len(stubs))

    fetch_attempted = 0
    fetch_succeeded = 0

    for job in stubs:
        job_id = _extract_job_id(job.get("url", ""))
        if not job_id:
            log.debug("No job ID in URL: %s", job.get("url", ""))
            continue

        fetch_attempted += 1
        description, posted_days_ago, applicant_count = _fetch_description(job_id)
        time.sleep(_FETCH_DELAY_SEC)

        if description:
            fetch_succeeded += 1
            job["description"] = description
            job["raw"] = (
                f"{job['title']} at {job['company']}\n"
                f"{job['location']}\n\n"
                f"{description}"
            )
            # Attach competitive signals to the job dict (used by scorer + persisted below)
            if posted_days_ago is not None:
                job["posted_days_ago"] = posted_days_ago
            if applicant_count is not None:
                job["applicant_count"] = applicant_count

            # Persist raw, description, and competitive signals to DB
            if job.get("id"):
                try:
                    from apps.job_engine.deduper import mark_enriched
                    mark_enriched(
                        job_id=job["id"],
                        raw=job["raw"],
                        description=description,
                        posted_days_ago=posted_days_ago,
                        applicant_count=applicant_count,
                    )
                except Exception as e:
                    log.warning("mark_enriched failed: %s", e)
        else:
            log.debug("No description fetched: %s | %s", job.get("company", "?"), job.get("title", ""))

    log.info(
        "Enrichment complete: %d/%d fetches succeeded",
        fetch_succeeded,
        fetch_attempted,
    )
    return jobs
