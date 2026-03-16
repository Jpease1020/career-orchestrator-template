"""Tests for conservative semantic duplicate handling."""

from unittest.mock import patch

import pytest


@pytest.fixture
def tmp_db(tmp_path):
    db = tmp_path / "jobs.db"
    with patch("apps.job_engine.deduper.DB_PATH", db):
        yield db


def test_filter_new_skips_same_company_title_location_source(tmp_db):
    from apps.job_engine.deduper import filter_new

    records = [
        {
            "id": "job-1",
            "title": "Senior AI Engineer",
            "company": "Acme",
            "location": "United States",
            "source": "linkedin_alert",
            "url": "https://example.com/jobs/1",
            "raw": "first role",
        },
        {
            "id": "job-2",
            "title": "Senior AI Engineer",
            "company": "Acme",
            "location": "United States",
            "source": "linkedin_alert",
            "url": "https://example.com/jobs/2",
            "raw": "same role, different listing id",
        },
    ]

    new_records = filter_new(records)

    assert [record["id"] for record in new_records] == ["job-1"]


def test_filter_new_keeps_same_company_title_when_location_differs(tmp_db):
    from apps.job_engine.deduper import filter_new

    records = [
        {
            "id": "job-1",
            "title": "Senior AI Engineer",
            "company": "Acme",
            "location": "New York, NY",
            "source": "linkedin_alert",
            "url": "https://example.com/jobs/1",
            "raw": "ny role",
        },
        {
            "id": "job-2",
            "title": "Senior AI Engineer",
            "company": "Acme",
            "location": "San Francisco, CA",
            "source": "linkedin_alert",
            "url": "https://example.com/jobs/2",
            "raw": "sf role",
        },
    ]

    new_records = filter_new(records)

    assert [record["id"] for record in new_records] == ["job-1", "job-2"]


def test_filter_new_allows_same_semantic_key_after_retention_window(tmp_db):
    from apps.job_engine.deduper import _get_conn, filter_new

    conn = _get_conn()
    conn.execute(
        """
        INSERT INTO jobs (id, title, company, location, source, url, raw, label, seen_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'SKIP', ?)
        """,
        (
            "old-job",
            "Senior AI Engineer",
            "Acme",
            "United States",
            "linkedin_alert",
            "https://example.com/jobs/old",
            "old role",
            "2025-01-01T00:00:00+00:00",
        ),
    )
    conn.commit()
    conn.close()

    new_records = filter_new(
        [
            {
                "id": "job-new",
                "title": "Senior AI Engineer",
                "company": "Acme",
                "location": "United States",
                "source": "linkedin_alert",
                "url": "https://example.com/jobs/new",
                "raw": "fresh repost months later",
            }
        ]
    )

    assert [record["id"] for record in new_records] == ["job-new"]


def test_get_semantic_duplicate_groups_orders_best_candidate_first(tmp_db):
    from apps.job_engine.deduper import _get_conn, get_semantic_duplicate_groups

    conn = _get_conn()
    rows = [
        ("keep-me", "Acme", "Senior AI Engineer", "United States", "linkedin_alert", 72, 80, 0, None, None, None, "2026-03-14T00:00:00+00:00"),
        ("drop-me", "Acme", "Senior AI Engineer", "United States", "linkedin_alert", 70, 60, 0, None, None, None, "2026-03-13T00:00:00+00:00"),
    ]
    for row in rows:
        conn.execute(
            """
            INSERT INTO jobs (
                id, company, title, location, source, label, score, apply_priority,
                applied, user_fit, fit_notes, user_notes, seen_at, scored_at
            ) VALUES (?, ?, ?, ?, ?, 'SELECTIVE', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*row, row[-1]),
        )
    conn.commit()
    conn.close()

    groups = get_semantic_duplicate_groups()

    assert len(groups) == 1
    assert [job["id"] for job in groups[0]] == ["keep-me", "drop-me"]


def test_suppress_semantic_duplicate_clears_notion_link_and_marks_canonical(tmp_db):
    from apps.job_engine.deduper import _get_conn, suppress_semantic_duplicate

    conn = _get_conn()
    conn.execute(
        """
        INSERT INTO jobs (
            id, company, title, location, source, label, score, apply_priority,
            notion_page_id, seen_at, scored_at
        ) VALUES (?, ?, ?, ?, ?, 'SELECTIVE', ?, ?, ?, ?, ?)
        """,
        (
            "dup-job",
            "Acme",
            "Senior AI Engineer",
            "United States",
            "linkedin_alert",
            70,
            60,
            "page-123",
            "2026-03-14T00:00:00+00:00",
            "2026-03-14T00:00:00+00:00",
        ),
    )
    conn.commit()
    conn.close()

    suppress_semantic_duplicate(
        "dup-job",
        canonical_job_id="canonical-job",
        archived_notion_page_id="page-123",
    )

    conn = _get_conn()
    row = conn.execute(
        """
        SELECT label, notion_page_id, archived_notion_page_id, duplicate_of_job_id,
               duplicate_archived_at, apply_priority, reasoning
        FROM jobs
        WHERE id = 'dup-job'
        """
    ).fetchone()
    conn.close()

    assert row["label"] == "SKIP"
    assert row["notion_page_id"] is None
    assert row["archived_notion_page_id"] == "page-123"
    assert row["duplicate_of_job_id"] == "canonical-job"
    assert row["duplicate_archived_at"] is not None
    assert row["apply_priority"] is None
    assert "canonical-job" in row["reasoning"]
