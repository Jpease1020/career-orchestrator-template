"""Tests for uncapped apply queue retrieval."""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest


@pytest.fixture
def tmp_db(tmp_path):
    db = tmp_path / "jobs.db"
    with patch("apps.job_engine.deduper.DB_PATH", db):
        yield db


def test_get_apply_queue_returns_all_above_threshold(tmp_db):
    from apps.job_engine.deduper import _get_conn, get_apply_queue, mark_apply_strategy

    conn = _get_conn()
    now = datetime.now(timezone.utc).isoformat()

    for jid, label, score, pri in [
        ("j1", "APPLY", 92, 90),
        ("j2", "APPLY", 88, 86),
        ("j3", "SELECTIVE", 77, 80),
        ("j4", "SELECTIVE", 70, 74),
    ]:
        conn.execute(
            """
            INSERT INTO jobs (id, title, company, label, score, seen_at, scored_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (jid, f"Title {jid}", f"Co {jid}", label, score, now, now),
        )
    conn.commit()
    conn.close()

    for jid, _, _, pri in [
        ("j1", "APPLY", 92, 90),
        ("j2", "APPLY", 88, 86),
        ("j3", "SELECTIVE", 77, 80),
        ("j4", "SELECTIVE", 70, 74),
    ]:
        mark_apply_strategy(
            jid,
            recommended_resume="AI_SOLUTIONS_ENGINEER",
            apply_priority=pri,
            apply_plan="Use variant",
            resume_clean_path="/tmp/resume.md",
        )

    rows = get_apply_queue(min_priority=75)
    ids = [r["id"] for r in rows]

    assert ids == ["j1", "j2", "j3"]
