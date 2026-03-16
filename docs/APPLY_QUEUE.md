# Daily Apply Queue (Uncapped)

This workflow is uncapped by count.

- Compute `apply_priority` for each scored `APPLY` / `SELECTIVE` job.
- Queue = all jobs with `apply_priority >= threshold` (default `75`).
- Work queue top-to-bottom each day.

## Commands

Run full engine (ingest, score, strategy fields, Notion sync):

```bash
.venv/bin/python -m apps.job_engine
```

Print uncapped queue:

```bash
.venv/bin/python -m apps.job_engine --print-queue --min-priority 75
```

(Equivalent dedicated command)

```bash
.venv/bin/python -m apps.job_engine.apply_queue --min-priority 75
```

If you added this feature mid-stream and want priorities for existing scored jobs:

```bash
.venv/bin/python -m apps.job_engine.apply_planner --refresh-db
```

## Resume Routing

Each job gets:

- `recommended_resume` (variant key)
- `resume_clean_path` (file to submit)
- `apply_plan` (10-minute execution checklist)

Current variants:

- `AI_SOLUTIONS_ENGINEER`
- `AI_SYSTEMS_ENGINEER`
- `STAFF_AI_PRODUCT`
- `FORWARD_DEPLOYED_AI`
- `AI_INTEGRATION_ENGINEER`
- `SENIOR_FULLSTACK_AI`

Files live in `resume/variants/`.

## Notion Fields (if present in schema)

- `Apply Priority`
- `Recommended Resume`
- `Apply Plan`
- `Resume Ready`
- `Resume Path`

Note: sync continues even if some properties are missing in Notion.
