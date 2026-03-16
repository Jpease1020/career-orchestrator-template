"""
rescore_needs_review.py — One-time script to reclassify NEEDS_REVIEW jobs
using the tightened _AI_SIGNAL_IN_TITLE regex (removed AI-workflow / AI-integration
/ AI-platform — too broad, flooded the queue with stub descriptions).

Run from project root:
    .venv/bin/python3 scripts/rescore_needs_review.py
"""

import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from apps.job_engine.deduper import DB_PATH

# Tightened regex — same pattern now live in scorer.py
_TIGHT_AI_SIGNAL = re.compile(
    r"\b(LLM|RAG|agentic|forward[\s\-]deployed|applied[\s\-]AI|generative[\s\-]AI|gen[\s\-]AI)\b",
    re.IGNORECASE,
)

conn = sqlite3.connect(str(DB_PATH))
conn.row_factory = sqlite3.Row

rows = conn.execute(
    "SELECT id, title, company, raw FROM jobs WHERE label = 'NEEDS_REVIEW'"
).fetchall()

print(f"Found {len(rows)} NEEDS_REVIEW jobs to rescore")

kept, reskipped = 0, 0
for row in rows:
    title = row["title"] or ""
    raw = (row["raw"] or "").strip()
    # Keep as NEEDS_REVIEW only if stub AND tight AI signal present
    if len(raw) < 300 and _TIGHT_AI_SIGNAL.search(title):
        kept += 1
        print(f"  KEEP  NEEDS_REVIEW: {row['company'][:25]} | {title[:45]}")
    else:
        conn.execute(
            "UPDATE jobs SET label='SKIP', reasoning=? WHERE id=?",
            ("Rescored: stub description, no specific AI paradigm signal in title.", row["id"]),
        )
        reskipped += 1

conn.commit()
conn.close()

print(f"\nDone. Kept NEEDS_REVIEW: {kept} | Rescored to SKIP: {reskipped}")
print("\nCurrent label distribution:")
conn2 = sqlite3.connect(str(DB_PATH))
for r in conn2.execute("SELECT label, COUNT(*) as n FROM jobs GROUP BY label ORDER BY n DESC"):
    print(f"  {r[0]:15s} {r[1]}")
conn2.close()
