# Career Orchestrator

**An AI-powered job search pipeline that scores, prioritizes, and manages your entire application funnel.**

<!-- Badges -->
<!-- ![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg) -->
<!-- ![License: BSL 1.1](https://img.shields.io/badge/license-BSL%201.1-green.svg) -->

---

## What This Does

Career Orchestrator automatically ingests job listings from email alerts (LinkedIn, Indeed, Wellfound), Hacker News, LinkedIn RSS, and JobSpy board scrapers. It scores each role against your professional profile using a multi-model AI pipeline (Claude Haiku as the builder, GPT-4o as the advisor for high-stakes roles), then syncs top matches to a Notion CRM with contact-finding links and resume variant recommendations. For top-tier opportunities, it generates LLM-tailored resumes that reframe your experience to match the job description — without fabrication.

---

## How It Works

```
                         Gmail Alerts (LinkedIn, Indeed, Wellfound)
                         Hacker News "Who's Hiring"
                         LinkedIn RSS Feeds
                         JobSpy Board Scrapers
                                    |
                                    v
                           +----------------+
                           |    Ingest &     |
                           |   Normalize     |
                           +----------------+
                                    |
                                    v
                           +----------------+
                           |  Deduplicate    |
                           |  (SQLite DB)    |
                           +----------------+
                                    |
                                    v
                    +-------------------------------+
                    |     Stage 1: Hard Gates        |
                    |  (regex rules, no LLM cost)    |
                    +-------------------------------+
                                    |
                          passes gate?
                           /          \
                         no            yes
                          |             |
                       SKIP          +------------------------------+
                                     |  Stage 2: Builder (Claude)   |
                                     |  Score against PROFILE.md    |
                                     |  + DECISION_POLICY           |
                                     +------------------------------+
                                                |
                                       high-stakes role?
                                        /            \
                                      no              yes
                                       |               |
                                       |     +----------------------------+
                                       |     | Stage 3: Advisor (GPT-4o)  |
                                       |     | Second-opinion review      |
                                       |     +----------------------------+
                                       |               |
                                       v               v
                                 +----------------------------+
                                 |   Decision Engine           |
                                 |   APPLY / SELECTIVE / SKIP  |
                                 +----------------------------+
                                      |          |          |
                                      v          v          v
                                 Notion CRM   Resume     Daily Digest
                                  Sync        Tailor     Email Report
```

Each job receives a label (**APPLY**, **SELECTIVE**, **SKIP**, or **NEEDS_REVIEW**), a fit score (0-100), and structured reasoning including role fit, tech fit, compensation fit, risks, and best application angles.

---

## Quickstart

### 1. Clone and install

```bash
git clone https://github.com/your-username/career-orchestrator.git
cd career-orchestrator
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Optional: JobSpy for board scraping (LinkedIn, Indeed, Glassdoor, ZipRecruiter)
pip install git+https://github.com/speedyapply/JobSpy
```

### 2. Run the setup wizard

```bash
python scripts/setup.py
```

The wizard walks you through:
- Configuring API keys (Anthropic, OpenAI)
- Setting up Gmail OAuth credentials
- Connecting your Notion CRM database
- Checking your profile files

### 3. Edit your profile

Fill in the four profile files in `profile/` with your real information:

| File | Purpose |
|------|---------|
| `PROFILE.md` | Professional background, skills, target roles, salary constraints |
| `GOALS.md` | Career goals, priorities, and what you're optimizing for |
| `RESUME.md` | Full resume in Markdown (used for resume tailoring) |
| `DECISION_POLICY.md` | Scoring rules, hard gates, and preferences |

These files are the AI's source of truth. Generic placeholders will produce poor results.

### 4. First run (dry run)

```bash
python -m apps.job_engine --dry-run --limit 10
```

This ingests jobs, scores them, and prints results to stdout without writing to the database or Notion.

### 5. Production run

```bash
python -m apps.job_engine
```

---

## Configuration

### `config.json`

The main configuration file controls ingestion sources and behavior:

- **`job_engine.gmail_queries`** — Gmail search queries for job alert emails
- **`job_engine.jobspy_searches`** — JobSpy board scraper search terms (requires `JOBSPY_ENABLED=true` in `.env`)
- **`job_engine.linkedin_rss_searches`** — LinkedIn RSS feed search terms
- **`job_engine.notion_sync`** — Notion database ID and sync toggle
- **`job_engine.resume_variant_urls`** — Google Drive URLs for each resume variant
- **`tracker`** — Application tracker settings (lookback, staleness thresholds, digest email)

### `policies/decision_policy.yaml`

Version-controlled scoring thresholds and escalation criteria:

- **`global_thresholds`** — Score cutoffs for APPLY (80+), SELECTIVE (50+), SKIP (<40)
- **`escalation_criteria`** — When to trigger the GPT-4o advisor layer (high-value roles, low confidence)
- **`priority_stack`** — Preferred role types in priority order
- **`aversion_list`** — Role types to penalize

### `.env`

API keys and feature flags (created by `scripts/setup.py`):

```
ANTHROPIC_API_KEY=sk-ant-...
OPENAI_API_KEY=sk-...
NOTION_API_KEY=ntn_...
JOBSPY_ENABLED=false
LOG_LEVEL=INFO
```

---

## Architecture

```
career-orchestrator/
├── apps/
│   └── job_engine/           # Main job search pipeline
│       ├── __main__.py       # CLI entry point and orchestration
│       ├── ingestor.py       # Multi-source job ingestion (Gmail, RSS, JobSpy, HN)
│       ├── deduper.py        # SQLite-backed deduplication and state tracking
│       ├── scorer.py         # Two-stage scoring (hard gates + LLM)
│       ├── reporter.py       # Markdown report generation
│       ├── notion_sync.py    # Bidirectional Notion CRM sync
│       ├── resume_tailor.py  # LLM-based resume variant generation
│       ├── contact_finder.py # Contact discovery link generation
│       ├── tracker.py        # Application status tracking via Gmail
│       ├── digest.py         # Daily email digest sender
│       ├── enricher.py       # LinkedIn stub enrichment
│       └── apply_planner.py  # Resume variant selection + priority scoring
├── packages/
│   ├── common/
│   │   ├── config.py         # Centralized config (config.json + .env)
│   │   └── logger.py         # Structured logging
│   ├── connectors/
│   │   ├── gmail.py          # Gmail API client
│   │   ├── notion.py         # Notion API client
│   │   └── gdrive.py         # Google Drive client
│   ├── llm/
│   │   └── prompt_runner.py  # Multi-provider LLM abstraction (Anthropic + OpenAI)
│   └── schemas/
│       ├── builder_output.py # Pydantic schema for builder (Claude) responses
│       ├── advisor_review.py # Pydantic schema for advisor (GPT-4o) responses
│       └── final_decision.py # Pydantic schema for adjudicated decisions
├── services/
│   ├── decision_engine.py    # Multi-model orchestration and adjudication
│   └── advisor_service.py    # GPT-4o advisor layer
├── policies/
│   └── decision_policy.yaml  # Version-controlled scoring policy
├── profile/                  # Your professional profile (AI context)
│   ├── PROFILE.md
│   ├── GOALS.md
│   ├── RESUME.md
│   └── DECISION_POLICY.md
├── config.json               # Runtime configuration
├── scripts/
│   └── setup.py              # Interactive setup wizard
└── tests/
```

### Key Design Decisions

- **Profile + Policy Pattern** — AI behavior is anchored to version-controlled Markdown and YAML files, not embedded in prompts. This makes scoring deterministic and debuggable.
- **Two-Stage Scoring** — Hard-gate regex pre-filters skip obviously irrelevant roles without burning LLM tokens. Only roles that pass gates go to the LLM.
- **Multi-Model Advisory** — Claude Haiku handles high-volume scoring (builder). GPT-4o reviews high-stakes roles (advisor). A decision engine adjudicates disagreements.
- **Bounded Autonomy** — The system proposes APPLY/SKIP, but humans maintain final approval via the Notion CRM. Feedback loops (fit ratings, user notes) improve future scoring.
- **Local-First Storage** — SQLite for job state, Markdown reports for human review. No cloud database dependency.

---

## API Costs

Typical daily usage scoring ~50-100 jobs:

| Component | Model | Est. Daily Cost |
|-----------|-------|----------------|
| Builder (scoring) | Claude Haiku | $0.15 - $0.40 |
| Advisor (high-stakes review) | GPT-4o | $0.10 - $0.30 |
| Resume tailoring | Claude Haiku | $0.05 - $0.20 |
| Enrichment / extraction | GPT-4o-mini | $0.02 - $0.10 |
| **Total** | | **~$0.30 - $1.00/day** |

Hard-gate pre-filters typically skip 30-50% of ingested jobs before any LLM call, significantly reducing costs. The advisor layer only activates for high-value or ambiguous roles (~10-20% of scored jobs).

For heavy usage (200+ jobs/day with full resume tailoring), expect $1.50 - $3.00/day.

---

## CLI Reference

```bash
# Standard run — ingest, score, sync, report
python -m apps.job_engine

# Dry run — ingest and score without persisting
python -m apps.job_engine --dry-run

# Limit scoring to N jobs (useful for testing)
python -m apps.job_engine --limit 10

# Include SKIP jobs in the Markdown report
python -m apps.job_engine --include-skip

# Skip the resume tailoring step
python -m apps.job_engine --skip-resume

# Force full LLM resume tailoring for all APPLY jobs
python -m apps.job_engine --full-tailor

# Re-score SKIP jobs from the latest run (after policy changes)
python -m apps.job_engine --rescore-last-skips

# Re-score SKIPs from a specific date
python -m apps.job_engine --rescore-last-skips --rescore-date 2026-03-10

# Re-enrich and re-score LinkedIn stubs with thin descriptions
python -m apps.job_engine --backfill-stubs

# Print the apply queue sorted by priority
python -m apps.job_engine --print-queue --min-priority 75

# Generate a rolling window report (last 7 days)
python -m apps.job_engine --window-report-days 7

# Clean up semantic duplicate entries in Notion
python -m apps.job_engine --cleanup-semantic-duplicates
```

### Cron Setup

Run twice daily on weekdays (8am and 4pm):

```cron
0 8,16 * * 1-5 /path/to/.venv/bin/python -m apps.job_engine >> /path/to/audit.log 2>&1
```

---

## Troubleshooting

### API key missing or invalid

```
EnvironmentError: Missing required env var: ANTHROPIC_API_KEY
```

Re-run `python scripts/setup.py` or manually add the key to `.env`.

### Gmail OAuth expired or missing

```
FileNotFoundError: data/credentials.json not found
```

Download your OAuth credentials from [Google Cloud Console](https://console.cloud.google.com/apis/credentials) and save to `data/credentials.json`. If your token has expired, delete `data/google_token.json` and re-authenticate on the next run.

### Notion permission denied

```
APIResponseError: Could not find database with ID ...
```

Make sure you've shared your Notion database with your integration. Go to the database page, click "..." > "Connections" > add your integration.

### JobSpy not installed

```
ModuleNotFoundError: No module named 'jobspy'
```

JobSpy must be installed from GitHub (the PyPI `jobspy` package is a different, unrelated project):

```bash
pip install git+https://github.com/speedyapply/JobSpy
```

Then set `JOBSPY_ENABLED=true` in `.env`.

### Lock file conflict

```
Job engine already running (lockfile age: 120s). Exiting.
```

A previous run may have crashed. Delete `data/job_engine.lock` to clear:

```bash
rm data/job_engine.lock
```

Stale locks older than 2 hours are automatically cleared.

### LLM rate limits or timeouts

The scorer handles transient API errors gracefully — failed jobs are marked as reprocessable and retried on the next run. If you see persistent failures, check your API key usage limits on the provider dashboards.

---

## License

**Business Source License 1.1 (BSL 1.1)**

Free for personal job searching and career management. Commercial use (operating a job search service, reselling, or integrating into a commercial product) is not permitted without a separate license.

See [LICENSE](LICENSE) for full terms.
