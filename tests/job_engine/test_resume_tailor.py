"""Tests for DB-backed resume tailoring pipeline."""

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture
def tmp_db(tmp_path):
    db = tmp_path / "jobs.db"
    with patch("apps.job_engine.deduper.DB_PATH", db):
        yield db


def _insert_apply_job(conn, job_id: str = "job-1"):
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """
        INSERT INTO jobs (
            id, title, company, location, source, url, raw,
            label, score, seen_at, scored_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'APPLY', ?, ?, ?)
        """,
        (
            job_id,
            "Staff AI Engineer",
            "Acme",
            "Remote",
            "linkedin",
            "https://example.com/job",
            "x" * 1200,
            88,
            now,
            now,
        ),
    )
    conn.commit()


def test_auto_tailor_dry_run_persists_metadata(tmp_db, tmp_path):
    from apps.job_engine.deduper import _get_conn
    from apps.job_engine.resume_tailor import auto_tailor_selected_jobs

    conn = _get_conn()
    _insert_apply_job(conn, "job-dry-run")

    resume_path = tmp_path / "RESUME.md"
    resume_path.write_text(
        "# Justin Pease\n\n## EXPERIENCE\n- Built workflow automation for customer ops\n",
        encoding="utf-8",
    )
    out_root = tmp_path / "resume-out"

    with patch("apps.job_engine.resume_tailor._DB_PATH", tmp_db), patch(
        "apps.job_engine.resume_tailor._RESUME_PATH", resume_path
    ), patch(
        "apps.job_engine.resume_tailor._OUTPUT_ROOT", out_root
    ):
        result = auto_tailor_selected_jobs(job_ids=["job-dry-run"], dry_run=True)

    assert result["summary"]["selected"] == 1
    assert result["summary"]["dry_run"] == 1

    row = conn.execute(
        "SELECT resume_status, resume_run_dir, resume_verified FROM jobs WHERE id=?",
        ("job-dry-run",),
    ).fetchone()
    assert row[0] == "DRY_RUN"
    assert row[2] == 0

    run_dir = Path(row[1])
    assert run_dir.exists()
    assert (run_dir / "prompt-generate.txt").exists()
    assert (run_dir / "prompt-verify.txt").exists()


def test_verification_issues_block_resume(tmp_db, tmp_path):
    from apps.job_engine.deduper import _get_conn
    from apps.job_engine.resume_tailor import auto_tailor_selected_jobs

    conn = _get_conn()
    _insert_apply_job(conn, "job-blocked")

    resume_path = tmp_path / "RESUME.md"
    resume_path.write_text(
        "# Justin Pease\n\n## EXPERIENCE\n- Delivered LLM-powered support tooling\n",
        encoding="utf-8",
    )
    out_root = tmp_path / "resume-out"

    generation = {
        "resume_markdown": "# Resume\n- Claim A",
        "claims": [{"claim": "Claim A", "evidence_ids": ["R001"]}],
        "missing_requirements": [],
    }
    verification = {
        "approved": False,
        "issues": [
            {
                "claim": "Managed a 50-person org",
                "reason": "No supporting fact",
                "suggested_fix": "Remove management scope",
                "severity": "high",
            }
        ],
        "corrected_resume_markdown": "# Resume\n- Corrected claim",
    }

    with patch("apps.job_engine.resume_tailor._DB_PATH", tmp_db), patch(
        "apps.job_engine.resume_tailor._RESUME_PATH", resume_path
    ), patch(
        "apps.job_engine.resume_tailor._OUTPUT_ROOT", out_root
    ), patch(
        "apps.job_engine.resume_tailor.run_prompt",
        side_effect=[generation, verification, generation, verification],
    ):
        result = auto_tailor_selected_jobs(job_ids=["job-blocked"], dry_run=False)

    assert result["summary"]["blocked"] == 1

    row = conn.execute(
        """
        SELECT resume_status, resume_issue_count, resume_verified, resume_final_path,
               resume_verification_path
        FROM jobs WHERE id=?
        """,
        ("job-blocked",),
    ).fetchone()
    assert row[0] == "BLOCKED"
    assert row[1] == 1
    assert row[2] == 0
    assert Path(row[3]).exists()
    assert Path(row[4]).exists()
