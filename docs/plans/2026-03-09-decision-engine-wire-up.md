# Decision Engine Wire-Up Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Wire `services/decision_engine.py` + `services/advisor_service.py` into the live scoring pipeline, then build a golden-dataset eval harness that produces precision/recall numbers.

**Architecture:** `scorer.py` stage 2 now calls `DecisionEngine.run(job)` instead of `run_prompt()` directly. The engine handles builder (Claude) → escalation check → optional advisor (GPT-4o) → adjudication → audit log. All downstream code (`mark_scored`, `apply_planner`, `notion_sync`) is unchanged — `score_job()` still returns a backward-compatible `dict`.

**Tech Stack:** Python 3.11+, Pydantic v2, existing `packages/llm/prompt_runner.py`, SQLite via `deduper.py`.

---

## Phase 1a — Wire-up (Days 1–3)

---

### Task 1: Create Pydantic schemas package

**Files:**
- Create: `packages/schemas/__init__.py`
- Create: `packages/schemas/builder_output.py`
- Create: `packages/schemas/advisor_review.py`
- Create: `packages/schemas/final_decision.py`
- Create: `tests/schemas/test_schemas.py`

**Step 1: Write the failing tests**

```python
# tests/schemas/test_schemas.py
import pytest
from packages.schemas.builder_output import BuilderOutput
from packages.schemas.advisor_review import AdvisorReview
from packages.schemas.final_decision import FinalDecision


def test_builder_output_valid():
    data = {
        "fit_score": 82,
        "confidence_score": 75,
        "ambiguity_flags": ["title_inflation"],
        "matched_requirements": ["React", "TypeScript"],
        "missing_requirements": ["Kubernetes"],
        "rationale": "Strong AI stack match.",
        "proposed_label": "APPLY",
        "risks": ["Possible title inflation"],
        "best_angles": ["Career-Orchestrator as production AI system"],
        "comp_fit": "Salary aligns.",
        "role_fit": "AI integration focus.",
        "tech_fit": "React/Node overlap.",
        "cover_bullets": ["Angle 1"],
    }
    b = BuilderOutput.model_validate(data)
    assert b.fit_score == 82
    assert b.proposed_label == "APPLY"


def test_advisor_review_valid():
    data = {
        "recommended_label": "SELECTIVE",
        "critique_summary": "Title inflation risk — JD reads Senior, not Staff.",
        "disagreement_type": "TITLE_INFLATION",
        "risk_notes": ["Title likely downgraded in offer"],
        "suggested_pivots": ["Target CTO directly"],
        "adjusted_score": 72,
    }
    a = AdvisorReview.model_validate(data)
    assert a.recommended_label == "SELECTIVE"
    assert a.adjusted_score == 72


def test_final_decision_to_scorer_result():
    fd = FinalDecision(
        canonical_label="SELECTIVE",
        escalated=True,
        builder_label="APPLY",
        advisor_label="SELECTIVE",
        adjudication_reason="Advisor downgrade: title inflation",
        policy_version="1.0.0",
        decision_trace_id="abc123",
        fit_score=72,
        best_angles=["Strong orchestration background"],
        risks=["Title inflation"],
        reasoning="Staff title but JD reads Senior.",
        comp_fit="Salary aligns.",
        role_fit="AI focus match.",
        tech_fit="React/Node overlap.",
        cover_bullets=["Angle 1"],
        confidence_score=75,
        ambiguity_flags=["title_inflation"],
    )
    result = fd.to_scorer_result()
    assert result["label"] == "SELECTIVE"
    assert result["score"] == 72
    assert result["best_angles"] == ["Strong orchestration background"]
    assert result["escalated"] is True


def test_builder_output_rejects_invalid_label():
    with pytest.raises(Exception):
        BuilderOutput.model_validate({
            "fit_score": 80,
            "confidence_score": 90,
            "ambiguity_flags": [],
            "matched_requirements": [],
            "missing_requirements": [],
            "rationale": "test",
            "proposed_label": "GARBAGE",  # invalid
            "risks": [],
            "best_angles": [],
        })
```

**Step 2: Run tests to confirm they fail**

```bash
cd /Users/justinpease/workspace/career-orchestrator
python -m pytest tests/schemas/test_schemas.py -v
```

Expected: `ModuleNotFoundError: No module named 'packages.schemas'`

**Step 3: Create the schema models**

```python
# packages/schemas/__init__.py
from packages.schemas.builder_output import BuilderOutput
from packages.schemas.advisor_review import AdvisorReview
from packages.schemas.final_decision import FinalDecision

__all__ = ["BuilderOutput", "AdvisorReview", "FinalDecision"]
```

```python
# packages/schemas/builder_output.py
from __future__ import annotations
from typing import Literal
from pydantic import BaseModel, field_validator


class BuilderOutput(BaseModel):
    fit_score: int
    confidence_score: int
    ambiguity_flags: list[str]
    matched_requirements: list[str] = []
    missing_requirements: list[str] = []
    rationale: str
    proposed_label: Literal["APPLY", "SELECTIVE", "NEEDS_REVIEW", "SKIP"]
    risks: list[str] = []
    best_angles: list[str] = []
    # Downstream fields for mark_scored compatibility
    comp_fit: str = ""
    role_fit: str = ""
    tech_fit: str = ""
    cover_bullets: list[str] = []
    hard_gates_triggered: list[str] = []
    # Backward compat aliases
    @property
    def label(self) -> str:
        return self.proposed_label
    @property
    def score(self) -> int:
        return self.fit_score
    # Accept legacy "label" key from existing scorer output
    @classmethod
    def from_legacy(cls, data: dict) -> "BuilderOutput":
        """Parse existing scorer output that uses 'label' instead of 'proposed_label'."""
        d = dict(data)
        if "label" in d and "proposed_label" not in d:
            d["proposed_label"] = d.pop("label")
        if "reasoning" in d and "rationale" not in d:
            d["rationale"] = d.pop("reasoning")
        # fit_score may come as "score" from older runs
        if "score" in d and "fit_score" not in d:
            d["fit_score"] = d.pop("score")
        return cls.model_validate(d)
```

```python
# packages/schemas/advisor_review.py
from __future__ import annotations
from typing import Literal
from pydantic import BaseModel

DISAGREEMENT_TYPES = Literal[
    "NONE",
    "REQUIREMENT_MISMATCH",
    "CREDIBILITY_RISK",
    "COMP_MISMATCH",
    "DOMAIN_MISMATCH",
    "STACK_AVERSION",
    "TITLE_INFLATION",
]


class AdvisorReview(BaseModel):
    recommended_label: Literal["APPLY", "SELECTIVE", "NEEDS_REVIEW", "SKIP"]
    critique_summary: str
    disagreement_type: DISAGREEMENT_TYPES = "NONE"
    risk_notes: list[str] = []
    suggested_pivots: list[str] = []
    adjusted_score: int

    @classmethod
    def from_legacy(cls, data: dict) -> "AdvisorReview":
        """Map old advisor_service.py output to this schema."""
        d = dict(data)
        # Old advisor used "consensus" field with different label names
        label_map = {
            "AUTO-APPLY": "APPLY",
            "TAILOR_HEAVILY": "SELECTIVE",
            "REJECT": "SKIP",
            "HOLD_FOR_HUMAN_REVIEW": "NEEDS_REVIEW",
            "APPLY": "APPLY",
            "SELECTIVE": "SELECTIVE",
            "NEEDS_REVIEW": "NEEDS_REVIEW",
            "SKIP": "SKIP",
        }
        if "consensus" in d and "recommended_label" not in d:
            d["recommended_label"] = label_map.get(d.pop("consensus"), "NEEDS_REVIEW")
        if "overrule_rationale" in d and "critique_summary" not in d:
            d["critique_summary"] = d.pop("overrule_rationale")
        if "stress_test_insights" in d and "risk_notes" not in d:
            d["risk_notes"] = d.pop("stress_test_insights", [])
        if "strategic_pivot" in d and "suggested_pivots" not in d:
            pivot = d.pop("strategic_pivot")
            d["suggested_pivots"] = [pivot] if pivot else []
        if "disagreement_type" not in d:
            d["disagreement_type"] = "NONE"
        return cls.model_validate(d)
```

```python
# packages/schemas/final_decision.py
from __future__ import annotations
from typing import Literal
from pydantic import BaseModel


class FinalDecision(BaseModel):
    canonical_label: Literal["APPLY", "SELECTIVE", "NEEDS_REVIEW", "SKIP"]
    escalated: bool
    builder_label: str
    advisor_label: str | None
    adjudication_reason: str
    policy_version: str
    decision_trace_id: str
    # Score / output fields
    fit_score: int
    confidence_score: int = 0
    ambiguity_flags: list[str] = []
    best_angles: list[str] = []
    risks: list[str] = []
    reasoning: str
    # mark_scored compat fields
    comp_fit: str = ""
    role_fit: str = ""
    tech_fit: str = ""
    cover_bullets: list[str] = []

    def to_scorer_result(self) -> dict:
        """Return dict format expected by mark_scored() and build_apply_strategy()."""
        return {
            "label": self.canonical_label,
            "score": self.fit_score,
            "fit_score": self.fit_score,
            "confidence_score": self.confidence_score,
            "ambiguity_flags": self.ambiguity_flags,
            "reasoning": self.reasoning,
            "cover_bullets": self.cover_bullets,
            "comp_fit": self.comp_fit,
            "role_fit": self.role_fit,
            "tech_fit": self.tech_fit,
            "risks": self.risks,
            "best_angles": self.best_angles,
            "escalated": self.escalated,
            "advisor_label": self.advisor_label,
            "adjudication_reason": self.adjudication_reason,
            "decision_trace_id": self.decision_trace_id,
            "decision_source": "BUILDER_ADVISOR_CONSENSUS" if self.escalated else "BUILDER_ONLY",
        }
```

**Step 4: Run tests to confirm they pass**

```bash
python -m pytest tests/schemas/test_schemas.py -v
```

Expected: 4 PASSED

**Step 5: Commit**

```bash
git add packages/schemas/ tests/schemas/
git commit -m "feat(schemas): add Pydantic models for builder/advisor/final-decision contracts"
```

---

### Task 2: Update `advisor_service.py` to use `AdvisorReview` schema

**Files:**
- Modify: `services/advisor_service.py`
- Create: `prompts/advisor_prompt.md`
- Create: `tests/services/test_advisor_service.py`

**Step 1: Write the failing test**

```python
# tests/services/test_advisor_service.py
import pytest
from unittest.mock import patch
from packages.schemas.advisor_review import AdvisorReview
from services.advisor_service import run_advisor_review


MOCK_ADVISOR_RESPONSE = {
    "recommended_label": "SELECTIVE",
    "critique_summary": "Title says Staff but JD reads Senior scope.",
    "disagreement_type": "TITLE_INFLATION",
    "risk_notes": ["Offer may come in at Senior level"],
    "suggested_pivots": ["Verify scope with recruiter"],
    "adjusted_score": 70,
}

SAMPLE_JOB = {
    "title": "Staff AI Engineer",
    "company": "Acme Corp",
    "raw": "We are looking for a Staff AI Engineer to build LLM-powered features...",
}

SAMPLE_BUILDER = {
    "fit_score": 82,
    "proposed_label": "APPLY",
    "reasoning": "Strong AI stack match.",
    "ambiguity_flags": ["title_inflation"],
    "confidence_score": 78,
}


def test_run_advisor_review_returns_advisor_review(monkeypatch):
    monkeypatch.setattr(
        "services.advisor_service.run_prompt",
        lambda **kwargs: MOCK_ADVISOR_RESPONSE,
    )
    result = run_advisor_review(SAMPLE_JOB, SAMPLE_BUILDER)
    assert isinstance(result, AdvisorReview)
    assert result.recommended_label == "SELECTIVE"
    assert result.disagreement_type == "TITLE_INFLATION"


def test_run_advisor_review_handles_error(monkeypatch):
    def raise_error(**kwargs):
        raise RuntimeError("API failure")
    monkeypatch.setattr("services.advisor_service.run_prompt", raise_error)
    result = run_advisor_review(SAMPLE_JOB, SAMPLE_BUILDER)
    assert isinstance(result, AdvisorReview)
    assert result.recommended_label == "NEEDS_REVIEW"
```

**Step 2: Run test to confirm it fails**

```bash
python -m pytest tests/services/test_advisor_service.py -v
```

Expected: FAIL — `run_advisor_review` returns `dict`, not `AdvisorReview`

**Step 3: Extract advisor prompt to `prompts/advisor_prompt.md`**

```markdown
<!-- prompts/advisor_prompt.md -->
You are a Senior AI Systems Architect and Strategic Advisor performing a "Stress Test" on a job fit assessment.

A Builder model (Claude) has provided an initial score. Your job is to critique it skeptically.

Look specifically for:
1. **Title Inflation** — Is "Staff Engineer" actually a Senior role in disguise?
2. **Stack Aversion** — Does the JD mention legacy tech (Java/Spring) the candidate avoids?
3. **Domain Mismatch** — Does the candidate's background actually map to this specific domain?
4. **Credibility Risk** — Does the company or JD seem low-signal or unstable?
5. **Requirement Mismatch** — Are there hard requirements the builder may have glossed over?

Return ONLY a valid JSON object with this EXACT schema:
{
  "recommended_label": "APPLY" | "SELECTIVE" | "NEEDS_REVIEW" | "SKIP",
  "critique_summary": "2-3 sentences on your overall assessment and where you agree/disagree.",
  "disagreement_type": "NONE" | "REQUIREMENT_MISMATCH" | "CREDIBILITY_RISK" | "COMP_MISMATCH" | "DOMAIN_MISMATCH" | "STACK_AVERSION" | "TITLE_INFLATION",
  "risk_notes": ["Specific risk 1", "Specific risk 2"],
  "suggested_pivots": ["Actionable suggestion for the human (e.g., 'Verify scope with recruiter')"],
  "adjusted_score": 0-100
}
```

**Step 4: Update `services/advisor_service.py`**

```python
"""
advisor_service.py — GPT-4o "Senior Architect" review layer.

Returns AdvisorReview (Pydantic). On error, returns a safe NEEDS_REVIEW fallback.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from packages.llm.prompt_runner import run_prompt
from packages.common.logger import get_logger
from packages.common.config import load_profile
from packages.schemas.advisor_review import AdvisorReview

if TYPE_CHECKING:
    from packages.schemas.builder_output import BuilderOutput

log = get_logger(__name__)

_PROMPT_PATH = Path(__file__).parent.parent / "prompts" / "advisor_prompt.md"


def _load_system_prompt() -> str:
    if _PROMPT_PATH.exists():
        return _PROMPT_PATH.read_text()
    raise FileNotFoundError(f"Advisor prompt not found at {_PROMPT_PATH}")


def run_advisor_review(
    job_record: dict,
    builder_output: dict | "BuilderOutput",
) -> AdvisorReview:
    """Execute the GPT-4o second-opinion review. Returns AdvisorReview."""
    profile = load_profile()
    system = _load_system_prompt()

    # Accept both Pydantic model and legacy dict
    if hasattr(builder_output, "model_dump"):
        b = builder_output.model_dump()
    else:
        b = builder_output

    user_prompt = f"""## CANDIDATE PROFILE
{profile}

## JOB RECORD
Title: {job_record.get('title')}
Company: {job_record.get('company')}
Description: {job_record.get('raw', '')[:2000]}

## BUILDER ASSESSMENT (Claude)
Label: {b.get('proposed_label') or b.get('label')}
Score: {b.get('fit_score') or b.get('score')}
Confidence: {b.get('confidence_score', 'N/A')}
Reasoning: {b.get('rationale') or b.get('reasoning')}
Ambiguity Flags: {b.get('ambiguity_flags', [])}

Perform your stress test now."""

    log.info("Running Advisor Review (GPT-4o) for %s — %s", job_record.get('company'), job_record.get('title'))

    try:
        raw = run_prompt(
            system=system,
            user=user_prompt,
            provider="openai",
            expect_json=True,
        )
        return AdvisorReview.from_legacy(raw)
    except Exception as e:
        log.error("Advisor Review failed: %s", e)
        return AdvisorReview(
            recommended_label="NEEDS_REVIEW",
            critique_summary=f"Advisor service error: {e}",
            disagreement_type="NONE",
            risk_notes=["System error during review phase"],
            suggested_pivots=[],
            adjusted_score=b.get("fit_score") or b.get("score") or 0,
        )
```

**Step 5: Run tests to confirm they pass**

```bash
python -m pytest tests/services/test_advisor_service.py -v
```

Expected: 2 PASSED

**Step 6: Commit**

```bash
git add services/advisor_service.py prompts/advisor_prompt.md tests/services/
git commit -m "feat(advisor): align AdvisorReview to Pydantic schema, extract prompt to file"
```

---

### Task 3: Add `DecisionEngine.run()` entry point

**Files:**
- Modify: `services/decision_engine.py`
- Create: `tests/services/test_decision_engine.py`

**Step 1: Write the failing tests**

```python
# tests/services/test_decision_engine.py
import pytest
from unittest.mock import patch, MagicMock
from packages.schemas.final_decision import FinalDecision


@pytest.fixture
def engine():
    from services.decision_engine import DecisionEngine
    return DecisionEngine()


BUILDER_APPLY = {
    "fit_score": 85,
    "confidence_score": 80,
    "ambiguity_flags": [],
    "proposed_label": "APPLY",
    "rationale": "Strong AI fit.",
    "risks": [],
    "best_angles": ["Career-Orchestrator demo"],
    "comp_fit": "Good.",
    "role_fit": "Good.",
    "tech_fit": "Good.",
}

HIGH_VALUE_JOB = {
    "id": "job-001",
    "title": "Staff AI Engineer",
    "company": "Acme",
    "salary_max": 200_000,
    "raw": "Build LLM systems...",
}

LOW_VALUE_JOB = {
    "id": "job-002",
    "title": "Senior Engineer",
    "company": "Startup",
    "salary_max": 130_000,
    "raw": "Build web apps...",
}


def test_should_escalate_high_value(engine):
    assert engine.should_escalate(BUILDER_APPLY, HIGH_VALUE_JOB) is True


def test_should_not_escalate_low_value(engine):
    low_builder = {**BUILDER_APPLY, "fit_score": 60}
    assert engine.should_escalate(low_builder, LOW_VALUE_JOB) is False


def test_should_escalate_low_confidence(engine):
    uncertain_builder = {**BUILDER_APPLY, "confidence_score": 55}
    assert engine.should_escalate(uncertain_builder, LOW_VALUE_JOB) is True


def test_run_no_escalation_returns_final_decision(engine, monkeypatch):
    monkeypatch.setattr(
        "services.decision_engine.score_builder",
        lambda job: BUILDER_APPLY,
    )
    monkeypatch.setattr(
        "services.decision_engine.DecisionEngine.should_escalate",
        lambda self, b, j: False,
    )
    result = engine.run(LOW_VALUE_JOB)
    assert isinstance(result, FinalDecision)
    assert result.escalated is False
    assert result.canonical_label == "APPLY"


def test_run_with_escalation_returns_final_decision(engine, monkeypatch):
    from packages.schemas.advisor_review import AdvisorReview
    monkeypatch.setattr(
        "services.decision_engine.score_builder",
        lambda job: BUILDER_APPLY,
    )
    monkeypatch.setattr(
        "services.decision_engine.DecisionEngine.should_escalate",
        lambda self, b, j: True,
    )
    monkeypatch.setattr(
        "services.decision_engine.run_advisor_review",
        lambda job, builder: AdvisorReview(
            recommended_label="SELECTIVE",
            critique_summary="Title inflation risk.",
            disagreement_type="TITLE_INFLATION",
            risk_notes=["Possible downgrade"],
            suggested_pivots=[],
            adjusted_score=70,
        ),
    )
    result = engine.run(HIGH_VALUE_JOB)
    assert isinstance(result, FinalDecision)
    assert result.escalated is True
    assert result.canonical_label == "SELECTIVE"
    assert result.advisor_label == "SELECTIVE"
```

**Step 2: Run tests to confirm they fail**

```bash
python -m pytest tests/services/test_decision_engine.py -v
```

Expected: FAIL — `DecisionEngine` has no `run()` method; `score_builder` not importable

**Step 3: Update `services/decision_engine.py`**

Add the following to `services/decision_engine.py`. Keep all existing methods (`should_escalate`, `adjudicate`, `log_decision_trace`) — just add `run()` and a module-level `score_builder()` stub, then add Pydantic imports and update `adjudicate()` to return `FinalDecision`:

```python
# Add these imports at the top of decision_engine.py
import uuid
from packages.schemas.builder_output import BuilderOutput
from packages.schemas.advisor_review import AdvisorReview
from packages.schemas.final_decision import FinalDecision
from services.advisor_service import run_advisor_review

# Module-level builder function (imported by scorer.py after Task 4)
# This function signature is set here so tests can monkeypatch it.
def score_builder(job: dict) -> dict:
    """Call Claude Sonnet to score a job. Imported from scorer to avoid circular import."""
    from apps.job_engine.scorer import _run_builder
    return _run_builder(job)
```

Then update `adjudicate()` to return `FinalDecision` and add `run()`:

```python
def adjudicate(
    self,
    builder_output: dict | BuilderOutput,
    advisor_review: AdvisorReview | None = None,
) -> FinalDecision:
    """Merge builder and advisor outputs into a FinalDecision."""
    # Normalize builder to dict for safe field access
    if hasattr(builder_output, "model_dump"):
        b = builder_output.model_dump()
    else:
        b = builder_output

    builder_label = b.get("proposed_label") or b.get("label", "NEEDS_REVIEW")
    fit_score = b.get("fit_score") or b.get("score", 0)
    policy_version = self.policy.get("version", "1.0.0")
    trace_id = str(uuid.uuid4())[:8]

    LABEL_MAP = {
        "AUTO-APPLY": "APPLY",
        "TAILOR_HEAVILY": "SELECTIVE",
        "REJECT": "SKIP",
        "HOLD_FOR_HUMAN_REVIEW": "NEEDS_REVIEW",
        "APPLY": "APPLY",
        "SELECTIVE": "SELECTIVE",
        "NEEDS_REVIEW": "NEEDS_REVIEW",
        "SKIP": "SKIP",
    }
    canonical_builder = LABEL_MAP.get(builder_label, "NEEDS_REVIEW")

    if not advisor_review:
        return FinalDecision(
            canonical_label=canonical_builder,
            escalated=False,
            builder_label=canonical_builder,
            advisor_label=None,
            adjudication_reason="Builder only — no escalation triggered.",
            policy_version=policy_version,
            decision_trace_id=trace_id,
            fit_score=fit_score,
            confidence_score=b.get("confidence_score", 0),
            ambiguity_flags=b.get("ambiguity_flags", []),
            best_angles=b.get("best_angles", []),
            risks=b.get("risks", []),
            reasoning=b.get("rationale") or b.get("reasoning", ""),
            comp_fit=b.get("comp_fit", ""),
            role_fit=b.get("role_fit", ""),
            tech_fit=b.get("tech_fit", ""),
            cover_bullets=b.get("cover_bullets", []),
        )

    advisor_canonical = LABEL_MAP.get(advisor_review.recommended_label, "NEEDS_REVIEW")
    disagreement = advisor_review.disagreement_type or "NONE"

    # Adjudication rules
    if disagreement == "REQUIREMENT_MISMATCH":
        final_label = "SKIP"
        reason = f"Advisor: hard requirement mismatch ({disagreement})"
    elif disagreement == "CREDIBILITY_RISK":
        final_label = "SELECTIVE"
        reason = f"Advisor: credibility risk — downgraded to SELECTIVE"
    elif canonical_builder == "APPLY" and advisor_canonical == "SKIP":
        final_label = "NEEDS_REVIEW"
        reason = "Strong builder/advisor disagreement — human review required"
    else:
        final_label = advisor_canonical
        reason = advisor_review.critique_summary

    return FinalDecision(
        canonical_label=final_label,
        escalated=True,
        builder_label=canonical_builder,
        advisor_label=advisor_canonical,
        adjudication_reason=reason,
        policy_version=policy_version,
        decision_trace_id=trace_id,
        fit_score=advisor_review.adjusted_score,
        confidence_score=b.get("confidence_score", 0),
        ambiguity_flags=b.get("ambiguity_flags", []),
        best_angles=b.get("best_angles", []),
        risks=b.get("risks", []) + advisor_review.risk_notes,
        reasoning=advisor_review.critique_summary,
        comp_fit=b.get("comp_fit", ""),
        role_fit=b.get("role_fit", ""),
        tech_fit=b.get("tech_fit", ""),
        cover_bullets=b.get("cover_bullets", []),
    )


def run(self, job: dict) -> FinalDecision:
    """
    Full pipeline entry point: builder → escalation → optional advisor → adjudicate → log.

    Args:
        job: Raw job record dict from the database

    Returns:
        FinalDecision ready for to_scorer_result() conversion
    """
    job_id = str(job.get("id", "unknown"))
    log.info("DecisionEngine.run: %s — %s @ %s", job_id, job.get("title"), job.get("company"))

    # Stage 2: Builder (Claude Sonnet)
    builder_raw = score_builder(job)
    builder = BuilderOutput.from_legacy(builder_raw)

    # Escalation check
    advisor_review = None
    if self.should_escalate(builder.model_dump(), job):
        advisor_review = run_advisor_review(job, builder)

    # Adjudicate
    final_decision = self.adjudicate(builder, advisor_review)

    # Audit log
    self.log_decision_trace(
        job_id=job_id,
        builder_output=builder.model_dump(),
        advisor_review=advisor_review.model_dump() if advisor_review else None,
        final_decision=final_decision.model_dump(),
    )

    return final_decision
```

**Step 4: Run tests**

```bash
python -m pytest tests/services/test_decision_engine.py -v
```

Expected: 5 PASSED

**Step 5: Commit**

```bash
git add services/decision_engine.py tests/services/test_decision_engine.py
git commit -m "feat(decision-engine): add run() entry point with Pydantic contracts and adjudication"
```

---

### Task 4: Extract builder function + update `scorer.py`

**Files:**
- Modify: `apps/job_engine/scorer.py`
- Modify: `tests/job_engine/test_scorer.py` (update existing)

**Context:** `scorer.py` currently has one public function `score_job(job)` that does Stage 1 (hard gates) + Stage 2 (Claude call). We need to:
1. Extract the Claude call into a `_run_builder(job)` function (used by `DecisionEngine.score_builder`)
2. Change `score_job()` to call `DecisionEngine.run()` for Stage 2 and return `FinalDecision.to_scorer_result()`

Stage 1 (hard gates in `_check_hard_gates`) is **not changed**.

**Step 1: Write the failing test**

```python
# Add to tests/job_engine/test_scorer.py (alongside existing tests)
from unittest.mock import patch
from apps.job_engine.scorer import score_job, _run_builder


def test_score_job_returns_dict_with_required_keys():
    """score_job must return a dict compatible with mark_scored."""
    job = {
        "id": "test-001",
        "title": "AI Integration Engineer",
        "company": "Acme",
        "salary_max": 180_000,
        "raw": "Build LLM-powered automation workflows with Python and React. " * 30,
    }
    mock_builder_result = {
        "label": "APPLY",
        "fit_score": 82,
        "confidence_score": 78,
        "ambiguity_flags": [],
        "reasoning": "Strong match.",
        "risks": [],
        "best_angles": ["Orchestration demo"],
        "comp_fit": "Good.",
        "role_fit": "Good.",
        "tech_fit": "Good.",
    }
    with patch("apps.job_engine.scorer._run_builder", return_value=mock_builder_result), \
         patch("apps.job_engine.scorer.DecisionEngine") as mock_engine_cls:
        mock_engine = mock_engine_cls.return_value
        from packages.schemas.final_decision import FinalDecision
        mock_fd = FinalDecision(
            canonical_label="APPLY",
            escalated=False,
            builder_label="APPLY",
            advisor_label=None,
            adjudication_reason="Builder only",
            policy_version="1.0.0",
            decision_trace_id="abc",
            fit_score=82,
            best_angles=["Orchestration demo"],
            risks=[],
            reasoning="Strong match.",
        )
        mock_engine.run.return_value = mock_fd
        result = score_job(job)

    assert "label" in result
    assert "score" in result
    assert result["label"] in ("APPLY", "SELECTIVE", "NEEDS_REVIEW", "SKIP")


def test_run_builder_returns_dict():
    """_run_builder calls Claude and returns a raw dict."""
    job = {
        "title": "AI Engineer",
        "company": "Test",
        "raw": "Build AI systems with Python. " * 50,
    }
    with patch("apps.job_engine.scorer.run_prompt", return_value={
        "label": "SELECTIVE",
        "fit_score": 65,
        "confidence_score": 70,
        "ambiguity_flags": [],
        "reasoning": "ok",
        "risks": [],
        "best_angles": [],
    }):
        result = _run_builder(job)
    assert result["label"] == "SELECTIVE"
```

**Step 2: Run test to confirm it fails**

```bash
python -m pytest tests/job_engine/test_scorer.py -v -k "test_score_job_returns_dict or test_run_builder"
```

Expected: FAIL — `_run_builder` does not exist

**Step 3: Update `scorer.py`**

In `scorer.py`:
1. Add `from services.decision_engine import DecisionEngine` import
2. Extract the Stage 2 `run_prompt()` call into a new `_run_builder(job)` function
3. Replace the body of `score_job()` Stage 2 block with `DecisionEngine().run(job)`

```python
# Replace the bottom of scorer.py (everything after _check_hard_gates returns None)
# Keep SYSTEM_PROMPT and all existing imports

def _run_builder(job: dict) -> dict:
    """
    Stage 2: Call Claude Sonnet to score the job.
    Returns a raw dict (the LLM's JSON output).
    Called by DecisionEngine.score_builder().
    """
    profile = load_profile()
    policy = _load_policy_yaml()

    user_prompt = f"""## CANDIDATE PROFILE
{profile}

## DECISION POLICY (YAML)
{yaml.dump(policy)}

## JOB POSTING
Title: {job.get('title')}
Company: {job.get('company')}
Salary Max: {job.get('salary_max', 'Not listed')}

Full Text:
{job.get('raw', '')[:2500]}

Score this job. Return only the JSON object."""

    return run_prompt(
        system=SYSTEM_PROMPT,
        user=user_prompt,
        provider="anthropic",
        expect_json=True,
    )


def score_job(job: dict) -> dict:
    """
    Score a single job. Returns a dict compatible with mark_scored().

    Stage 1: Hard gates (deterministic, no LLM)
    Stage 2+: DecisionEngine (builder → optional advisor → adjudication → audit log)
    """
    # Stage 1: Hard gates (unchanged)
    gate_result = _check_hard_gates(job)
    if gate_result:
        return gate_result

    # Stage 2+: Multi-model decision engine
    try:
        engine = DecisionEngine()
        final_decision = engine.run(job)
        return final_decision.to_scorer_result()
    except Exception as e:
        log.error(f"DecisionEngine failed for {job.get('id')}: {e}")
        return {
            "label": "NEEDS_REVIEW",
            "score": 0,
            "fit_score": 0,
            "confidence_score": 0,
            "ambiguity_flags": ["system_error"],
            "reasoning": f"DecisionEngine error: {e}",
            "risks": [],
            "best_angles": [],
        }
```

**Step 4: Update `SYSTEM_PROMPT` in `scorer.py`** to request `matched_requirements` and `missing_requirements` fields. Find the `SYSTEM_PROMPT` string and update the JSON schema inside it:

```python
SYSTEM_PROMPT = """You are a precise job scoring assistant. Evaluate if a job posting is a strong fit for the candidate using PROFILE.md and DECISION_POLICY.yaml.

Return ONLY a valid JSON object with this EXACT schema:
{
  "proposed_label": "APPLY" | "SELECTIVE" | "SKIP" | "NEEDS_REVIEW",
  "fit_score": 0-100,
  "confidence_score": 0-100,
  "ambiguity_flags": ["title_inflation", "vague_stack", "compensation_mismatch", "remote_uncertainty"],
  "matched_requirements": ["requirement the candidate clearly meets"],
  "missing_requirements": ["requirement the candidate lacks or is uncertain about"],
  "hard_gates_triggered": [],
  "comp_fit": "1-2 sentences on compensation alignment.",
  "role_fit": "1-2 sentences on role scope fit.",
  "tech_fit": "1-2 sentences on stack/tech alignment.",
  "risks": ["Risk 1"],
  "best_angles": ["Angle 1"],
  "rationale": "2-3 sentence comprehensive summary of fit.",
  "cover_bullets": ["bullet for cover letter / outreach"]
}

Note: use 'proposed_label' (not 'label') and 'rationale' (not 'reasoning').

Confidence Score Guidance:
- 90-100: JD extremely detailed, salary clear, tech stack explicit.
- 70-89: Most info present, minor gaps.
- < 70: Major details missing (no salary, vague stack, generic JD).
"""
```

**Step 5: Run all scorer tests**

```bash
python -m pytest tests/job_engine/test_scorer.py -v
```

Expected: All PASS (or pre-existing failures that were already there — don't regress)

**Step 6: Smoke test with real data (dry run)**

```bash
python -m apps.job_engine --dry-run --limit 3
```

Expected: No crashes. Check logs for "DecisionEngine.run" entries. Confirm 3 jobs scored.

**Step 7: Commit**

```bash
git add apps/job_engine/scorer.py tests/job_engine/test_scorer.py
git commit -m "feat(scorer): wire DecisionEngine into score_job(), extract _run_builder()"
```

---

### Task 5: Smoke test end-to-end + verify audit logs

**Files:**
- No code changes — verification only

**Step 1: Run the full pipeline dry run**

```bash
python -m apps.job_engine --dry-run --limit 5
```

**Step 2: Confirm audit logs are being written**

```bash
ls -la data/audit_logs/ | head -10
```

Expected: JSON files named `decision_<job_id>_<timestamp>.json`

**Step 3: Inspect one audit log**

```bash
cat $(ls data/audit_logs/*.json | head -1) | python -m json.tool | head -40
```

Expected: JSON with `builder_raw`, `advisor_raw` (null if not escalated), `final_decision`.

**Step 4: Run a real (non-dry) limited run to confirm Notion sync still works**

```bash
python -m apps.job_engine --limit 3
```

Expected: 3 jobs scored and synced to Notion without errors.

**Step 5: Commit any fixes found during smoke test**

```bash
git add -p
git commit -m "fix: resolve smoke test issues from decision engine integration"
```

---

## Phase 1b — Eval Harness (Days 4–10)

---

### Task 6: Create the golden dataset

**Files:**
- Create: `eval/__init__.py`
- Create: `eval/golden_dataset.jsonl`
- Create: `eval/README.md`

**Step 1: Seed the golden dataset**

Pull 30–50 real job records from the database and manually label each one. Use this command to export candidates:

```bash
python - << 'EOF'
import json, sqlite3
from packages.common.config import config

conn = sqlite3.connect(config.db_path)
conn.row_factory = sqlite3.Row
rows = conn.execute("""
    SELECT id, title, company, raw, salary_max, salary_min, label as system_label
    FROM jobs
    WHERE scored_at IS NOT NULL
    ORDER BY scored_at DESC
    LIMIT 60
""").fetchall()

for row in rows:
    d = dict(row)
    # Print for review — you will manually add human_label
    print(json.dumps({k: d[k] for k in ["id", "title", "company", "salary_max", "system_label"]}, indent=2))
conn.close()
EOF
```

**Step 2: Create `eval/golden_dataset.jsonl`**

Add one JSON object per line. Each must have `human_label` set manually by you (the ground truth):

```jsonl
{"job_id": "abc123", "title": "AI Solutions Engineer", "company": "Talkdesk", "salary_max": 190000, "raw": "Full job description text...", "human_label": "APPLY", "notes": "Strong AI systems fit, good comp"}
{"job_id": "def456", "title": "Staff Software Engineer", "company": "Startup X", "salary_max": null, "raw": "Build React features...", "human_label": "SELECTIVE", "notes": "Good scope but no AI, unknown comp"}
{"job_id": "ghi789", "title": "Senior Java Architect", "company": "Bank", "salary_max": 160000, "raw": "Spring Boot, Kafka, Java...", "human_label": "SKIP", "notes": "Java-primary, hard gate"}
```

**Target:** 30–50 entries with a distribution of ~30% APPLY, ~30% SELECTIVE, ~30% SKIP, ~10% NEEDS_REVIEW.

**Step 3: Create `eval/README.md`**

```markdown
# Eval Harness

Golden dataset of manually labeled job descriptions for measuring scoring quality.

## Dataset
- `golden_dataset.jsonl` — 30-50 manually labeled jobs
- Each entry: job_id, title, company, salary_max, raw (description), human_label, notes

## Running
```bash
python eval/runner.py --mode builder-only
python eval/runner.py --mode builder+advisor
python eval/runner.py --compare
```

## Metrics
- Precision on APPLY: of system APPLY calls, what % were human-labeled APPLY?
- Recall on APPLY: of human APPLY labels, what % did the system surface?
- False positive rate: APPLY calls on human SKIP/SELECTIVE
- Escalation rate: % triggering advisor
- Cost per decision: estimated token spend
```

**Step 4: Commit**

```bash
git add eval/
git commit -m "data(eval): add golden dataset with manually labeled jobs for eval harness"
```

---

### Task 7: Build the eval runner

**Files:**
- Create: `eval/runner.py`
- Create: `eval/results/.gitkeep`

**Step 1: Write the runner**

```python
#!/usr/bin/env python
"""
eval/runner.py — Measure scoring system accuracy against the golden dataset.

Usage:
    python eval/runner.py --mode builder-only
    python eval/runner.py --mode builder+advisor
    python eval/runner.py --compare
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

EVAL_DIR = Path(__file__).parent
DATASET_PATH = EVAL_DIR / "golden_dataset.jsonl"
RESULTS_DIR = EVAL_DIR / "results"
RESULTS_DIR.mkdir(exist_ok=True)


def load_dataset() -> list[dict]:
    with open(DATASET_PATH) as f:
        return [json.loads(line) for line in f if line.strip()]


def run_builder_only(jobs: list[dict]) -> list[dict]:
    from apps.job_engine.scorer import _run_builder, _check_hard_gates
    results = []
    for job in jobs:
        gate = _check_hard_gates(job)
        if gate:
            raw = gate
        else:
            raw = _run_builder(job)
        label = raw.get("proposed_label") or raw.get("label", "NEEDS_REVIEW")
        results.append({
            "job_id": job["job_id"],
            "human_label": job["human_label"],
            "system_label": label,
            "fit_score": raw.get("fit_score") or raw.get("score", 0),
            "mode": "builder_only",
        })
    return results


def run_builder_advisor(jobs: list[dict]) -> list[dict]:
    from apps.job_engine.scorer import _check_hard_gates
    from services.decision_engine import DecisionEngine
    engine = DecisionEngine()
    results = []
    escalated_count = 0
    for job in jobs:
        gate = _check_hard_gates(job)
        if gate:
            label = gate.get("label", "SKIP")
            results.append({
                "job_id": job["job_id"],
                "human_label": job["human_label"],
                "system_label": label,
                "fit_score": 0,
                "escalated": False,
                "mode": "builder+advisor",
            })
            continue
        fd = engine.run(job)
        if fd.escalated:
            escalated_count += 1
        results.append({
            "job_id": job["job_id"],
            "human_label": job["human_label"],
            "system_label": fd.canonical_label,
            "fit_score": fd.fit_score,
            "escalated": fd.escalated,
            "advisor_label": fd.advisor_label,
            "adjudication_reason": fd.adjudication_reason,
            "mode": "builder+advisor",
        })
    print(f"Escalation rate: {escalated_count}/{len(jobs)} = {escalated_count/len(jobs):.1%}")
    return results


def compute_metrics(results: list[dict]) -> dict:
    total = len(results)
    apply_human = [r for r in results if r["human_label"] == "APPLY"]
    apply_system = [r for r in results if r["system_label"] == "APPLY"]

    tp = [r for r in apply_system if r["human_label"] == "APPLY"]
    fp = [r for r in apply_system if r["human_label"] != "APPLY"]
    fn = [r for r in apply_human if r["system_label"] != "APPLY"]

    precision = len(tp) / len(apply_system) if apply_system else 0
    recall = len(tp) / len(apply_human) if apply_human else 0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0
    fpr = len(fp) / (total - len(apply_human)) if (total - len(apply_human)) else 0

    exact_match = sum(1 for r in results if r["system_label"] == r["human_label"]) / total

    return {
        "total": total,
        "precision_apply": round(precision, 3),
        "recall_apply": round(recall, 3),
        "f1_apply": round(f1, 3),
        "false_positive_rate": round(fpr, 3),
        "exact_match_accuracy": round(exact_match, 3),
        "apply_system_count": len(apply_system),
        "apply_human_count": len(apply_human),
    }


def save_results(results: list[dict], metrics: dict, mode: str):
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = {
        "timestamp": ts,
        "mode": mode,
        "metrics": metrics,
        "results": results,
    }
    path = RESULTS_DIR / f"{mode}_{ts}.json"
    with open(path, "w") as f:
        json.dump(out, f, indent=2)
    print(f"Results saved to {path}")
    return path


def print_metrics(metrics: dict, mode: str):
    print(f"\n=== Eval Results: {mode} ===")
    print(f"  Total jobs:          {metrics['total']}")
    print(f"  Exact match:         {metrics['exact_match_accuracy']:.1%}")
    print(f"  Precision (APPLY):   {metrics['precision_apply']:.1%}")
    print(f"  Recall (APPLY):      {metrics['recall_apply']:.1%}")
    print(f"  F1 (APPLY):          {metrics['f1_apply']:.1%}")
    print(f"  False positive rate: {metrics['false_positive_rate']:.1%}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["builder-only", "builder+advisor", "compare"],
                        default="compare")
    parser.add_argument("--limit", type=int, default=None, help="Limit dataset size for testing")
    args = parser.parse_args()

    jobs = load_dataset()
    if args.limit:
        jobs = jobs[:args.limit]
    print(f"Loaded {len(jobs)} jobs from golden dataset")

    if args.mode in ("builder-only", "compare"):
        print("\nRunning builder-only mode...")
        t0 = time.time()
        b_results = run_builder_only(jobs)
        b_metrics = compute_metrics(b_results)
        print(f"Done in {time.time()-t0:.1f}s")
        print_metrics(b_metrics, "builder-only")
        save_results(b_results, b_metrics, "builder_only")

    if args.mode in ("builder+advisor", "compare"):
        print("\nRunning builder+advisor mode...")
        t0 = time.time()
        a_results = run_builder_advisor(jobs)
        a_metrics = compute_metrics(a_results)
        print(f"Done in {time.time()-t0:.1f}s")
        print_metrics(a_metrics, "builder+advisor")
        save_results(a_results, a_metrics, "builder_advisor")

    if args.mode == "compare" and "b_metrics" in dir() and "a_metrics" in dir():
        print("\n=== Comparison ===")
        for key in ["precision_apply", "recall_apply", "f1_apply", "exact_match_accuracy"]:
            b_val = b_metrics[key]
            a_val = a_metrics[key]
            delta = a_val - b_val
            arrow = "↑" if delta > 0 else ("↓" if delta < 0 else "→")
            print(f"  {key}: {b_val:.1%} → {a_val:.1%} {arrow} ({delta:+.1%})")


if __name__ == "__main__":
    main()
```

**Step 2: Run baseline (builder-only)**

```bash
python eval/runner.py --mode builder-only --limit 10
```

Expected: Prints metrics table. Check for reasonable precision (don't expect > 80% yet — baseline will likely be 60–75%).

**Step 3: Run full system (builder+advisor)**

```bash
python eval/runner.py --mode builder+advisor --limit 10
```

Note: This will make real GPT-4o calls for escalated jobs. Each call ~$0.01–0.05. Limit to 10 first.

**Step 4: Run full compare on complete dataset**

```bash
python eval/runner.py --compare
```

**Step 5: Commit results**

```bash
git add eval/runner.py eval/results/
git commit -m "feat(eval): add eval runner + baseline results for builder vs builder+advisor"
```

---

## Phase 1b — Portfolio Artifacts (Day 10)

---

### Task 8: Add ARCHITECTURE.md + Mermaid diagram to repo root

**Files:**
- Create: `ARCHITECTURE.md` (Gemini's doc, already written — paste it in)
- Update: `README.md`

**Step 1: Create `ARCHITECTURE.md` at repo root**

Paste the full ARCHITECTURE.md content from Gemini into `ARCHITECTURE.md` at the repo root. Then add this Mermaid diagram after Section 2 (System Overview):

````markdown
```mermaid
flowchart TD
    A[Job Ingestor] --> B[Stage 1: Hard Gates\ndeterministic rules]
    B -->|SKIP| Z[SKIP — no LLM cost]
    B -->|pass| C[Stage 2: Builder\nClaude Sonnet]
    C --> D{should_escalate?}
    D -->|No| E[adjudicate\nbuilder only]
    D -->|Yes\nhigh-value / low-confidence\nambiguity flags| F[Advisor\nGPT-4o]
    F --> G[adjudicate\nbuilder + advisor]
    E --> H[FinalDecision]
    G --> H
    H --> I[audit log\ndata/audit_logs/]
    H --> J[ApplyPlanner\n+ Notion Sync]

    style F fill:#f9f,stroke:#333
    style C fill:#bbf,stroke:#333
    style D fill:#ff9,stroke:#333
```
````

**Step 2: Update README.md** — add a "Evaluation Results" section with the numbers from the eval run:

```markdown
## Evaluation Results

Measured against a golden dataset of 40 manually labeled job descriptions:

| Metric | Builder Only | Builder + Advisor |
|--------|-------------|-------------------|
| Precision (APPLY) | XX% | XX% |
| Recall (APPLY) | XX% | XX% |
| F1 Score | XX% | XX% |
| Escalation Rate | — | ~15% |

> Full methodology and results in `eval/results/`.
```

(Fill in actual numbers from your eval run.)

**Step 3: Commit**

```bash
git add ARCHITECTURE.md README.md
git commit -m "docs: add ARCHITECTURE.md with Mermaid diagram + eval results to README"
```

---

## Completion Checklist

- [ ] `packages/schemas/` — 3 Pydantic models passing tests
- [ ] `services/advisor_service.py` — returns `AdvisorReview`, prompt in `prompts/`
- [ ] `services/decision_engine.py` — `run()` entry point passing tests
- [ ] `scorer.py` — calls `DecisionEngine.run()`, smoke test clean
- [ ] `data/audit_logs/` — real JSON traces being written
- [ ] `eval/golden_dataset.jsonl` — 30–50 manually labeled jobs
- [ ] `eval/runner.py` — compare mode working, results committed
- [ ] `ARCHITECTURE.md` — at repo root with Mermaid diagram
- [ ] `README.md` — eval numbers filled in
