"""Tests for tracker-related deduper additions."""
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture
def tmp_db(tmp_path):
    """Patch DB_PATH to a temp file."""
    db = tmp_path / "jobs.db"
    with patch("apps.job_engine.deduper.DB_PATH", db):
        yield db


def test_last_activity_at_column_exists(tmp_db):
    """DB should have last_activity_at column after migration."""
    from apps.job_engine.deduper import _get_conn
    conn = _get_conn()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()]
    assert "last_activity_at" in cols


def test_get_tracked_jobs_returns_apply_selective(tmp_db):
    """get_tracked_jobs() returns only APPLY/SELECTIVE jobs with notion_page_id set."""
    from apps.job_engine.deduper import _get_conn, get_tracked_jobs

    conn = _get_conn()
    now = "2026-02-26T00:00:00"
    conn.execute(
        "INSERT INTO jobs (id, title, company, label, notion_page_id, seen_at) "
        "VALUES (?,?,?,?,?,?)",
        ("id1", "AI Engineer", "Acme", "APPLY", "page-abc", now),
    )
    conn.execute(
        "INSERT INTO jobs (id, title, company, label, notion_page_id, seen_at) "
        "VALUES (?,?,?,?,?,?)",
        ("id2", "SWE", "Widgets", "SELECTIVE", "page-def", now),
    )
    conn.execute(
        "INSERT INTO jobs (id, title, company, label, notion_page_id, seen_at) "
        "VALUES (?,?,?,?,?,?)",
        ("id3", "Junior Dev", "Corp", "SKIP", None, now),
    )
    conn.commit()

    jobs = get_tracked_jobs()
    assert len(jobs) == 2
    ids = {j["id"] for j in jobs}
    assert "id1" in ids
    assert "id2" in ids
    assert "id3" not in ids


def test_record_email_activity_updates_last_activity_at(tmp_db):
    """record_email_activity() sets last_activity_at on the job row."""
    from apps.job_engine.deduper import _get_conn, record_email_activity

    conn = _get_conn()
    conn.execute(
        "INSERT INTO jobs (id, title, company, label, notion_page_id, seen_at) "
        "VALUES (?,?,?,?,?,?)",
        ("id1", "AI Engineer", "Acme", "APPLY", "page-abc", "2026-02-26T00:00:00"),
    )
    conn.commit()

    record_email_activity("id1")

    row = conn.execute(
        "SELECT last_activity_at FROM jobs WHERE id=?", ("id1",)
    ).fetchone()
    assert row[0] is not None
    assert "2026" in row[0]


def test_get_latest_scored_date_and_jobs_scored_on_date(tmp_db):
    """Should return latest scored day and filter rows by scored date + label."""
    from apps.job_engine.deduper import (
        _get_conn,
        get_jobs_seen_between,
        get_jobs_scored_on_date,
        get_latest_scored_date,
    )

    conn = _get_conn()
    conn.execute(
        "INSERT INTO jobs (id, title, company, label, score, seen_at, scored_at) VALUES (?,?,?,?,?,?,?)",
        ("a1", "Role A", "Acme", "SKIP", 0, "2026-03-05T00:00:00+00:00", "2026-03-05T10:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO jobs (id, title, company, label, score, seen_at, scored_at) VALUES (?,?,?,?,?,?,?)",
        ("a2", "Role B", "Acme", "SELECTIVE", 65, "2026-03-06T00:00:00+00:00", "2026-03-06T10:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO jobs (id, title, company, label, score, seen_at, scored_at) VALUES (?,?,?,?,?,?,?)",
        ("a3", "Role C", "Acme", "SKIP", 15, "2026-03-06T00:00:00+00:00", "2026-03-06T11:00:00+00:00"),
    )
    conn.commit()

    assert get_latest_scored_date() == "2026-03-06"

    rows_all = get_jobs_scored_on_date("2026-03-06")
    assert {r["id"] for r in rows_all} == {"a2", "a3"}

    rows_skip = get_jobs_scored_on_date("2026-03-06", labels=["SKIP"])
    assert {r["id"] for r in rows_skip} == {"a3"}

    rows_seen = get_jobs_seen_between("2026-03-06", "2026-03-06")
    assert {r["id"] for r in rows_seen} == {"a2", "a3"}

    rows_seen_filtered = get_jobs_seen_between("2026-03-05", "2026-03-06", labels=["SELECTIVE"])
    assert {r["id"] for r in rows_seen_filtered} == {"a2"}
