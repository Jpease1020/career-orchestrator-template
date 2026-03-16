# Resume Tailoring Pipeline (life-os)

This pipeline is native to `life-os` and runs from existing scored job output in `data/jobs.db`.

## What it does

For selected `APPLY` jobs, life-os now:

1. Pulls job details from `data/jobs.db` (title/company/raw description + scoring context)
2. Builds a fact ledger from `profile/RESUME.md`
3. Generates a tailored markdown resume draft
4. Verifies every claim against ledger facts (anti-exaggeration gate)
5. Scores resume quality against a fixed "great resume" rubric
6. Stores artifacts under `resume/out/<run>/`
7. Writes status + artifact metadata back to the `jobs` row

## Great Resume Rubric

Every generated resume is scored on:

- `role_alignment`
- `evidence_integrity`
- `impact_specificity`
- `clarity_scannability`
- `conciseness_signal`

Quality gate:

- `overall_score >= 80`
- `decision == STRONG`
- no `must_fix` items

## Verification gate

The gate is strict:

- `VERIFIED`: no unsupported claims, safe to use
- `BLOCKED`: verifier found unsupported/inflated claims
- `ERROR`: pipeline failed before verification finished

`BLOCKED` and `ERROR` runs still persist artifacts + metadata for audit/debugging.

## Artifacts per run

Each run writes:

- `job.json`
- `job-description.txt`
- `ledger.json`
- `prompt-generate.txt`
- `prompt-verify.txt`
- `generation.json`
- `verification.json`
- `quality_review.json`
- `resume.generated.md`
- `resume.final.md`
- `resume.final.clean.md` (submission-ready; fact-id citations removed)
- `summary.txt`

Location:

- `resume/out/<company>-<role>-<jobid>-<timestamp>/`

## DB metadata fields

The job row stores resume pipeline state in these columns:

- `resume_status`
- `resume_run_dir`
- `resume_final_path`
- `resume_verification_path`
- `resume_issue_count`
- `resume_verified`
- `resume_generated_at`
- `resume_model`
- `resume_error`
- `resume_quality_score`
- `resume_quality_decision`
- `resume_quality_path`

## How to run

Run the standard job engine first (to ingest + score):

```bash
.venv/bin/python -m apps.job_engine
```

Then run resume tailoring (auto-selects eligible APPLY jobs):

```bash
.venv/bin/python -m apps.job_engine.resume_tailor
```

Dry-run (write prompts/artifacts only):

```bash
.venv/bin/python -m apps.job_engine.resume_tailor --dry-run
```

Target specific job(s):

```bash
.venv/bin/python -m apps.job_engine.resume_tailor --job-id <job_id>
```
