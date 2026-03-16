# Job Application Tracker + Daily Digest — Design Doc
**Date:** 2026-02-26
**Status:** Approved — ready for implementation

---

## Goal

Use Gmail to automatically track job application progress and generate a daily digest so Justin always knows where every job stands and never forgets to respond to anyone.

**Two outputs per engine run:**
1. **Daily digest email** sent to Justin's own Gmail — five sections ordered by urgency
2. **macOS notification** (banner also syncs to iPhone + Apple Watch via iCloud)

**Bonus:** Notion `Status` field auto-advances when Gmail classification is confident enough.

---

## Approach Selected: LLM Gmail Classification (Option A)

Scan Gmail for emails from companies matching tracked jobs. Feed each matched email to a lightweight LLM call to classify event type and required action. Auto-update Notion where confident; surface ambiguous cases for manual review in the digest.

Rejected alternatives:
- **Option B (regex only):** Too many false positives from awkward phrasing; would require constant correction
- **Option C (digest only):** Solves the "don't forget" problem but not the "always know status" problem

---

## Architecture

```
Engine run
  → ingest_all() → score_batch() → write_report() → notion_sync()
  → tracker.run_tracker()
       → Gmail: fetch emails from last 48h
       → SQLite: get_tracked_jobs() → APPLY/SELECTIVE with notion_page_id
       → match_emails_to_jobs() → fuzzy company name matching
       → for each match: classify_email() via LLM (default_model, ~$0.0001/email)
       → confidence ≥ 85 → update_notion_status() + record last_activity_at
       → confidence 60–84 → surface in "Review These" digest section
       → confidence < 60 → ignore
       → staleness_check() → pure SQLite, no LLM
       → returns TrackingResult
  → digest.run_digest(tracking_result, new_scored_jobs)
       → build_html_digest() → 5 sections
       → send_email() via Gmail API (gmail.send scope)
  → macOS notification via osascript
```

---

## Section 1: Email Matching

**Strategy:** Normalize company names + email sender domains, fuzzy match.

1. Extract email sender domain (e.g. `"jane@sentinelone.com"` → `"sentinelone"`)
2. Normalize job company name (lowercase, strip punctuation/spaces → `"sentinelone"`)
3. Substring match: `normalized_domain` in `normalized_company` or vice versa
4. Fallback: `difflib.SequenceMatcher` ratio ≥ 0.75 for unusual company names
5. Gmail lookback: **48 hours** (configurable) — catches weekends

---

## Section 2: LLM Classification

**Model:** `config.default_model` (gpt-4o-mini, ~$0.0001/call)
**Input:** subject + sender + first 500 chars of body + current Notion Status

**Output schema:**
```json
{
  "event_type": "phone_screen_invite | interview_invite | rejection | offer | needs_reply | fyi | unknown",
  "new_status": "Phone Screen | Interview | Offer | Passed | null",
  "confidence": 0–100,
  "needs_reply": true,
  "reply_urgency": "today | this_week | null",
  "summary": "One sentence — e.g. 'Scheduling a 30-min call with hiring manager'"
}
```

**Confidence thresholds:**
| Confidence | Action |
|---|---|
| ≥ 85 | Auto-update Notion Status + record `last_activity_at` |
| 60–84 | Show in "Review These" digest section — no Notion write |
| < 60 | Ignore (newsletter / weak match slipped through) |

---

## Section 3: Daily Digest Email

**Subject:** `🔎 Job Search Digest — Feb 26 · 2 need replies · 1 advanced`

**Five sections (ordered by urgency):**

```
🔴  REPLY TODAY (N)
    Company — Title
    "LLM summary of what the email said"
    → [Open email]  [Open Notion]

🟡  REVIEW THESE (N)  [Notion not auto-updated — confidence 60–84%]
    Company — Title
    "Received email, unclear if action needed (confidence 72%)"
    → [Open email]  [Open Notion]

📊  FULL PIPELINE  (N active)
    APPLY   Company — Title      Status        last_activity
    APPLY   Company — Title      Applied       5d ago
    SELECT  Company — Title      New           apply now

🧊  GOING COLD  (N)  [Applied 7+ days, no email activity]
    Company — Title  (applied Nd ago, no response)

✨  NEW TODAY  (N new APPLY/SELECTIVE from this run)
    APPLY   Company — Title      score=88
```

**Skip sending** if: zero items in all sections (no replies needed, no advances, no new jobs, nothing cold). Keeps inbox clean on quiet days.

**macOS notification:** `Job Search: 2 reply · 1 advanced · 18 active`
Syncs to iPhone + Apple Watch via iCloud notifications automatically.

---

## Section 4: Notion Updates + Staleness Detection

**Notion auto-update rules:**
- Tracker calls `notion_client.pages.update()` only on confidence ≥ 85
- Manual Notion changes are never overwritten by the tracker
- `Status` property only advances — tracker won't downgrade a status

**Staleness rules (SQLite only, no LLM cost):**
| Condition | Flag in Digest |
|---|---|
| Status = `New` + in Notion 3+ days | "Haven't applied yet" |
| Status = `Applied` + no email activity 7+ days | "Going Cold" |
| Status = `Phone Screen` or `Interview` + no email 5+ days | "Follow up?" |

All thresholds configurable in `config.json`.

---

## Section 5: Files + Config

### New files
| File | Purpose |
|---|---|
| `apps/job_engine/tracker.py` | Email matching + LLM classification + Notion status updates |
| `apps/job_engine/digest.py` | HTML digest assembly + Gmail send |

### Modified files
| File | Change |
|---|---|
| `apps/job_engine/__main__.py` | Wire `run_tracker()` + `run_digest()` after `notion_sync`; update macOS notification string |
| `apps/job_engine/deduper.py` | Add `last_activity_at` column migration; add `get_tracked_jobs()` |
| `packages/connectors/gmail.py` | Add `gmail.send` to SCOPES; add `send_email(to, subject, html)` function |
| `config.json` | Add `tracker` config block |
| `packages/common/config.py` | Add `tracker_*` config properties |

### New `config.json` tracker block
```json
"tracker": {
  "enabled": true,
  "lookback_hours": 48,
  "confidence_threshold": 85,
  "stale_applied_days": 7,
  "stale_new_days": 3,
  "stale_active_days": 5,
  "digest_to_email": "",
  "digest_enabled": true
}
```

`digest_to_email` — set to Justin's Gmail address. Defaults to empty (digest skipped) until configured.

### Gmail scope change
Current: `gmail.readonly`
New: `gmail.readonly` + `gmail.send`

Since Gmail OAuth is not yet configured, Justin authorizes once with both scopes. If already authorized (token exists), delete `data/google_token.json` and re-run to re-authorize with expanded scopes.

---

## Cost Estimate

- **LLM:** ~$0.0001/email × ~10 matched emails/day = ~$0.001/day (~$0.03/month)
- **Gmail API:** Free tier — thousands of calls/day allowed
- **Notion API:** Free plan — no limits for text content

**Total new cost: negligible.**

---

## Out of Scope (future iterations)

- Parsing LinkedIn digest emails to extract individual job listings (currently each digest = one record)
- Two-way Notion sync (reading manual Status changes back into SQLite)
- Slack/iMessage notifications (macOS notification covers all devices via iCloud)
- Reply drafting / suggested responses
