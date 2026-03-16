# Job Engine Dashboard (FastAPI + HTML) Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build a local FastAPI control-room dashboard at `python -m apps.dashboard` with 4 tabs: Metrics, Pipeline, Scoring Rules, and Search Config.

**Architecture:** FastAPI backend reads directly from `data/jobs.db` and existing engine modules. Vanilla HTML/JS frontend uses Chart.js (CDN) for charts and SSE for live log streaming. No npm, no build step, no framework.

**Tech Stack:** FastAPI, uvicorn, Chart.js (CDN), SQLite (direct), Server-Sent Events

---

## Task 1: Scaffold the `apps/dashboard/` Package

**Files:**
- Create: `apps/dashboard/__init__.py`
- Create: `apps/dashboard/__main__.py`
- Create: `apps/dashboard/routers/__init__.py`
- Create: `apps/dashboard/static/.gitkeep`

**Step 1: Install FastAPI + uvicorn**

```bash
.venv/bin/pip install fastapi uvicorn
```

Expected: installs without error.

**Step 2: Add to requirements.txt**

Open `requirements.txt` and add after existing entries:
```
fastapi>=0.110.0
uvicorn>=0.29.0
```

**Step 3: Create `apps/dashboard/__init__.py`** (empty)

**Step 4: Create `apps/dashboard/__main__.py`**

```python
"""
dashboard/__main__.py — FastAPI control-room dashboard.

Start with:
    python -m apps.dashboard

Open http://localhost:8000
"""
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from apps.dashboard.routers import config, metrics, pipeline, run

app = FastAPI(title="Job Engine Dashboard")

# Routers
app.include_router(metrics.router, prefix="/api")
app.include_router(pipeline.router, prefix="/api")
app.include_router(config.router, prefix="/api")
app.include_router(run.router, prefix="/api")

# Static files (HTML/JS/CSS)
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")

if __name__ == "__main__":
    uvicorn.run("apps.dashboard.__main__:app", host="127.0.0.1", port=8000, reload=True)
```

**Step 5: Create `apps/dashboard/routers/__init__.py`** (empty)

**Step 6: Verify the package loads**

```bash
.venv/bin/python -c "import apps.dashboard; print('OK')"
```

Expected: prints `OK` with no import errors.

**Step 7: Commit**

```bash
git add apps/dashboard/ requirements.txt
git commit -m "feat(dashboard): scaffold FastAPI app + static file serving"
```

---

## Task 2: Metrics Router (`GET /api/metrics`)

**Files:**
- Create: `apps/dashboard/routers/metrics.py`
- Test: `tests/dashboard/test_metrics.py`

**Step 1: Create `tests/dashboard/__init__.py`** (empty, then create the test)

**Step 2: Write the failing test**

Create `tests/dashboard/test_metrics.py`:

```python
"""Tests for metrics router."""
import sqlite3
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def mock_db(tmp_path):
    """In-memory SQLite with sample data."""
    db_path = tmp_path / "jobs.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            title TEXT, company TEXT, source TEXT,
            label TEXT, score INTEGER, scored_at TEXT
        )
    """)
    rows = [
        ("j1", "SWE", "Acme",  "linkedin_alert", "APPLY",     85, "2026-03-02T10:00:00"),
        ("j2", "SWE", "Beta",  "watchlist",       "SELECTIVE", 60, "2026-03-02T11:00:00"),
        ("j3", "SWE", "Gamma", "linkedin_alert",  "SKIP",       20, "2026-03-02T12:00:00"),
        ("j4", "SWE", "Delta", "watchlist",        "APPLY",     90, "2026-03-01T10:00:00"),
    ]
    conn.executemany(
        "INSERT INTO jobs VALUES (?,?,?,?,?,?,?)", rows
    )
    conn.commit()
    conn.close()
    return db_path


def test_metrics_label_counts(mock_db):
    from apps.dashboard.routers.metrics import get_metrics
    with patch("apps.dashboard.routers.metrics.DB_PATH", mock_db):
        data = get_metrics()
    assert data["label_counts"]["APPLY"] == 2
    assert data["label_counts"]["SELECTIVE"] == 1
    assert data["label_counts"]["SKIP"] == 1


def test_metrics_source_counts(mock_db):
    from apps.dashboard.routers.metrics import get_metrics
    with patch("apps.dashboard.routers.metrics.DB_PATH", mock_db):
        data = get_metrics()
    assert data["source_counts"]["linkedin_alert"] == 2
    assert data["source_counts"]["watchlist"] == 2


def test_metrics_score_distribution(mock_db):
    from apps.dashboard.routers.metrics import get_metrics
    with patch("apps.dashboard.routers.metrics.DB_PATH", mock_db):
        data = get_metrics()
    # Should have 10 buckets (0-9, 10-19, ..., 90-99)
    assert len(data["score_distribution"]) == 10
    # Score 85 → bucket index 8 (80-89)
    assert data["score_distribution"][8] >= 1
```

**Step 3: Run test to verify it fails**

```bash
.venv/bin/pytest tests/dashboard/test_metrics.py -v
```

Expected: `ImportError` — module doesn't exist yet.

**Step 4: Implement `apps/dashboard/routers/metrics.py`**

```python
"""metrics.py — GET /api/metrics endpoint."""
import sqlite3
from pathlib import Path

from fastapi import APIRouter

from packages.common.config import config

router = APIRouter()
DB_PATH = config.data_dir / "jobs.db"


def get_metrics() -> dict:
    """Read score stats from jobs.db. Called by the route + tests."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT label, score, source, DATE(scored_at) AS day "
            "FROM jobs WHERE label != 'PENDING'"
        ).fetchall()
    finally:
        conn.close()

    label_counts: dict[str, int] = {}
    source_counts: dict[str, int] = {}
    score_dist = [0] * 10          # 10 buckets: 0-9, 10-19, … 90-99
    daily_labels: dict[str, dict[str, int]] = {}

    for r in rows:
        # Label counts
        lbl = r["label"] or "UNKNOWN"
        label_counts[lbl] = label_counts.get(lbl, 0) + 1

        # Source counts
        src = r["source"] or "unknown"
        source_counts[src] = source_counts.get(src, 0) + 1

        # Score distribution (buckets)
        score = r["score"] or 0
        bucket = min(int(score) // 10, 9)
        score_dist[bucket] += 1

        # Labels by day
        day = r["day"] or "unknown"
        if day not in daily_labels:
            daily_labels[day] = {}
        daily_labels[day][lbl] = daily_labels[day].get(lbl, 0) + 1

    return {
        "label_counts": label_counts,
        "source_counts": source_counts,
        "score_distribution": score_dist,
        "daily_labels": daily_labels,
    }


@router.get("/metrics")
def metrics_endpoint():
    return get_metrics()
```

**Step 5: Run test to verify it passes**

```bash
.venv/bin/pytest tests/dashboard/test_metrics.py -v
```

Expected: all 3 tests PASS.

**Step 6: Commit**

```bash
git add apps/dashboard/routers/metrics.py tests/dashboard/
git commit -m "feat(dashboard): add GET /api/metrics endpoint"
```

---

## Task 3: Pipeline Router (`GET /api/pipeline`)

**Files:**
- Create: `apps/dashboard/routers/pipeline.py`
- Test: `tests/dashboard/test_pipeline.py`

**Step 1: Write the failing test**

Create `tests/dashboard/test_pipeline.py`:

```python
"""Tests for pipeline router."""
import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import patch


def _make_db(tmp_path, rows):
    db_path = tmp_path / "jobs.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY, title TEXT, company TEXT, url TEXT,
            label TEXT, score INTEGER, notion_page_id TEXT,
            last_activity_at TEXT, seen_at TEXT
        )
    """)
    conn.executemany(
        "INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)", rows
    )
    conn.commit()
    conn.close()
    return db_path


def test_pipeline_funnel_counts(tmp_path):
    now = datetime.now(timezone.utc)
    rows = [
        ("j1", "SWE", "Acme", "http://a", "APPLY", 85, "page1",
         None, (now - timedelta(days=2)).isoformat()),
        ("j2", "SWE", "Beta", "http://b", "SELECTIVE", 60, "page2",
         (now - timedelta(days=5)).isoformat(), (now - timedelta(days=10)).isoformat()),
        ("j3", "SWE", "Gamma", "http://c", "SKIP", 20, None,
         None, (now - timedelta(days=1)).isoformat()),
    ]
    db = _make_db(tmp_path, rows)

    from apps.dashboard.routers.pipeline import get_pipeline
    with patch("apps.dashboard.routers.pipeline.DB_PATH", db):
        data = get_pipeline()

    assert data["funnel"]["New"] >= 1      # j1 has no activity, status=New
    assert data["total_tracked"] == 2      # APPLY + SELECTIVE synced to Notion


def test_pipeline_stale_detection(tmp_path):
    now = datetime.now(timezone.utc)
    stale_ts = (now - timedelta(days=15)).isoformat()
    rows = [
        ("j1", "SWE", "Acme", "http://a", "APPLY", 85, "page1",
         None, stale_ts),
    ]
    db = _make_db(tmp_path, rows)

    from apps.dashboard.routers.pipeline import get_pipeline
    with patch("apps.dashboard.routers.pipeline.DB_PATH", db):
        data = get_pipeline()

    # j1 has no activity + seen 15 days ago → stale_new fires at 7 days
    stale_ids = [s["id"] for s in data["stale"]]
    assert "j1" in stale_ids
```

**Step 2: Run test to verify it fails**

```bash
.venv/bin/pytest tests/dashboard/test_pipeline.py -v
```

Expected: `ImportError`.

**Step 3: Implement `apps/dashboard/routers/pipeline.py`**

```python
"""pipeline.py — GET /api/pipeline endpoint."""
import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter

from packages.common.config import config

router = APIRouter()
DB_PATH = config.data_dir / "jobs.db"

STALE_NEW_DAYS = 7       # Applied never → stale
STALE_APPLIED_DAYS = 14  # Applied but silence → stale


def get_pipeline() -> dict:
    """Return funnel counts + stale job list. Called by route + tests."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT id, title, company, url, label, score,
                   notion_page_id, last_activity_at, seen_at
            FROM jobs
            WHERE label IN ('APPLY', 'SELECTIVE')
              AND notion_page_id IS NOT NULL
            """
        ).fetchall()
    finally:
        conn.close()

    now = datetime.now(timezone.utc)
    funnel: dict[str, int] = {"New": 0, "Applied": 0, "Phone Screen": 0,
                               "Interview": 0, "Offer": 0}
    stale: list[dict] = []

    for r in rows:
        # Approximate status from activity timestamps (Notion is source of truth,
        # but we don't call Notion here — conservative guess)
        if r["last_activity_at"]:
            status = "Applied"
        else:
            status = "New"

        funnel[status] = funnel.get(status, 0) + 1

        # Stale detection
        ts_raw = r["last_activity_at"] or r["seen_at"]
        if not ts_raw:
            continue
        ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        days = (now - ts).days

        threshold = STALE_APPLIED_DAYS if status == "Applied" else STALE_NEW_DAYS
        if days >= threshold:
            stale.append({
                "id": r["id"],
                "title": r["title"],
                "company": r["company"],
                "url": r["url"],
                "status": status,
                "days_since_activity": days,
            })

    return {
        "funnel": funnel,
        "total_tracked": len(rows),
        "stale": stale,
    }


@router.get("/pipeline")
def pipeline_endpoint():
    return get_pipeline()
```

**Step 4: Run tests**

```bash
.venv/bin/pytest tests/dashboard/test_pipeline.py -v
```

Expected: both tests PASS.

**Step 5: Commit**

```bash
git add apps/dashboard/routers/pipeline.py tests/dashboard/test_pipeline.py
git commit -m "feat(dashboard): add GET /api/pipeline endpoint with stale detection"
```

---

## Task 4: Config Router (`GET /api/config` + `POST /api/config`)

**Files:**
- Create: `apps/dashboard/routers/config.py`
- Test: `tests/dashboard/test_config.py`

**Step 1: Write the failing test**

Create `tests/dashboard/test_config.py`:

```python
"""Tests for config router."""
import json
from pathlib import Path
from unittest.mock import patch


def test_get_config_returns_thresholds(tmp_path):
    policy = tmp_path / "DECISION_POLICY.md"
    policy.write_text("# Policy\n- APPLY: score >= 75\n- SELECTIVE: score 40-74\n")
    cfg_json = tmp_path / "config.json"
    cfg_json.write_text(json.dumps({"job_engine": {"search_terms": ["AI engineer"]}}))

    from apps.dashboard.routers.config import get_config
    with patch("apps.dashboard.routers.config.POLICY_PATH", policy), \
         patch("apps.dashboard.routers.config.CONFIG_PATH", cfg_json):
        data = get_config()

    assert "policy_text" in data
    assert "search_terms" in data
    assert "AI engineer" in data["search_terms"]


def test_post_config_updates_search_terms(tmp_path):
    policy = tmp_path / "DECISION_POLICY.md"
    policy.write_text("# Policy\noriginal content\n")
    cfg_json = tmp_path / "config.json"
    cfg_json.write_text(json.dumps({"job_engine": {"search_terms": ["old term"]}}))

    from apps.dashboard.routers.config import save_config

    with patch("apps.dashboard.routers.config.POLICY_PATH", policy), \
         patch("apps.dashboard.routers.config.CONFIG_PATH", cfg_json):
        save_config({"search_terms": ["new term"], "policy_text": "# Policy\nupdated\n"})

    saved = json.loads(cfg_json.read_text())
    assert saved["job_engine"]["search_terms"] == ["new term"]
    assert "updated" in policy.read_text()
```

**Step 2: Run test to verify it fails**

```bash
.venv/bin/pytest tests/dashboard/test_config.py -v
```

Expected: `ImportError`.

**Step 3: Implement `apps/dashboard/routers/config.py`**

```python
"""config.py — GET/POST /api/config endpoints."""
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException

from packages.common.config import config

router = APIRouter()

# Paths to editable config files
CONFIG_PATH = config.root / "config.json"
POLICY_PATH = config.root / "profile" / "DECISION_POLICY.md"


def get_config() -> dict:
    """Read current search terms + decision policy text. Called by route + tests."""
    raw_cfg = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.exists() else {}
    job_engine_cfg = raw_cfg.get("job_engine", {})
    search_terms = job_engine_cfg.get("search_terms", [])

    policy_text = POLICY_PATH.read_text() if POLICY_PATH.exists() else ""

    return {
        "search_terms": search_terms,
        "policy_text": policy_text,
    }


def save_config(payload: dict) -> None:
    """Write updated search terms + policy text. Called by route + tests."""
    # Update config.json
    raw_cfg = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.exists() else {}
    if "search_terms" in payload:
        raw_cfg.setdefault("job_engine", {})["search_terms"] = payload["search_terms"]
        CONFIG_PATH.write_text(json.dumps(raw_cfg, indent=2))

    # Update DECISION_POLICY.md
    if "policy_text" in payload:
        POLICY_PATH.write_text(payload["policy_text"])


@router.get("/config")
def config_get_endpoint():
    return get_config()


@router.post("/config")
def config_post_endpoint(payload: dict):
    try:
        save_config(payload)
        return {"status": "saved"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
```

**Step 4: Run tests**

```bash
.venv/bin/pytest tests/dashboard/test_config.py -v
```

Expected: both tests PASS.

**Step 5: Commit**

```bash
git add apps/dashboard/routers/config.py tests/dashboard/test_config.py
git commit -m "feat(dashboard): add GET/POST /api/config endpoints"
```

---

## Task 5: Re-score Router (`POST /api/rescore`)

**Files:**
- Create: `apps/dashboard/routers/run.py` (partial — rescore only for now)
- Test: `tests/dashboard/test_rescore.py`

**Step 1: Write the failing test**

Create `tests/dashboard/test_rescore.py`:

```python
"""Tests for rescore endpoint."""
import sqlite3
from unittest.mock import MagicMock, patch


def _make_db(tmp_path):
    db_path = tmp_path / "jobs.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY, title TEXT, company TEXT, location TEXT,
            source TEXT, url TEXT, salary_min INTEGER, salary_max INTEGER,
            salary_confirmed INTEGER DEFAULT 0, raw TEXT,
            label TEXT DEFAULT 'PENDING', score INTEGER,
            reasoning TEXT, cover_bullets TEXT, seen_at TEXT, scored_at TEXT,
            notion_page_id TEXT, comp_fit TEXT, role_fit TEXT, tech_fit TEXT,
            risks TEXT, best_angles TEXT, last_activity_at TEXT,
            posted_days_ago INTEGER, applicant_count INTEGER
        )
    """)
    conn.execute("""
        INSERT INTO jobs (id, title, company, raw, label, score, scored_at)
        VALUES ('j1', 'SWE', 'Acme', 'some job text about React and AI', 'SKIP', 30,
                '2026-03-01T10:00:00')
    """)
    conn.commit()
    conn.close()
    return db_path


def test_rescore_updates_db_label(tmp_path):
    db = _make_db(tmp_path)

    mock_score_result = {
        "label": "APPLY", "score": 82,
        "reasoning": "Great fit", "cover_bullets": ["bullet"],
        "comp_fit": "Good", "role_fit": "Good", "tech_fit": "Good",
        "risks": [], "best_angles": [],
        "hard_gates_triggered": [], "missing_info_questions": [],
        "resume_customizations": [],
    }

    with patch("apps.dashboard.routers.run.DB_PATH", db), \
         patch("apps.dashboard.routers.run.score_job", return_value=mock_score_result):
        from apps.dashboard.routers.run import do_rescore
        result = do_rescore()

    # Verify DB was updated
    conn = sqlite3.connect(str(db))
    row = conn.execute("SELECT label, score FROM jobs WHERE id='j1'").fetchone()
    conn.close()
    assert row[0] == "APPLY"
    assert row[1] == 82
    assert result["rescored"] == 1
```

**Step 2: Run test to verify it fails**

```bash
.venv/bin/pytest tests/dashboard/test_rescore.py -v
```

Expected: `ImportError`.

**Step 3: Create `apps/dashboard/routers/run.py`** (rescore only — SSE added in Task 6)

```python
"""run.py — POST /api/rescore + POST /api/run (SSE) endpoints."""
import json
import sqlite3

from fastapi import APIRouter

from apps.job_engine.deduper import mark_scored
from apps.job_engine.scorer import score_job
from packages.common.config import config

router = APIRouter()
DB_PATH = config.data_dir / "jobs.db"


def _get_all_scored_jobs() -> list[dict]:
    """Return all scored (non-PENDING) jobs for re-scoring."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE label != 'PENDING' AND scored_at IS NOT NULL"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def do_rescore() -> dict:
    """Re-score all jobs with current rules. Returns {rescored: N}."""
    jobs = _get_all_scored_jobs()
    count = 0
    for job in jobs:
        result = score_job(job)
        mark_scored(
            job_id=job["id"],
            label=result["label"],
            score=result.get("score", 0),
            reasoning=result.get("reasoning", ""),
            cover_bullets=result.get("cover_bullets", []),
            comp_fit=result.get("comp_fit", ""),
            role_fit=result.get("role_fit", ""),
            tech_fit=result.get("tech_fit", ""),
            risks=result.get("risks", []),
            best_angles=result.get("best_angles", []),
        )
        count += 1
    return {"rescored": count}


@router.post("/rescore")
def rescore_endpoint():
    return do_rescore()
```

**Step 4: Run tests**

```bash
.venv/bin/pytest tests/dashboard/test_rescore.py -v
```

Expected: PASS.

**Step 5: Commit**

```bash
git add apps/dashboard/routers/run.py tests/dashboard/test_rescore.py
git commit -m "feat(dashboard): add POST /api/rescore endpoint"
```

---

## Task 6: SSE Run Router (`POST /api/run`)

**Files:**
- Modify: `apps/dashboard/routers/run.py` (add SSE streaming)
- Test: `tests/dashboard/test_run_sse.py`

**Step 1: Write the failing test**

Create `tests/dashboard/test_run_sse.py`:

```python
"""Tests for SSE run endpoint."""
import json
from unittest.mock import patch


def test_run_streams_log_lines():
    """SSE endpoint yields data: lines."""
    from apps.dashboard.routers.run import stream_run

    fake_lines = ["INFO: Starting run", "INFO: 5 new jobs", "INFO: Done"]

    def fake_engine():
        yield from fake_lines

    with patch("apps.dashboard.routers.run._run_engine_subprocess", return_value=fake_engine()):
        lines = list(stream_run())

    assert any("Starting run" in line for line in lines)
    assert any("data:" in line for line in lines)
    assert any("done" in line.lower() for line in lines)
```

**Step 2: Run test to verify it fails**

```bash
.venv/bin/pytest tests/dashboard/test_run_sse.py -v
```

Expected: `ImportError` or `AttributeError` — `stream_run` doesn't exist yet.

**Step 3: Add SSE streaming to `apps/dashboard/routers/run.py`**

Add these imports at the top of the file:
```python
import subprocess
import sys
from fastapi.responses import StreamingResponse
```

Then add these functions to the file (after the existing `do_rescore`):

```python
def _run_engine_subprocess():
    """
    Yield log lines from the job engine subprocess.
    Runs: python -m apps.job_engine
    """
    proc = subprocess.Popen(
        [sys.executable, "-m", "apps.job_engine"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    try:
        for line in proc.stdout:
            yield line.rstrip()
        proc.wait()
    finally:
        if proc.poll() is None:
            proc.terminate()


def stream_run():
    """
    Generator: yields SSE-formatted strings for the run endpoint.
    Yields "data: <log line>\n\n" for each engine log line.
    Yields "data: {\"done\": true}\n\n" when complete.
    """
    for line in _run_engine_subprocess():
        # Escape any SSE-conflicting characters
        safe_line = line.replace("\n", " ")
        yield f"data: {safe_line}\n\n"
    yield 'data: {"done": true}\n\n'


@router.post("/run")
def run_endpoint():
    return StreamingResponse(stream_run(), media_type="text/event-stream")
```

**Step 4: Run tests**

```bash
.venv/bin/pytest tests/dashboard/test_run_sse.py -v
```

Expected: PASS.

**Step 5: Run all dashboard tests to check for regressions**

```bash
.venv/bin/pytest tests/dashboard/ -v
```

Expected: all tests PASS.

**Step 6: Commit**

```bash
git add apps/dashboard/routers/run.py tests/dashboard/test_run_sse.py
git commit -m "feat(dashboard): add POST /api/run SSE streaming endpoint"
```

---

## Task 7: Frontend (index.html + app.js + style.css)

**Files:**
- Create: `apps/dashboard/static/index.html`
- Create: `apps/dashboard/static/app.js`
- Create: `apps/dashboard/static/style.css`

No tests for this task — manual verification after Task 8.

**Step 1: Create `apps/dashboard/static/style.css`**

```css
/* style.css — minimal dashboard styles */
*, *::before, *::after { box-sizing: border-box; }

body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: #f8f9fa;
  color: #212529;
  margin: 0;
  padding: 0;
}

header {
  background: #1a1a2e;
  color: #fff;
  padding: 1rem 2rem;
  display: flex;
  align-items: center;
  gap: 1rem;
}

header h1 { font-size: 1.2rem; margin: 0; font-weight: 600; }

nav { display: flex; gap: 0.5rem; margin-left: auto; }

nav button {
  background: transparent;
  border: 1px solid rgba(255,255,255,0.3);
  color: #fff;
  padding: 0.4rem 1rem;
  border-radius: 4px;
  cursor: pointer;
  font-size: 0.875rem;
  transition: background 0.15s;
}

nav button.active,
nav button:hover {
  background: rgba(255,255,255,0.15);
  border-color: rgba(255,255,255,0.6);
}

main { padding: 2rem; max-width: 1200px; margin: 0 auto; }

.tab-panel { display: none; }
.tab-panel.active { display: block; }

.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 1.5rem; }

.card {
  background: #fff;
  border-radius: 8px;
  padding: 1.25rem;
  box-shadow: 0 1px 3px rgba(0,0,0,0.08);
}

.card h2 { font-size: 1rem; margin: 0 0 1rem; color: #495057; font-weight: 600; }

.funnel { display: flex; flex-direction: column; gap: 0.5rem; }

.funnel-row {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  padding: 0.5rem 0.75rem;
  background: #f1f3f5;
  border-radius: 4px;
}

.funnel-label { width: 120px; font-size: 0.875rem; color: #495057; }

.funnel-bar-wrap { flex: 1; background: #dee2e6; border-radius: 2px; height: 16px; overflow: hidden; }

.funnel-bar { height: 100%; background: #4361ee; border-radius: 2px; transition: width 0.4s; }

.funnel-count { width: 32px; text-align: right; font-size: 0.875rem; font-weight: 600; }

.stale-list { max-height: 300px; overflow-y: auto; }

.stale-item {
  padding: 0.5rem 0;
  border-bottom: 1px solid #f1f3f5;
  font-size: 0.875rem;
}

.stale-item a { color: #4361ee; text-decoration: none; }
.stale-item a:hover { text-decoration: underline; }

.stale-meta { color: #868e96; font-size: 0.8rem; margin-top: 0.2rem; }

textarea {
  width: 100%;
  font-family: "SF Mono", "Fira Code", monospace;
  font-size: 0.8rem;
  border: 1px solid #dee2e6;
  border-radius: 4px;
  padding: 0.75rem;
  resize: vertical;
}

.btn {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.5rem 1.25rem;
  border-radius: 4px;
  border: none;
  cursor: pointer;
  font-size: 0.875rem;
  font-weight: 500;
  transition: opacity 0.15s;
}

.btn:disabled { opacity: 0.5; cursor: not-allowed; }

.btn-primary { background: #4361ee; color: #fff; }
.btn-secondary { background: #868e96; color: #fff; }
.btn-danger { background: #e63946; color: #fff; }

.log-box {
  background: #1a1a2e;
  color: #a8dadc;
  font-family: "SF Mono", "Fira Code", monospace;
  font-size: 0.78rem;
  border-radius: 6px;
  padding: 1rem;
  height: 300px;
  overflow-y: auto;
  white-space: pre-wrap;
  margin-top: 1rem;
}

.actions { display: flex; gap: 0.75rem; flex-wrap: wrap; align-items: center; margin-bottom: 1rem; }

.badge {
  display: inline-flex;
  align-items: center;
  padding: 0.2rem 0.6rem;
  border-radius: 12px;
  font-size: 0.75rem;
  font-weight: 600;
}

.badge-apply    { background: #d3f9d8; color: #2b8a3e; }
.badge-selective { background: #fff3bf; color: #e67700; }
.badge-skip     { background: #ffe3e3; color: #c92a2a; }
```

**Step 2: Create `apps/dashboard/static/app.js`**

```javascript
// app.js — dashboard tab logic, API calls, Chart.js rendering
// Uses safe DOM methods (createElement/textContent) to prevent XSS

"use strict";

// ── Tab navigation ──────────────────────────────────────────────────────────

function initTabs() {
  const buttons = document.querySelectorAll("nav button[data-tab]");
  const panels  = document.querySelectorAll(".tab-panel");

  buttons.forEach(btn => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      buttons.forEach(b => b.classList.toggle("active", b === btn));
      panels.forEach(p => p.classList.toggle("active", p.id === target));
      if (target === "metrics")  loadMetrics();
      if (target === "pipeline") loadPipeline();
      if (target === "config")   loadConfig();
    });
  });
}

// ── Metrics tab ─────────────────────────────────────────────────────────────

let scoreChart = null;
let sourceChart = null;
let trendChart = null;

async function loadMetrics() {
  const data = await fetchJSON("/api/metrics");
  if (!data) return;
  renderLabelBadges(data.label_counts);
  renderScoreChart(data.score_distribution);
  renderSourceChart(data.source_counts);
  renderTrendChart(data.daily_labels);
}

function renderLabelBadges(counts) {
  const el = document.getElementById("label-summary");
  el.replaceChildren();
  const order = ["APPLY", "SELECTIVE", "SKIP", "PENDING", "NEEDS_REVIEW"];
  const cls = { APPLY: "badge-apply", SELECTIVE: "badge-selective", SKIP: "badge-skip" };
  order.forEach(lbl => {
    if (!counts[lbl]) return;
    const span = document.createElement("span");
    span.className = "badge " + (cls[lbl] || "badge-skip");
    span.textContent = lbl + " " + counts[lbl];
    el.appendChild(span);
    el.appendChild(document.createTextNode(" "));
  });
}

function renderScoreChart(dist) {
  const ctx = document.getElementById("score-chart").getContext("2d");
  const labels = ["0-9","10-19","20-29","30-39","40-49","50-59","60-69","70-79","80-89","90-99"];
  if (scoreChart) scoreChart.destroy();
  scoreChart = new Chart(ctx, {
    type: "bar",
    data: {
      labels,
      datasets: [{ label: "Jobs", data: dist,
        backgroundColor: "#4361ee", borderRadius: 3 }]
    },
    options: {
      responsive: true,
      plugins: { legend: { display: false } },
      scales: { y: { beginAtZero: true, ticks: { precision: 0 } } }
    }
  });
}

function renderSourceChart(counts) {
  const ctx = document.getElementById("source-chart").getContext("2d");
  const labels = Object.keys(counts);
  const values = Object.values(counts);
  if (sourceChart) sourceChart.destroy();
  sourceChart = new Chart(ctx, {
    type: "doughnut",
    data: { labels, datasets: [{ data: values,
      backgroundColor: ["#4361ee","#7209b7","#3a0ca3","#f72585","#4cc9f0"] }] },
    options: { responsive: true, plugins: { legend: { position: "bottom" } } }
  });
}

function renderTrendChart(dailyLabels) {
  const ctx = document.getElementById("trend-chart").getContext("2d");
  const days = Object.keys(dailyLabels).sort();
  const applyData  = days.map(d => (dailyLabels[d]["APPLY"]     || 0));
  const selData    = days.map(d => (dailyLabels[d]["SELECTIVE"] || 0));
  const skipData   = days.map(d => (dailyLabels[d]["SKIP"]      || 0));
  if (trendChart) trendChart.destroy();
  trendChart = new Chart(ctx, {
    type: "line",
    data: {
      labels: days,
      datasets: [
        { label: "APPLY",     data: applyData,  borderColor: "#2b8a3e", tension: 0.3 },
        { label: "SELECTIVE", data: selData,    borderColor: "#e67700", tension: 0.3 },
        { label: "SKIP",      data: skipData,   borderColor: "#c92a2a", tension: 0.3 },
      ]
    },
    options: { responsive: true, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } }
  });
}

// ── Pipeline tab ─────────────────────────────────────────────────────────────

async function loadPipeline() {
  const data = await fetchJSON("/api/pipeline");
  if (!data) return;
  renderFunnel(data.funnel, data.total_tracked);
  renderStaleList(data.stale);
}

function renderFunnel(funnel, total) {
  const container = document.getElementById("funnel");
  container.replaceChildren();

  const stages = ["New", "Applied", "Phone Screen", "Interview", "Offer"];
  const maxVal = Math.max(...Object.values(funnel), 1);

  stages.forEach(stage => {
    const count = funnel[stage] || 0;
    const pct   = Math.round((count / maxVal) * 100);

    const row = document.createElement("div");
    row.className = "funnel-row";

    const labelEl = document.createElement("span");
    labelEl.className = "funnel-label";
    labelEl.textContent = stage;

    const barWrap = document.createElement("div");
    barWrap.className = "funnel-bar-wrap";

    const bar = document.createElement("div");
    bar.className = "funnel-bar";
    bar.style.width = pct + "%";
    barWrap.appendChild(bar);

    const countEl = document.createElement("span");
    countEl.className = "funnel-count";
    countEl.textContent = String(count);

    row.appendChild(labelEl);
    row.appendChild(barWrap);
    row.appendChild(countEl);
    container.appendChild(row);
  });

  const totalEl = document.getElementById("total-tracked");
  if (totalEl) totalEl.textContent = total + " jobs tracked";
}

function renderStaleList(stale) {
  const list = document.getElementById("stale-list");
  list.replaceChildren();

  if (!stale || stale.length === 0) {
    const msg = document.createElement("p");
    msg.textContent = "No stale jobs.";
    msg.style.color = "#868e96";
    list.appendChild(msg);
    return;
  }

  stale.forEach(item => {
    const div = document.createElement("div");
    div.className = "stale-item";

    const link = document.createElement("a");
    link.href = item.url || "#";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = (item.title || "Unknown") + " @ " + (item.company || "Unknown");

    const meta = document.createElement("div");
    meta.className = "stale-meta";
    meta.textContent = (item.status || "Unknown") + " — " + (item.days_since_activity || 0) + " days since activity";

    div.appendChild(link);
    div.appendChild(meta);
    list.appendChild(div);
  });
}

// ── Config tab ───────────────────────────────────────────────────────────────

async function loadConfig() {
  const data = await fetchJSON("/api/config");
  if (!data) return;
  const policyEl = document.getElementById("policy-editor");
  const termsEl  = document.getElementById("search-terms-editor");
  if (policyEl) policyEl.value = data.policy_text || "";
  if (termsEl)  termsEl.value  = (data.search_terms || []).join("\n");
}

async function saveConfig() {
  const policyEl = document.getElementById("policy-editor");
  const termsEl  = document.getElementById("search-terms-editor");
  const policy_text  = policyEl ? policyEl.value : "";
  const raw_terms    = termsEl  ? termsEl.value  : "";
  const search_terms = raw_terms.split("\n").map(s => s.trim()).filter(Boolean);

  const btn = document.getElementById("save-config-btn");
  btn.disabled = true;
  btn.textContent = "Saving…";

  const resp = await fetch("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ policy_text, search_terms }),
  });

  btn.disabled = false;
  btn.textContent = resp.ok ? "Saved ✓" : "Error!";
  setTimeout(() => { btn.textContent = "Save"; }, 2000);
}

async function triggerRescore() {
  const btn = document.getElementById("rescore-btn");
  btn.disabled = true;
  btn.textContent = "Re-scoring…";
  const data = await fetchJSON("/api/rescore", { method: "POST" });
  btn.disabled = false;
  if (data) {
    btn.textContent = "Re-scored " + data.rescored + " jobs ✓";
  } else {
    btn.textContent = "Error!";
  }
  setTimeout(() => { btn.textContent = "Re-score All Jobs"; }, 3000);
}

// ── Run tab ──────────────────────────────────────────────────────────────────

let _runController = null;

async function triggerRun() {
  const btn    = document.getElementById("run-btn");
  const logBox = document.getElementById("log-box");

  if (_runController) { _runController.abort(); _runController = null; }

  btn.disabled = true;
  btn.textContent = "Running…";
  logBox.textContent = "";

  _runController = new AbortController();

  try {
    const resp = await fetch("/api/run", {
      method: "POST",
      signal: _runController.signal,
    });

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      const chunk = decoder.decode(value, { stream: true });
      // Parse SSE lines: "data: <content>"
      chunk.split("\n").forEach(line => {
        if (line.startsWith("data: ")) {
          const content = line.slice(6);
          if (content === '{"done": true}') {
            // Run complete — append a text node, no HTML
            logBox.appendChild(document.createTextNode("\n--- Run complete ---\n"));
          } else {
            logBox.appendChild(document.createTextNode(content + "\n"));
          }
          logBox.scrollTop = logBox.scrollHeight;
        }
      });
    }
  } catch (err) {
    if (err.name !== "AbortError") {
      logBox.appendChild(document.createTextNode("\nError: " + err.message + "\n"));
    }
  }

  btn.disabled = false;
  btn.textContent = "Run New Batch";
  _runController = null;
}

// ── Helpers ──────────────────────────────────────────────────────────────────

async function fetchJSON(url, opts = {}) {
  try {
    const resp = await fetch(url, opts);
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    return await resp.json();
  } catch (err) {
    console.error("fetchJSON error:", url, err);
    return null;
  }
}

// ── Init ─────────────────────────────────────────────────────────────────────

document.addEventListener("DOMContentLoaded", () => {
  initTabs();

  // Wire up buttons
  const saveBtn    = document.getElementById("save-config-btn");
  const rescoreBtn = document.getElementById("rescore-btn");
  const runBtn     = document.getElementById("run-btn");

  if (saveBtn)    saveBtn.addEventListener("click", saveConfig);
  if (rescoreBtn) rescoreBtn.addEventListener("click", triggerRescore);
  if (runBtn)     runBtn.addEventListener("click", triggerRun);

  // Load initial tab
  loadMetrics();
});
```

**Step 3: Create `apps/dashboard/static/index.html`**

```html
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Job Engine Dashboard</title>
  <link rel="stylesheet" href="/style.css">
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.2/dist/chart.umd.min.js"></script>
</head>
<body>

<header>
  <h1>⚙️ Job Engine</h1>
  <nav>
    <button data-tab="metrics" class="active">Metrics</button>
    <button data-tab="pipeline">Pipeline</button>
    <button data-tab="config">Scoring Rules</button>
    <button data-tab="run-tab">Search &amp; Run</button>
  </nav>
</header>

<main>

  <!-- ── Metrics ─────────────────────────────────────────────────────── -->
  <div id="metrics" class="tab-panel active">
    <div id="label-summary" style="margin-bottom:1.5rem; display:flex; gap:0.5rem; flex-wrap:wrap;"></div>
    <div class="grid">
      <div class="card" style="grid-column: span 2;">
        <h2>Score Distribution</h2>
        <canvas id="score-chart" height="120"></canvas>
      </div>
      <div class="card">
        <h2>By Source</h2>
        <canvas id="source-chart"></canvas>
      </div>
      <div class="card" style="grid-column: span 2;">
        <h2>Labels by Day</h2>
        <canvas id="trend-chart" height="120"></canvas>
      </div>
    </div>
  </div>

  <!-- ── Pipeline ────────────────────────────────────────────────────── -->
  <div id="pipeline" class="tab-panel">
    <div class="grid">
      <div class="card">
        <h2>Application Funnel</h2>
        <p id="total-tracked" style="color:#868e96; font-size:0.85rem; margin-bottom:1rem;"></p>
        <div id="funnel" class="funnel"></div>
      </div>
      <div class="card">
        <h2>Stale Jobs</h2>
        <div id="stale-list" class="stale-list"></div>
      </div>
    </div>
  </div>

  <!-- ── Scoring Rules ────────────────────────────────────────────────── -->
  <div id="config" class="tab-panel">
    <div class="card" style="max-width:900px;">
      <h2>Decision Policy (DECISION_POLICY.md)</h2>
      <p style="color:#868e96; font-size:0.85rem; margin-bottom:0.75rem;">
        Edit APPLY/SELECTIVE thresholds, green flags, red flags. Save, then Re-score to update DB labels.
      </p>
      <textarea id="policy-editor" rows="24" spellcheck="false"></textarea>
      <div class="actions" style="margin-top:1rem;">
        <button id="save-config-btn" class="btn btn-primary">Save</button>
        <button id="rescore-btn" class="btn btn-secondary">Re-score All Jobs</button>
      </div>
    </div>
  </div>

  <!-- ── Search &amp; Run ─────────────────────────────────────────────────── -->
  <div id="run-tab" class="tab-panel">
    <div class="card" style="max-width:700px;">
      <h2>Search Terms</h2>
      <p style="color:#868e96; font-size:0.85rem; margin-bottom:0.75rem;">
        One search term per line. These are passed to the LinkedIn alert ingestor.
      </p>
      <textarea id="search-terms-editor" rows="10" spellcheck="false"
                placeholder="AI engineer&#10;LLM integration&#10;senior full stack"></textarea>
      <div class="actions" style="margin-top:0.75rem;">
        <button id="save-config-btn" class="btn btn-primary" onclick="saveConfig()">Save Terms</button>
      </div>
    </div>
    <div class="card" style="max-width:700px; margin-top:1.5rem;">
      <h2>Run New Batch</h2>
      <p style="color:#868e96; font-size:0.85rem; margin-bottom:0.75rem;">
        Fetches new jobs from all sources, deduplicates, scores, and syncs to Notion.
      </p>
      <div class="actions">
        <button id="run-btn" class="btn btn-primary">Run New Batch</button>
      </div>
      <div id="log-box" class="log-box">Ready. Press "Run New Batch" to start.</div>
    </div>
  </div>

</main>

<script src="/app.js"></script>
</body>
</html>
```

**Step 4: Commit**

```bash
git add apps/dashboard/static/
git commit -m "feat(dashboard): add frontend HTML/JS/CSS (4-tab control room)"
```

---

## Task 8: Integration Test + Final Verification

**Step 1: Run all tests**

```bash
.venv/bin/pytest tests/dashboard/ -v
```

Expected: all tests PASS.

**Step 2: Start the dashboard server**

```bash
.venv/bin/python -m apps.dashboard
```

Expected: `Uvicorn running on http://127.0.0.1:8000`.

**Step 3: Open browser and verify each tab**

```bash
open http://localhost:8000
```

Verify:
1. **Metrics tab** (loads by default): Score histogram shows bars, source doughnut renders, labels-by-day line chart renders.
2. **Pipeline tab**: Click → funnel renders with bar widths proportional to counts, stale list shows or shows "No stale jobs."
3. **Scoring Rules tab**: Click → DECISION_POLICY.md text loaded into textarea. Edit + Save shows "Saved ✓". Re-score button shows job count when done.
4. **Search & Run tab**: Click → search terms loaded. "Run New Batch" → log box streams live output lines, ends with "Run complete".

**Step 4: Final commit**

```bash
git add .
git commit -m "feat(dashboard): complete Job Engine Dashboard (4-tab FastAPI control room)"
```
