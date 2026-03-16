"""
notion_sync.py — Sync APPLY/SELECTIVE jobs to a Notion database.

Each job becomes one Notion page with:
  - Properties: label, score, company, salary, url, Applied checkbox,
    Referral Attempted checkbox, Status select, Date Added, Reasoning
  - Page body: full cover letter + scoring details (fit analysis, best
    angles, risks, original cover bullets)

Called automatically at the end of each job engine run. Idempotent —
tracks synced jobs via notion_page_id column in the DB.

Usage:
    from apps.job_engine.notion_sync import sync_jobs_to_notion

    synced = sync_jobs_to_notion()   # returns int: number synced
"""

import json
from datetime import datetime, timezone

from notion_client.errors import APIResponseError

from apps.job_engine.cover_letter import generate_cover_letter
from apps.job_engine.deduper import (
    get_synced_jobs,
    get_unsynced_jobs,
    mark_feedback,
    mark_notion_synced,
    mark_outreach_feedback,
    mark_outreach_generated,
)
from apps.job_engine.contact_finder import generate_contact_search_urls
from apps.job_engine.outreach_email import generate_outreach_email
from packages.common.config import config
from packages.common.logger import get_logger
from packages.connectors.notion import (
    _bookmark_block,
    _bullet_block,
    _get_client,
    _heading_block,
    _paragraph_block,
)

log = get_logger(__name__)


def _is_configured() -> bool:
    return bool(config.notion_sync_enabled and config.notion_jobs_database_id)


def _fmt_salary(job: dict) -> str:
    lo = job.get("salary_min")
    hi = job.get("salary_max")
    if lo and hi:
        return f"${lo:,}–${hi:,}"
    if lo:
        return f"${lo:,}+"
    return "Not listed"


def _build_page_properties(job: dict, allowed_props: set[str] | None = None) -> dict:
    """Build the Notion property dict for a job record."""
    title_text = f"{job.get('title', 'Unknown')} — {job.get('company', 'Unknown')}"
    label = job.get("label", "SELECTIVE")
    source = job.get("source", "jobspy")
    location = job.get("location") or "Remote"
    today = datetime.now(timezone.utc).date().isoformat()

    props = {
        "Name": {"title": [{"text": {"content": title_text[:2000]}}]},
        "Company": {"rich_text": [{"text": {"content": (job.get("company") or "")[:2000]}}]},
        "Label": {"select": {"name": label}},
        "Score": {"number": job.get("score") or 0},
        "Location": {"rich_text": [{"text": {"content": location[:2000]}}]},
        "Salary": {"rich_text": [{"text": {"content": _fmt_salary(job)}}]},
        "Applied": {"checkbox": False},
        "Referral Attempted": {"checkbox": False},
        "Fit": {"select": None},
        "Fit Notes": {"rich_text": [{"text": {"content": ""}}]},
        "Notes": {"rich_text": [{"text": {"content": ""}}]},
        "Status": {"select": {"name": "New"}},
        "Date Added": {"date": {"start": today}},
        "Reasoning": {
            "rich_text": [{"text": {"content": (job.get("reasoning") or "")[:2000]}}]
        },
    }

    # Source select — only set if source is a known option
    if source in ("jobspy", "hn", "gmail", "watchlist"):
        props["Source"] = {"select": {"name": source}}

    # URL — omit if null (Notion rejects null url values)
    url = job.get("url")
    if url:
        props["URL"] = {"url": url}

    # Networking workflow properties (blank by default — user fills in Connection)
    props["Connection"] = {"rich_text": [{"text": {"content": ""}}]}
    props["Outreach Status"] = {"select": {"name": "None"}}

    # Competitive signals (from enricher — may not be present for all jobs)
    if job.get("posted_days_ago") is not None:
        props["Posted (days ago)"] = {"number": job["posted_days_ago"]}
    if job.get("applicant_count") is not None:
        props["Applicants"] = {"number": job["applicant_count"]}
    if job.get("apply_priority") is not None:
        props["Apply Priority"] = {"number": int(job["apply_priority"])}
    if job.get("recommended_resume"):
        props["Recommended Resume"] = {
            "rich_text": [{"text": {"content": str(job["recommended_resume"])[:2000]}}]
        }
    if job.get("apply_plan"):
        props["Apply Plan"] = {
            "rich_text": [{"text": {"content": str(job["apply_plan"])[:2000]}}]
        }
    if job.get("resume_clean_path"):
        props["Resume Ready"] = {"checkbox": True}
        props["Resume Path"] = {
            "rich_text": [{"text": {"content": str(job["resume_clean_path"])[:2000]}}]
        }

    if allowed_props is not None:
        dropped = [k for k in props.keys() if k not in allowed_props]
        props = {k: v for k, v in props.items() if k in allowed_props}
        if dropped:
            log.debug("Notion schema missing properties (skipping): %s", ", ".join(sorted(dropped)))

    return props


def _build_refresh_properties(job: dict, allowed_props: set[str] | None = None) -> dict:
    """
    Build safe update properties for already-synced pages.

    Intentionally excludes user-managed Notion fields like Applied/Fit/Notes/Status.
    """
    props = {
        "Label": {"select": {"name": job.get("label", "SELECTIVE")}},
        "Score": {"number": job.get("score") or 0},
        "Reasoning": {
            "rich_text": [{"text": {"content": (job.get("reasoning") or "")[:2000]}}]
        },
    }
    if job.get("apply_priority") is not None:
        props["Apply Priority"] = {"number": int(job["apply_priority"])}
    if job.get("recommended_resume"):
        props["Recommended Resume"] = {
            "rich_text": [{"text": {"content": str(job["recommended_resume"])[:2000]}}]
        }
    if job.get("apply_plan"):
        props["Apply Plan"] = {
            "rich_text": [{"text": {"content": str(job["apply_plan"])[:2000]}}]
        }
    props["Resume Ready"] = {"checkbox": bool(job.get("resume_clean_path"))}
    if job.get("resume_clean_path"):
        props["Resume Path"] = {
            "rich_text": [{"text": {"content": str(job["resume_clean_path"])[:2000]}}]
        }

    if allowed_props is not None:
        props = {k: v for k, v in props.items() if k in allowed_props}
    return props


_MANAGED_DB_PROPS: dict[str, dict] = {
    "Notes": {"rich_text": {}},
    "Resume Ready": {"checkbox": {}},
    "Resume Path": {"rich_text": {}},
    "Apply Priority": {"number": {}},
    "Recommended Resume": {"rich_text": {}},
    "Apply Plan": {"rich_text": {}},
}


def _ensure_notion_db_properties(client, db_id: str, existing: set[str]) -> set[str]:
    """Patch DB schema to add any managed properties that are missing.

    Notion does not auto-create properties when a page is created with an
    unrecognised property name — the property is silently dropped. This
    function explicitly adds any missing managed properties to the database
    schema so they appear as columns before any page is created.

    Returns the updated set of allowed property names.
    """
    to_add = {k: v for k, v in _MANAGED_DB_PROPS.items() if k not in existing}
    if not to_add:
        return existing

    db = None
    try:
        db = client.databases.retrieve(database_id=db_id)
        data_sources = db.get("data_sources") or []

        if isinstance(data_sources, list) and data_sources and hasattr(client, "data_sources"):
            updated_any = False
            for ds in data_sources:
                ds_id = ds.get("id")
                if not ds_id:
                    continue
                client.data_sources.update(data_source_id=ds_id, properties=to_add)
                updated_any = True
            if updated_any:
                log.info("Notion: requested missing data source properties: %s", list(to_add.keys()))
        else:
            client.databases.update(database_id=db_id, properties=to_add)
            log.info("Notion: requested missing DB properties: %s", list(to_add.keys()))
    except Exception as e:
        log.warning("Notion: failed to add DB properties (non-fatal): %s", e)
        return existing

    confirmed = _get_database_property_names(client, db_id)
    if confirmed is None:
        return existing

    added = sorted(set(to_add.keys()).intersection(confirmed))
    still_missing = sorted(set(to_add.keys()) - set(confirmed))
    if added:
        log.info("Notion: confirmed managed properties: %s", added)
    if still_missing:
        log.warning(
            "Notion: managed properties still unavailable after update; skipping them for now: %s",
            ", ".join(still_missing),
        )
    return confirmed


def _get_database_property_names(client, db_id: str) -> set[str] | None:
    """Return property names from the target Notion database (or None on failure)."""
    try:
        db = client.databases.retrieve(database_id=db_id)
        # Older Notion API shape: properties are on the database object.
        props = db.get("properties")
        if isinstance(props, dict) and props:
            return set(props.keys())

        # Newer Notion API shape: database points to one or more data sources,
        # and properties live on the data source object.
        data_sources = db.get("data_sources") or []
        if isinstance(data_sources, list) and data_sources and hasattr(client, "data_sources"):
            for ds in data_sources:
                ds_id = ds.get("id")
                if not ds_id:
                    continue
                ds_obj = client.data_sources.retrieve(data_source_id=ds_id)
                ds_props = ds_obj.get("properties")
                if isinstance(ds_props, dict) and ds_props:
                    return set(ds_props.keys())

        log.warning("Notion database has no properties visible (db=%s)", db_id)
        return set()
    except Exception as e:
        log.warning("Could not read Notion database schema (db=%s): %s", db_id, e)
        return None


def _build_page_body(
    cover_letter_text: str,
    outreach_email_text: str,
    job: dict,
    cover_bullets: list[str],
    risks: list[str],
    best_angles: list[str],
) -> list[dict]:
    """Build Notion block children for the page body."""
    blocks: list[dict] = []

    # --- Outreach Email section (copy-paste ready for LinkedIn cold outreach) ---
    blocks.append(_heading_block("Outreach Email", level=1))
    outreach_paras = [p.strip() for p in outreach_email_text.split("\n\n") if p.strip()]
    if outreach_paras:
        for para in outreach_paras:
            blocks.append(_paragraph_block(" ".join(para.splitlines())))
    else:
        blocks.append(_paragraph_block(outreach_email_text or "(No outreach email generated)"))

    # --- Cover Letter section ---
    blocks.append(_heading_block("Cover Letter", level=1))
    # Split letter into paragraphs on blank lines
    paragraphs = [p.strip() for p in cover_letter_text.split("\n\n") if p.strip()]
    if paragraphs:
        for para in paragraphs:
            # Further split on single newlines within a paragraph
            text = " ".join(para.splitlines())
            blocks.append(_paragraph_block(text))
    else:
        blocks.append(_paragraph_block(cover_letter_text or "(No cover letter generated)"))

    # --- Scoring Details section ---
    blocks.append(_heading_block("Scoring Details", level=1))

    # Fit analysis
    blocks.append(_heading_block("Fit Analysis", level=2))
    comp_fit = job.get("comp_fit") or ""
    role_fit = job.get("role_fit") or ""
    tech_fit = job.get("tech_fit") or ""
    if comp_fit:
        blocks.append(_bullet_block(f"Comp: {comp_fit}"))
    if role_fit:
        blocks.append(_bullet_block(f"Role: {role_fit}"))
    if tech_fit:
        blocks.append(_bullet_block(f"Tech: {tech_fit}"))
    if not (comp_fit or role_fit or tech_fit):
        reasoning = job.get("reasoning") or ""
        if reasoning:
            blocks.append(_paragraph_block(reasoning))

    # Best Angles
    if best_angles:
        blocks.append(_heading_block("Best Angles", level=2))
        for angle in best_angles:
            blocks.append(_bullet_block(angle))

    # Risks
    if risks:
        blocks.append(_heading_block("Risks", level=2))
        for risk in risks:
            blocks.append(_bullet_block(risk))

    # Original Cover Bullets
    if cover_bullets:
        blocks.append(_heading_block("Cover Bullets", level=2))
        for bullet in cover_bullets:
            blocks.append(_bullet_block(bullet))

    # --- Find Contacts section (LinkedIn people-search URLs) ---
    company = job.get("company", "")
    if company:
        try:
            urls = generate_contact_search_urls(company)
            blocks.append(_heading_block("\U0001f517 Find Contacts", level=1))
            blocks.append(_bookmark_block(urls["hiring_manager_url"], f"Hiring Managers at {company}"))
            blocks.append(_bookmark_block(urls["recruiter_url"], f"Recruiters at {company}"))
            blocks.append(_bookmark_block(urls["team_url"], f"Engineers at {company}"))
        except Exception:
            pass  # Non-fatal — page still created without contact links

    # --- Resume section (Google Doc link if configured) ---
    variant_key = job.get("recommended_resume", "")
    variant_urls = config.job_engine.get("resume_variant_urls", {})
    gdoc_url = variant_urls.get(variant_key, "")
    if gdoc_url:
        blocks.append(_heading_block("\U0001f4c4 Resume", level=1))
        blocks.append(_bookmark_block(gdoc_url, f"Open {variant_key} resume in Google Docs"))

    return blocks


def _sync_one_job(
    client,
    db_id: str,
    job: dict,
    cover_letter_text: str,
    outreach_email_text: str,
    allowed_props: set[str] | None = None,
) -> str | None:
    """Create one Notion page for a job. Returns page ID on success, None on failure."""
    try:
        cover_bullets = json.loads(job.get("cover_bullets") or "[]")
        risks = json.loads(job.get("risks") or "[]")
        best_angles = json.loads(job.get("best_angles") or "[]")

        properties = _build_page_properties(job, allowed_props=allowed_props)
        if "Name" not in properties:
            raise ValueError("Notion database is missing required 'Name' property")
        body = _build_page_body(
            cover_letter_text, outreach_email_text, job, cover_bullets, risks, best_angles
        )

        page = client.pages.create(
            parent={"database_id": db_id},
            properties=properties,
            children=body[:90],  # Notion API limit per create call
        )
        return page.get("id")

    except APIResponseError as e:
        log.error(
            "Notion API error syncing %s | %s: %s",
            job.get("company", "?"),
            job.get("title", "?"),
            e,
        )
        return None
    except Exception as e:
        log.error(
            "Unexpected error syncing %s | %s: %s",
            job.get("company", "?"),
            job.get("title", "?"),
            e,
        )
        return None


def _refresh_synced_pages(client, jobs: list[dict], allowed_props: set[str] | None = None) -> int:
    """Update strategy/scoring fields on already-synced Notion pages."""
    updated = 0
    for job in jobs:
        page_id = job.get("notion_page_id")
        if not page_id:
            continue
        props = _build_refresh_properties(job, allowed_props=allowed_props)
        if not props:
            continue
        try:
            client.pages.update(page_id=page_id, properties=props)
            updated += 1
        except Exception as e:
            log.warning(
                "Notion refresh failed for %s | %s (%s): %s",
                job.get("company", "?")[:25],
                job.get("title", "?")[:40],
                str(page_id)[:8],
                e,
            )
    return updated


def sync_jobs_to_notion(dry_run: bool = False) -> int:
    """
    Sync all unsynced APPLY/SELECTIVE jobs to the Notion jobs database.

    Generates a 4-paragraph cover letter for each job (LLM call).
    Marks jobs as synced in the DB via notion_page_id column.

    Args:
        dry_run: Log what would be synced without creating pages.

    Returns:
        Number of jobs successfully synced (0 on misconfiguration or empty queue).
    """
    if not _is_configured():
        log.info("Notion sync not configured (notion_sync.enabled=false or no database_id) — skipping")
        return 0

    jobs = get_unsynced_jobs(labels=["APPLY", "SELECTIVE"])
    synced_jobs = get_synced_jobs(labels=["APPLY", "SELECTIVE"])
    if not jobs and not synced_jobs:
        log.info("Notion sync: no APPLY/SELECTIVE jobs to sync or refresh")
        return 0

    log.info("Notion sync: %d new job(s), %d synced job(s) to refresh", len(jobs), len(synced_jobs))

    if dry_run:
        for job in jobs:
            log.info(
                "[DRY RUN] would sync: [%s] %s | %s | score=%s",
                job.get("label"),
                job.get("company", "?"),
                job.get("title", "?"),
                job.get("score"),
            )
        for job in synced_jobs[:10]:
            log.info(
                "[DRY RUN] would refresh: [%s] p=%s %s | %s",
                job.get("label"),
                job.get("apply_priority"),
                job.get("company", "?"),
                job.get("title", "?"),
            )
        return 0

    client = _get_client()
    db_id = config.notion_jobs_database_id
    allowed_props = _get_database_property_names(client, db_id)

    if allowed_props is not None:
        allowed_props = _ensure_notion_db_properties(client, db_id, allowed_props)

    if allowed_props is not None and "Name" not in allowed_props:
        log.error("Notion sync: target database is missing required property 'Name' (db=%s)", db_id)
        return 0

    if allowed_props is not None:
        # Union across all jobs to catch optional properties (e.g. salary, applicant_count)
        # that may only appear on some records
        expected: set[str] = set()
        for j in jobs:
            expected |= set(_build_page_properties(j).keys())
        missing = sorted(expected - allowed_props)
        if missing:
            log.warning("Notion sync: database is missing properties; continuing without them: %s", ", ".join(missing))

    synced = 0

    for job in jobs:
        log.info(
            "Notion sync: [%s] %s | %s",
            job.get("label"),
            job.get("company", "?")[:25],
            job.get("title", "?")[:45],
        )

        cover_letter = generate_cover_letter(job)
        outreach_email = generate_outreach_email(job)
        page_id = _sync_one_job(
            client,
            db_id,
            job,
            cover_letter,
            outreach_email,
            allowed_props=allowed_props,
        )

        if page_id:
            mark_notion_synced(job["id"], page_id)
            mark_outreach_generated(job["id"], outreach_email)
            synced += 1
            log.info("  ✓ Synced → Notion page %s", page_id[:8])
        else:
            log.warning("  ✗ Failed to sync job %s", job.get("id", "?")[:12])


    refreshed = _refresh_synced_pages(client, synced_jobs, allowed_props=allowed_props)
    log.info(
        "Notion sync complete: %d/%d new synced, %d/%d refreshed",
        synced, len(jobs), refreshed, len(synced_jobs),
    )
    return synced


def sync_feedback_from_notion() -> int:
    """
    Read user-set fields from all synced Notion job pages → update SQLite.

    Reads:
      - Applied (checkbox) — user checked when they submitted an application
      - Fit (select)       — user rating: Strong / Good / OK / Weak / No Thanks
      - Fit Notes (text)   — free-form notes on why the job is/isn't a good match

    Safe to call on every run — uses COALESCE so existing fit data is never
    overwritten by a None value if the user hasn't rated a job yet.

    Returns:
        Number of pages successfully synced back.
    """
    if not _is_configured():
        log.info("Notion feedback sync: not configured — skipping")
        return 0

    import sqlite3
    from apps.job_engine.deduper import DB_PATH

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, notion_page_id FROM jobs WHERE notion_page_id IS NOT NULL"
    ).fetchall()
    conn.close()

    if not rows:
        log.info("Notion feedback sync: no synced jobs found")
        return 0

    client = _get_client()
    synced = 0

    for row in rows:
        job_id = row["id"]
        page_id = row["notion_page_id"]
        try:
            page = client.pages.retrieve(page_id)
            props = page.get("properties", {})

            applied = int(props.get("Applied", {}).get("checkbox", False))
            fit_obj = (props.get("Fit") or {}).get("select") or {}
            user_fit = fit_obj.get("name")  # "Strong" / "Good" / "OK" / "Weak" / "No Thanks" / None
            fit_rich = (props.get("Fit Notes") or {}).get("rich_text", [])
            fit_notes = fit_rich[0]["plain_text"] if fit_rich else None
            notes_rich = (props.get("Notes") or {}).get("rich_text", [])
            user_notes = notes_rich[0]["plain_text"] if notes_rich else None

            # Outreach tracking
            outreach_obj = (props.get("Outreach Status") or {}).get("select") or {}
            outreach_status = outreach_obj.get("name")  # "None" / "Contacted" / "Replied" / etc.
            connection_rich = (props.get("Connection") or {}).get("rich_text", [])
            contact_name = connection_rich[0]["plain_text"] if connection_rich else None

            mark_feedback(job_id, applied=applied, user_fit=user_fit,
                          fit_notes=fit_notes, user_notes=user_notes)
            mark_outreach_feedback(job_id, outreach_status=outreach_status, contact_name=contact_name)
            synced += 1

        except Exception as e:
            log.warning("Feedback sync failed for page %s: %s", page_id[:8], e)

    log.info("Notion feedback sync: %d/%d pages read back", synced, len(rows))
    return synced
