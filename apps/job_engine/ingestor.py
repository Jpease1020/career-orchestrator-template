"""
ingestor.py — multi-source job ingestion. Normalizes all sources to a common JobRecord dict.

Sources:
  - Gmail (recruiter emails + LinkedIn alerts) — always enabled
  - LinkedIn Job Alert emails — always enabled, expands each email into per-job records
  - LinkedIn RSS — always enabled, no auth
  - HN "Who's Hiring" — enabled monthly or manually
  - JobSpy — enabled via JOBSPY_ENABLED=true in .env

JobRecord schema:
  {
    id: str,          # hash of url or (company+title+source)
    title: str,
    company: str,
    location: str,
    remote: bool,
    employment_type: str,   # "full-time" | "contract" | "part-time" | ""
    salary_min: int | None,
    salary_max: int | None,
    salary_confirmed: bool,
    description: str,       # raw text, up to 3000 chars
    url: str,
    source: str,            # "gmail" | "linkedin_alert" | "linkedin_rss" | "hn" | "jobspy"
    raw: str,               # original text for LLM scoring
  }

Run standalone to test (no credentials needed for RSS + HN):
    python apps/job_engine/ingestor.py
"""

import hashlib
import re
from datetime import date, datetime, timezone
from urllib.parse import urljoin, urlparse

import requests

from packages.common.config import config
from packages.common.logger import get_logger
from packages.connectors.gmail import fetch_emails

log = get_logger(__name__)


# ── Helpers ─────────────────────────────────────────────────────────────────


def _job_id(url: str = "", company: str = "", title: str = "", source: str = "") -> str:
    """Stable hash for deduplication. URL-based when available."""
    key = url.strip() if url.strip() else f"{company}|{title}|{source}"
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _extract_salary(text: str) -> tuple[int | None, int | None]:
    """Try to extract min/max salary from text. Returns (None, None) if not found."""
    text = text.replace(",", "")
    # Match patterns like $140k, $140,000, $140k-$160k, $90/hr
    patterns = [
        r"\$(\d+)[kK]\s*[-–]\s*\$?(\d+)[kK]",   # $140k-$160k
        r"\$(\d{3,6})\s*[-–]\s*\$?(\d{3,6})",    # $140000-$160000
        r"\$(\d+)[kK]",                            # $140k (single)
        r"\$(\d{3,6})",                            # $140000 (single)
    ]
    for pattern in patterns:
        m = re.search(pattern, text)
        if m:
            groups = m.groups()
            lo = int(groups[0])
            hi = int(groups[1]) if len(groups) > 1 and groups[1] else lo
            # Normalize k-values
            if lo < 1000:
                lo *= 1000
            if hi < 1000:
                hi *= 1000
            return lo, hi
    return None, None


def _clean_text(text: str, max_chars: int = 3000) -> str:
    """Strip HTML tags, collapse whitespace, truncate."""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_chars]


_URL_RE = re.compile(r"https?://[^\s>)\"']+")


def _extract_urls(text: str) -> list[str]:
    """Extract URLs from text and strip trailing punctuation."""
    urls = []
    for match in _URL_RE.findall(text or ""):
        url = match.rstrip(".,;:!?)]}'\"")
        if url:
            urls.append(url)
    return urls


def _extract_apply_url(subject: str, body: str) -> str:
    """
    Pick the best apply/browse URL from a job email body.

    Prefers direct job URLs (Indeed click trackers, Wellfound/LinkedIn job pages).
    Falls back to known job-board links before returning empty string.
    """
    urls = _extract_urls(body)
    if not urls:
        return ""

    subject_l = (subject or "").lower()

    def score(url: str) -> int:
        u = url.lower()
        score_v = 0

        # Likely non-job links
        if any(bad in u for bad in ("privacy", "legal", "support", "unsubscribe", "optout")):
            score_v -= 50

        # Strong job/application signals
        if any(sig in u for sig in ("/jobs/view/", "job_listing_slug=", "/pagead/clk/", "/rc/clk", "engage.indeed.com")):
            score_v += 40
        if "wellfound.com/jobs" in u:
            score_v += 40
        if "linkedin.com/jobs" in u:
            score_v += 40

        # Generic job hints
        if "job" in u or "apply" in u:
            score_v += 15
        if any(dom in u for dom in ("indeed.com", "wellfound.com", "linkedin.com")):
            score_v += 10

        # Slight boost if the subject is a job alert and this is an Indeed link
        if "job alert" in subject_l and "indeed.com" in u:
            score_v += 5

        return score_v

    ranked_with_scores = sorted(((u, score(u)) for u in urls), key=lambda x: -x[1])
    best, best_score = ranked_with_scores[0]
    return best if best_score > 0 else ""


def _is_likely_job(subject: str, body: str) -> bool:
    """Quick heuristic to filter non-job emails."""
    text = (subject + " " + body[:500]).lower()
    job_signals = [
        "position", "role", "opportunity", "hiring", "engineer",
        "developer", "salary", "compensation", "apply", "job",
        "recruiter", "linkedin", "opening", "full-time", "remote",
    ]
    return any(s in text for s in job_signals)


# ── Source: Gmail ────────────────────────────────────────────────────────────


def ingest_gmail() -> list[dict]:
    """Pull job-related emails from Gmail using queries from config."""
    queries = config.job_engine.get("gmail_queries", [])
    max_results = config.job_engine.get("gmail_max_results", 50)
    records = []

    for query in queries:
        emails = fetch_emails(query, max_results=max_results)
        for email in emails:
            if not _is_likely_job(email["subject"], email["body"]):
                continue

            body = _clean_text(email["body"])
            salary_min, salary_max = _extract_salary(body + email["subject"])
            apply_url = _extract_apply_url(email["subject"], email["body"])

            records.append({
                "id": _job_id(source="gmail", company=email["sender"], title=email["subject"]),
                "title": email["subject"],
                "company": email["sender"],
                "location": "",
                "remote": "remote" in (email["subject"] + body).lower(),
                "employment_type": "",
                "salary_min": salary_min,
                "salary_max": salary_max,
                "salary_confirmed": salary_min is not None,
                "description": body[:3000],
                "url": apply_url,
                "source": "gmail",
                "raw": f"Subject: {email['subject']}\nFrom: {email['sender']}\n\n{body}",
            })

    log.info("Gmail ingestor: %d job records", len(records))
    return records


# ── Source: LinkedIn Job Alert emails ────────────────────────────────────────

_ALERT_SKIP_PHRASES = {
    "top applicant",
    "apply with resume & profile",
    "fast growing",
    "actively hiring",
    "new jobs match",
    "your job alert for",
    "see all jobs",
    "learn why",
    "manage your job alerts",
    "unsubscribe",
}


def _parse_linkedin_alert_body(body: str) -> list[dict]:
    """
    Split a LinkedIn Job Alert email body into per-job dicts.

    Each email's text/plain body contains 6 job blocks separated by lines of
    20+ dashes. Each block has: title, company, location, optional badge lines,
    and a 'View job: <tracking-url>' line.

    Returns list of {title, company, location, url} dicts with normalized URLs.
    """
    segments = re.split(r"-{20,}", body)
    jobs: list[dict] = []

    for segment in segments:
        url_match = re.search(r"View job:\s+(https?://\S+)", segment)
        if not url_match:
            continue

        raw_url = url_match.group(1).rstrip(")>\".")
        id_match = re.search(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)/", raw_url)
        if not id_match:
            continue

        job_id = id_match.group(1)

        before_url = segment[: url_match.start()]
        lines = [l.strip() for l in before_url.split("\n") if l.strip()]
        content_lines = [
            l
            for l in lines
            if not any(skip in l.lower() for skip in _ALERT_SKIP_PHRASES)
            and not re.match(r"^\d+\s+(connection|school alum)", l, re.IGNORECASE)
        ]
        if not content_lines:
            continue

        jobs.append(
            {
                "title": content_lines[0],
                "company": content_lines[1] if len(content_lines) > 1 else "",
                "location": content_lines[2] if len(content_lines) > 2 else "",
                "url": f"https://www.linkedin.com/jobs/view/{job_id}/",
            }
        )

    return jobs


def ingest_linkedin_alerts() -> list[dict]:
    """
    Fetch LinkedIn Job Alert digest emails and expand each into per-job records.

    Alert emails (from jobalerts-noreply@linkedin.com) each contain ~6 jobs in
    their text/plain body. We parse all of them into individual JobRecords.
    """
    query = config.job_engine.get(
        "linkedin_alert_query",
        "from:jobalerts-noreply@linkedin.com newer_than:7d",
    )
    max_results = config.job_engine.get("gmail_max_results", 100)
    emails = fetch_emails(query, max_results=max_results)

    records: list[dict] = []
    seen_ids: set[str] = set()

    for email in emails:
        jobs = _parse_linkedin_alert_body(email["body"])
        for job in jobs:
            job_hash = _job_id(url=job["url"])
            if job_hash in seen_ids:
                continue
            seen_ids.add(job_hash)

            loc_lower = job["location"].lower()
            remote = "remote" in job["title"].lower() or "remote" in loc_lower or loc_lower == "united states"

            records.append(
                {
                    "id": job_hash,
                    "title": job["title"],
                    "company": job["company"],
                    "location": job["location"],
                    "remote": remote,
                    "employment_type": "",
                    "salary_min": None,
                    "salary_max": None,
                    "salary_confirmed": False,
                    "description": f"{job['title']} at {job['company']}\n{job['location']}",
                    "url": job["url"],
                    "source": "linkedin_alert",
                    "raw": f"{job['title']} at {job['company']}\n{job['location']}\n{job['url']}",
                }
            )

    log.info(
        "LinkedIn alert ingestor: %d job records from %d emails", len(records), len(emails)
    )
    return records


# ── Source: LinkedIn Guest Search ─────────────────────────────────────────────
#
# LinkedIn discontinued public RSS feeds (they now return HTML instead of XML).
# We replace them with the same guest API used by the enricher, hitting the
# search endpoint directly.  Each keyword query returns up to 10 job cards.
# The resulting records are stubs (title + company + URL) — the enricher fills
# in the full description via the existing jobPosting guest API.

_LINKEDIN_GUEST_SEARCH = (
    "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
)
_LINKEDIN_JOB_ID_RE = re.compile(r":(\d+)$")
_LINKEDIN_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


def ingest_linkedin_search() -> list[dict]:
    """
    Fetch LinkedIn job listings via the guest search API.

    Uses the same no-auth guest API as the enricher.  Returns stubs
    (title + company + URL, raw < 300 chars) which the enricher then
    fills in with full descriptions.  Replaces the defunct LinkedIn RSS feed.
    """
    from bs4 import BeautifulSoup

    searches = config.job_engine.get("linkedin_rss_searches", [])
    if not searches:
        return []

    seen_ids: set[str] = set()
    records: list[dict] = []

    for keywords in searches:
        try:
            resp = requests.get(
                _LINKEDIN_GUEST_SEARCH,
                params={
                    "keywords": keywords.replace("+", " "),
                    "location":  "United States",
                    "f_WT":      "2",   # remote
                    "start":     "0",
                },
                headers={"User-Agent": _LINKEDIN_UA},
                timeout=10,
            )
            if resp.status_code == 999:
                log.warning("LinkedIn guest search: bot-block (999) for %r — skipping", keywords)
                continue
            if resp.status_code != 200:
                log.warning("LinkedIn guest search: status %d for %r", resp.status_code, keywords)
                continue

            soup = BeautifulSoup(resp.text, "html.parser")
            cards = soup.find_all("div", class_="base-search-card")
            log.info("LinkedIn guest search keywords=%r cards=%d", keywords, len(cards))

            for card in cards:
                urn = card.get("data-entity-urn", "")
                m = _LINKEDIN_JOB_ID_RE.search(urn)
                if not m:
                    continue
                job_id = m.group(1)
                if job_id in seen_ids:
                    continue
                seen_ids.add(job_id)

                url = f"https://www.linkedin.com/jobs/view/{job_id}/"
                title_el   = card.find("h3", class_="base-search-card__title")
                company_el = card.find("h4", class_="base-search-card__subtitle")
                loc_el     = card.find("span", class_="job-search-card__location")

                title   = _clean_text(title_el.get_text()   if title_el   else "")
                company = _clean_text(company_el.get_text() if company_el else "")
                location = _clean_text(loc_el.get_text()    if loc_el     else "Remote")

                if not title:
                    continue

                records.append({
                    "id":               _job_id(url=url),
                    "title":            title,
                    "company":          company,
                    "location":         location,
                    "remote":           True,
                    "employment_type":  "full-time",
                    "salary_min":       None,
                    "salary_max":       None,
                    "salary_confirmed": False,
                    "description":      f"{title} at {company}\n{location}",
                    "url":              url,
                    "source":           "linkedin_search",  # enricher fills full desc
                    "raw":              f"{title} at {company}\n{location}\n{url}",
                })

        except Exception as e:
            log.warning("LinkedIn guest search error for %r: %s", keywords, e)

    log.info("LinkedIn guest search: %d unique jobs from %d queries", len(records), len(searches))
    return records



# ── Source: Hacker News "Who's Hiring" ──────────────────────────────────────


HN_ALGOLIA_URL = "https://hn.algolia.com/api/v1/search"
HN_HIRING_KEYWORDS = [
    "AI engineer", "LLM", "AI integration", "machine learning engineer",
    "staff engineer", "senior engineer", "full stack AI",
]


def ingest_hn_hiring() -> list[dict]:
    """
    Parse the monthly HN 'Who's Hiring' thread.
    Only runs if we're in the first 10 days of the month, or FORCE_HN=true.
    """
    today = date.today()
    force = config.job_engine.get("force_hn", False)
    if today.day > 10 and not force:
        log.info("HN hiring: skipping (day %d of month, runs days 1-10)", today.day)
        return []

    try:
        # Find the most recent "Who is hiring?" story
        search_resp = requests.get(
            HN_ALGOLIA_URL,
            params={
                "query": "Ask HN: Who is hiring?",
                "tags": "story,ask_hn",
                "hitsPerPage": 1,
            },
            timeout=10,
        )
        search_resp.raise_for_status()
        hits = search_resp.json().get("hits", [])
        if not hits:
            log.warning("HN hiring: no story found")
            return []

        story_id = hits[0]["objectID"]
        log.info("HN hiring: found story %s", story_id)

        # Fetch comments (job posts) from the story
        comments_resp = requests.get(
            HN_ALGOLIA_URL,
            params={
                "tags": f"comment,story_{story_id}",
                "hitsPerPage": 100,
            },
            timeout=10,
        )
        comments_resp.raise_for_status()
        comments = comments_resp.json().get("hits", [])

        records = []
        for comment in comments:
            text = _clean_text(comment.get("comment_text", ""))
            if not text or len(text) < 100:
                continue

            # Filter to AI/engineering relevant posts
            text_lower = text.lower()
            if not any(kw.lower() in text_lower for kw in HN_HIRING_KEYWORDS):
                continue

            comment_url = f"https://news.ycombinator.com/item?id={comment['objectID']}"
            salary_min, salary_max = _extract_salary(text)

            # Try to extract company name (often first line of HN job posts)
            first_line = text.split("|")[0].split("\n")[0].strip()
            company = first_line[:60] if len(first_line) < 60 else ""

            records.append({
                "id": _job_id(url=comment_url),
                "title": f"HN: {first_line[:80]}",
                "company": company,
                "location": "",
                "remote": "remote" in text_lower,
                "employment_type": "full-time" if "full-time" in text_lower else "",
                "salary_min": salary_min,
                "salary_max": salary_max,
                "salary_confirmed": salary_min is not None,
                "description": text[:3000],
                "url": comment_url,
                "source": "hn",
                "raw": text,
            })

        log.info("HN hiring ingestor: %d relevant records", len(records))
        return records

    except Exception as e:
        log.error("HN hiring error: %s", e)
        return []


# ── Source: JobSpy (optional) ────────────────────────────────────────────────


def ingest_jobspy() -> list[dict]:
    """
    Scrape multiple job boards via JobSpy.
    Only runs if JOBSPY_ENABLED=true in .env.

    Install: pip install git+https://github.com/speedyapply/JobSpy
    NOT the PyPI 'jobspy' package — that is a different project.
    """
    if not config.jobspy_enabled:
        log.debug("JobSpy disabled (JOBSPY_ENABLED not set)")
        return []

    try:
        from jobspy import scrape_jobs  # type: ignore
    except ImportError:
        log.warning(
            "JobSpy not installed. Run: "
            "pip install git+https://github.com/speedyapply/JobSpy"
        )
        return []

    pool = config.job_engine.get("jobspy_searches_pool")
    if pool:
        batch_size = config.job_engine.get("jobspy_daily_batch_size", 10)
        rotation_mode = config.job_engine.get("jobspy_rotation_mode", "weekday")
        if rotation_mode == "weekday":
            n_buckets = max(1, len(pool) // batch_size)
            bucket = datetime.now(timezone.utc).weekday() % n_buckets
            start = bucket * batch_size
            searches = pool[start : start + batch_size]
            log.info(
                "Query rotation: weekday=%d → bucket %d/%d (pool[%d:%d])",
                datetime.now(timezone.utc).weekday(), bucket, n_buckets, start, start + batch_size,
            )
        else:
            searches = pool  # rotation_mode="none" — use entire pool
    else:
        # Backward compat: fall back to jobspy_searches if pool not defined
        searches = config.job_engine.get("jobspy_searches", [
            {"site_name": ["linkedin", "indeed", "zip_recruiter"],
             "search_term": "AI engineer",
             "location": "Remote",
             "results_wanted": 20},
        ])

    records = []
    search_stats: list[dict] = []
    for params in searches:
        search_term = params.get("search_term", "?")
        sites = ", ".join(params.get("site_name", []))
        try:
            df = scrape_jobs(**params)
            count = len(df)
            search_stats.append({"source": "jobspy", "query": search_term, "sites": sites, "count": count, "warning": ""})
            for _, row in df.iterrows():
                url = str(row.get("job_url", ""))
                description = _clean_text(str(row.get("description", "")))
                salary_min = row.get("min_amount")
                salary_max = row.get("max_amount")

                records.append({
                    "id": _job_id(url=url),
                    "title": str(row.get("title", "")),
                    "company": str(row.get("company", "")),
                    "location": str(row.get("location", "")),
                    "remote": str(row.get("is_remote", "")).lower() == "true",
                    "employment_type": str(row.get("job_type", "")),
                    "salary_min": int(salary_min) if salary_min and str(salary_min) != "nan" else None,
                    "salary_max": int(salary_max) if salary_max and str(salary_max) != "nan" else None,
                    "salary_confirmed": salary_min is not None and str(salary_min) != "nan",
                    "description": description,
                    "url": url,
                    "source": "jobspy",
                    "raw": f"{row.get('title', '')} at {row.get('company', '')}\n\n{description}",
                })
        except Exception as e:
            log.warning("JobSpy error for params %r: %s", search_term, e)
            search_stats.append({"source": "jobspy", "query": search_term, "sites": sites, "count": 0, "warning": str(e)[:80]})

    log.info("JobSpy ingestor: %d records", len(records))
    return records, search_stats


# ── Career page watchlist ─────────────────────────────────────────────────────

_GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
_LEVER_API      = "https://api.lever.co/v0/postings/{slug}?mode=json"
_ASHBY_API      = "https://api.ashbyhq.com/posting-api/job-board/{slug}"

# Whitelist filter for watchlist titles — only ingest engineering/AI/technical roles.
# Excludes recruiters, sales, marketing, ops, finance, design, legal, etc.
# This runs BEFORE dedup/scoring to keep the DB clean and save LLM tokens.
_WATCHLIST_TITLE_INCLUDE = re.compile(
    r"\b("
    # Core engineering roles (engineer/developer/architect are word-boundary safe)
    r"software|engineer|developer|architect|programmer"
    # Web/platform stack
    r"|full[- ]?stack|frontend|back[- ]?end|platform|infrastructure"
    # AI/ML compound terms (standalone "AI"/"ML" too broad — catches PMs, strategists)
    r"|LLM|RAG|NLP|applied[\s\-]ai|applied[\s\-]ml|agentic"
    r"|machine[\s\-]learning|deep[\s\-]learning|generative[\s\-]ai|gen[\s\-]ai"
    # Data/analytics engineering
    r"|data[\s\-]scientist|data[\s\-]engineer|analytics[\s\-]engineer"
    # AI-adjacent specialist titles
    r"|solutions[\s\-]engineer|integration[\s\-]engineer"
    r"|research[\s\-]scientist|research[\s\-]engineer"
    # Anthropic/Scale "Member of Technical Staff" IC titles
    r"|technical[\s\-]staff"
    r")\b",
    re.IGNORECASE,
)


def _watchlist_title_ok(title: str) -> bool:
    """Return True if a watchlist job title is worth ingesting (engineering/AI/technical roles only)."""
    return bool(_WATCHLIST_TITLE_INCLUDE.search(title))


def ingest_career_pages() -> list[dict]:
    """
    Fetch job listings from a curated watchlist of target companies.

    Reads data/watchlist.json (list of {company, ats, slug}) and pulls from the
    public JSON APIs of Greenhouse and Lever — no auth required.

    These roles often surface before they appear on LinkedIn, providing early-mover
    advantage and a natural conversation hook for outreach (referrals).

    Returns a list of JobRecord dicts (source="watchlist").
    """
    import json as _json

    watchlist_path = config.root / "data" / "watchlist.json"
    if not watchlist_path.exists():
        log.debug("No watchlist.json found — skipping career page ingestion")
        return []

    try:
        watchlist = _json.loads(watchlist_path.read_text())
    except Exception as e:
        log.warning("Could not parse watchlist.json: %s", e)
        return []

    records: list[dict] = []

    for entry in watchlist:
        company = entry.get("company", "")
        ats     = entry.get("ats", "")
        slug    = entry.get("slug", "")
        if not (company and ats and slug):
            log.warning("Invalid watchlist entry — skipping: %r", entry)
            continue

        try:
            if ats == "greenhouse":
                resp = requests.get(
                    _GREENHOUSE_API.format(slug=slug),
                    timeout=10,
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                resp.raise_for_status()
                jobs_data = resp.json().get("jobs", [])
                for j in jobs_data:
                    if not _watchlist_title_ok(j.get("title", "")):
                        continue
                    job_url   = j.get("absolute_url", "")
                    content   = _clean_text(j.get("content", ""))
                    loc       = j.get("location", {}).get("name", "") if isinstance(j.get("location"), dict) else ""
                    records.append({
                        "id":               _job_id(url=job_url),
                        "title":            j.get("title", ""),
                        "company":          company,
                        "location":         loc,
                        "remote":           "remote" in loc.lower(),
                        "employment_type":  "full-time",
                        "salary_min":       None,
                        "salary_max":       None,
                        "salary_confirmed": False,
                        "description":      content[:3000],
                        "url":              job_url,
                        "source":           "watchlist",
                        "raw":              f"{j.get('title', '')} at {company}\n{loc}\n\n{content}"[:5000],
                    })

            elif ats == "lever":
                resp = requests.get(
                    _LEVER_API.format(slug=slug),
                    timeout=10,
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                resp.raise_for_status()
                for j in resp.json():
                    if not _watchlist_title_ok(j.get("text", "")):
                        continue
                    job_url   = j.get("hostedUrl", "")
                    desc_plain = _clean_text(j.get("descriptionPlain", ""))
                    cats      = j.get("categories", {}) if isinstance(j.get("categories"), dict) else {}
                    loc       = cats.get("location", "")
                    commitment = cats.get("commitment", "full-time")
                    records.append({
                        "id":               _job_id(url=job_url),
                        "title":            j.get("text", ""),
                        "company":          company,
                        "location":         loc,
                        "remote":           "remote" in commitment.lower() or "remote" in loc.lower(),
                        "employment_type":  commitment,
                        "salary_min":       None,
                        "salary_max":       None,
                        "salary_confirmed": False,
                        "description":      desc_plain[:3000],
                        "url":              job_url,
                        "source":           "watchlist",
                        "raw":              f"{j.get('text', '')} at {company}\n{loc}\n\n{desc_plain}"[:5000],
                    })

            elif ats == "ashby":
                resp = requests.get(
                    _ASHBY_API.format(slug=slug),
                    timeout=10,
                    headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
                )
                resp.raise_for_status()
                jobs_data = resp.json().get("jobs", [])
                for j in jobs_data:
                    if not j.get("isListed", True):
                        continue  # skip unlisted/draft roles
                    if not _watchlist_title_ok(j.get("title", "")):
                        continue
                    job_url   = j.get("externalLink") or j.get("applyUrl") or f"https://jobs.ashbyhq.com/{slug}/{j.get('id', '')}"
                    desc_html = j.get("descriptionHtml", "")
                    # Strip HTML tags for plain-text raw field
                    try:
                        from bs4 import BeautifulSoup as _BS
                        desc_text = _clean_text(_BS(desc_html, "html.parser").get_text(separator="\n"))
                    except Exception:
                        desc_text = desc_html[:3000]
                    loc = j.get("locationName", "")
                    records.append({
                        "id":               _job_id(url=job_url),
                        "title":            j.get("title", ""),
                        "company":          company,
                        "location":         loc,
                        "remote":           "remote" in loc.lower(),
                        "employment_type":  "full-time",
                        "salary_min":       None,
                        "salary_max":       None,
                        "salary_confirmed": False,
                        "description":      desc_text[:3000],
                        "url":              job_url,
                        "source":           "watchlist",
                        "raw":              f"{j.get('title', '')} at {company}\n{loc}\n\n{desc_text}"[:5000],
                    })

            else:
                log.warning("Unknown ATS type %r for %s — skipping", ats, company)
                continue

        except Exception as e:
            log.warning("Career page fetch failed for %s (%s/%s): %s", company, ats, slug, e)

    log.info("Watchlist ingestor: %d records from %d companies (title-filtered)", len(records), len(watchlist))
    return records


# ── Source: YC Work at a Startup ─────────────────────────────────────────────


def ingest_yc_startup() -> list[dict]:
    """
    Scrape YC Work at a Startup for remote full-time engineering roles.

    Uses BeautifulSoup to parse the server-rendered HTML at workatastartup.com/jobs.
    Each page returns up to 30 company blocks; each block contains one or more
    job listings under .job-name anchors, with a sibling .job-details paragraph
    whose spans are [employment_type, location, eng_type].
    """
    from bs4 import BeautifulSoup

    records: list[dict] = []
    seen_urls: set[str] = set()

    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    try:
        resp = requests.get(
            "https://www.workatastartup.com/jobs",
            params={"commitment": "fulltime", "remote": "true", "q": "AI engineer"},
            headers=headers,
            timeout=15,
        )
        if resp.status_code != 200:
            log.warning("YC startup: HTTP %d", resp.status_code)
            return records

        soup = BeautifulSoup(resp.text, "html.parser")

        jobs_list = soup.find(class_="jobs-list")
        if not jobs_list:
            log.warning("YC startup: could not find .jobs-list in page")
            return records

        company_blocks = jobs_list.find_all("div", recursive=False)
        log.debug("YC startup: found %d company blocks", len(company_blocks))

        for blk in company_blocks:
            # Company name lives in .company-details > a > span.font-bold
            company_el = blk.find(class_="company-details")
            bold_span = company_el.find("span", class_="font-bold") if company_el else None
            company = bold_span.get_text(strip=True) if bold_span else "YC Startup"
            # Strip batch suffix e.g. "Acme (W24)" → "Acme"
            company = re.sub(r"\s*\([A-Z]\d+\)\s*$", "", company).strip()

            for jn in blk.find_all(class_="job-name"):
                a = jn.find("a")
                if not a:
                    continue

                raw_href = a.get("href", "").strip()
                if not raw_href:
                    continue
                # Convert relative URLs (e.g. /jobs/12345/title) to absolute
                url = raw_href if raw_href.startswith("http") else f"https://www.workatastartup.com{raw_href}"
                if url in seen_urls:
                    continue
                seen_urls.add(url)

                title = _clean_text(a.get_text(strip=True))
                if not title:
                    continue

                # .job-details p is the immediate sibling of .job-name div
                # spans: [employment_type, location, eng_category]
                details_p = jn.find_next_sibling("p", class_="job-details")
                spans = [s.get_text(strip=True) for s in details_p.find_all("span")] if details_p else []
                employment_type = spans[0] if len(spans) > 0 else ""
                location = spans[1] if len(spans) > 1 else ""

                # Mark remote if "remote" appears anywhere in the location string
                is_remote = "remote" in location.lower()

                salary_min, salary_max = _extract_salary(title + " " + location)

                records.append({
                    "id": _job_id(url=url),
                    "title": title,
                    "company": company,
                    "location": location,
                    "remote": is_remote,
                    "employment_type": employment_type,
                    "salary_min": salary_min,
                    "salary_max": salary_max,
                    "salary_confirmed": salary_min is not None,
                    "description": "",
                    "url": url,
                    "source": "yc_startup",
                    "raw": f"{title} at {company}\n{location}\n{url}",
                })

        log.info("YC startup ingestor: %d records", len(records))

    except Exception as e:
        log.error("YC startup ingestor failed: %s", e)

    return records


# ── Source: Wellfound (formerly AngelList Talent) ────────────────────────────


def ingest_wellfound() -> list[dict]:
    """
    Scrape Wellfound (formerly AngelList) for remote engineering/AI jobs.

    NOTE: Wellfound is protected by DataDome bot detection + Cloudflare. Plain
    HTTP requests receive a 403 with "Please enable JS and disable any ad blocker".
    The site requires a real browser with JavaScript execution and DataDome
    fingerprinting to pass. Selenium/Playwright with stealth plugins or a paid
    proxy service would be required to bypass this reliably.

    As a result, this ingestor returns an empty list and logs a warning.
    Wellfound jobs still enter the pipeline via Gmail — Wellfound sends email
    alerts (from jobs@wellfound.com) which are captured by ingest_gmail().
    """
    from bs4 import BeautifulSoup

    jobs: list[dict] = []
    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
        }
        resp = requests.get(
            "https://wellfound.com/jobs",
            params={"q": "ai engineer", "remote": "true"},
            headers=headers,
            timeout=20,
        )
        if resp.status_code in (403, 429):
            # DataDome/Cloudflare bot protection — not bypassable with plain HTTP.
            # Wellfound jobs still reach the pipeline via email alerts (ingest_gmail).
            log.warning(
                "Wellfound: blocked by bot protection (HTTP %d). "
                "Wellfound jobs are still captured via Gmail alert emails. "
                "To scrape directly, a browser automation tool with stealth "
                "plugins (e.g. playwright-stealth) would be required.",
                resp.status_code,
            )
            return jobs

        if resp.status_code != 200:
            log.warning("Wellfound: unexpected HTTP %d", resp.status_code)
            return jobs

        soup = BeautifulSoup(resp.text, "html.parser")

        # Wellfound uses Next.js — job data is embedded in a __NEXT_DATA__ script tag.
        next_data_tag = soup.find("script", {"id": "__NEXT_DATA__"})
        if not next_data_tag:
            # Fallback: try finding job card anchor links in the HTML directly.
            seen_ids: set[str] = set()
            for card in soup.select(
                "a[href*='/jobs/'], .job-listing, [data-test='JobListingCard']"
            ):
                title = card.get_text(strip=True)[:100]
                url = card.get("href", "")
                if url and not url.startswith("http"):
                    url = "https://wellfound.com" + url
                if not title or not url:
                    continue
                job_id = _job_id(url)
                if job_id in seen_ids:
                    continue
                seen_ids.add(job_id)
                jobs.append({
                    "id": job_id,
                    "title": _clean_text(title),
                    "company": "",
                    "location": "Remote",
                    "remote": True,
                    "employment_type": "",
                    "salary_min": None,
                    "salary_max": None,
                    "salary_confirmed": False,
                    "description": "",
                    "url": url,
                    "source": "wellfound",
                    "raw": f"{title}\nRemote\n{url}",
                })
            log.info("Wellfound ingestor (HTML fallback): %d records", len(jobs))
            return jobs

        import json as _json
        page_data = _json.loads(next_data_tag.string)

        # Navigate to job listings — path varies by Wellfound page version.
        # Common paths: props.pageProps.jobs, props.pageProps.initialData.jobs, etc.
        jobs_data: list = []
        try:
            page_props = page_data.get("props", {}).get("pageProps", {})
            for key in ("jobs", "jobListings", "results", "data"):
                if key in page_props:
                    candidate = page_props[key]
                    if isinstance(candidate, list):
                        jobs_data = candidate
                        break
                    elif isinstance(candidate, dict) and "jobs" in candidate:
                        jobs_data = candidate["jobs"]
                        break
        except Exception:
            pass

        seen_ids_json: set[str] = set()
        for j in jobs_data:
            if not isinstance(j, dict):
                continue
            title = j.get("title") or j.get("name") or ""
            company = (j.get("startup") or {}).get("name") or j.get("company") or "Startup"
            url = j.get("url") or j.get("slug") or ""
            if url and not url.startswith("http"):
                url = "https://wellfound.com/jobs/" + url.lstrip("/")
            if not title:
                continue
            job_id = _job_id(url or f"wellfound-{title}-{company}")
            if job_id in seen_ids_json:
                continue
            seen_ids_json.add(job_id)

            description = _clean_text(j.get("description") or j.get("body") or "")
            salary_min: int | None = None
            salary_max: int | None = None
            comp = j.get("compensation") or j.get("salary") or {}
            if isinstance(comp, dict):
                lo, hi = comp.get("min"), comp.get("max")
                if lo:
                    salary_min = int(lo)
                if hi:
                    salary_max = int(hi)
            if salary_min is None and salary_max is None:
                salary_min, salary_max = _extract_salary(description + " " + title)

            jobs.append({
                "id": job_id,
                "title": _clean_text(title),
                "company": _clean_text(str(company)),
                "location": "Remote",
                "remote": True,
                "employment_type": j.get("jobType") or j.get("employment_type") or "",
                "salary_min": salary_min,
                "salary_max": salary_max,
                "salary_confirmed": salary_min is not None,
                "description": description[:3000],
                "url": url,
                "source": "wellfound",
                "raw": f"{title} at {company}\nRemote\n{description[:500]}",
            })

    except Exception as e:
        log.error("Wellfound ingestor failed: %s", e)

    log.info("Wellfound ingestor: %d records", len(jobs))
    return jobs


# ── Main ingest function ─────────────────────────────────────────────────────


def ingest_all() -> tuple[list[dict], list[dict]]:
    """
    Run all enabled sources and return (jobs, source_stats).

    jobs: combined, deduplicated list of JobRecords
    source_stats: list of {source, query, sites, count, warning} dicts for diagnostics

    Deduplication here is by URL hash only — full DB dedup happens in deduper.py.
    """
    all_records: list[dict] = []
    source_stats: list[dict] = []
    seen_ids: set[str] = set()

    # Non-jobspy sources: return list[dict], we record a single summary entry
    simple_sources = [
        ("gmail",         ingest_gmail,           "gmail"),
        ("linkedin_alert",ingest_linkedin_alerts, "gmail"),
        ("linkedin_rss",  ingest_linkedin_search,  "guest-api"),
        ("hn",            ingest_hn_hiring,        "hn"),
        ("watchlist",     ingest_career_pages,     "direct"),
        ("yc_startup",    ingest_yc_startup,       "web"),
        ("wellfound",     ingest_wellfound,         "web"),
    ]

    for name, fn, sites in simple_sources:
        if name == "linkedin_rss" and not config.job_engine.get("linkedin_rss_enabled", True):  # flag still controls guest search
            log.info("LinkedIn RSS disabled via config — skipping")
            continue
        try:
            records = fn()
            warning = "" if records else ("broken/empty" if name == "linkedin_rss" else "")
            source_stats.append({
                "source": name,
                "query": "configured queries",
                "sites": sites,
                "count": len(records),
                "warning": warning,
            })
            for r in records:
                if r["id"] not in seen_ids:
                    seen_ids.add(r["id"])
                    all_records.append(r)
                else:
                    log.debug("Duplicate within batch: %s", r["id"])
        except Exception as e:
            log.error("Ingestor source=%s failed: %s", name, e)
            source_stats.append({"source": name, "query": "-", "sites": sites, "count": 0, "warning": str(e)[:80]})

    # JobSpy: returns (records, per-search stats)
    try:
        jobspy_records, jobspy_stats = ingest_jobspy()
        source_stats.extend(jobspy_stats)
        for r in jobspy_records:
            if r["id"] not in seen_ids:
                seen_ids.add(r["id"])
                all_records.append(r)
            else:
                log.debug("Duplicate within batch: %s", r["id"])
    except Exception as e:
        log.error("Ingestor source=jobspy failed: %s", e)
        source_stats.append({"source": "jobspy", "query": "-", "sites": "-", "count": 0, "warning": str(e)[:80]})

    log.info("Total ingest: %d unique records across all sources", len(all_records))
    return all_records, source_stats


if __name__ == "__main__":
    print("Testing ingestor (LinkedIn guest search + HN only — no credentials needed)...")
    records = ingest_linkedin_search()
    print(f"LinkedIn guest search: {len(records)} records")
    for r in records[:3]:
        print(f"  {r['company'][:30]:<30} | {r['title'][:50]}")

    hn = ingest_hn_hiring()
    print(f"HN Hiring: {len(hn)} records")
    for r in hn[:3]:
        print(f"  {r['title'][:70]}")
