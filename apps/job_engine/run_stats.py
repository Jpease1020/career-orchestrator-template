"""
run_stats.py — Accumulates per-run diagnostics for the job engine.

Populated by ingestor.py (source counts), scorer.py (gate firings),
and __main__.py (totals). Passed to reporter.py to render the
diagnostics section at the bottom of each job report.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone

from packages.common.config import config


@dataclass
class RunStats:
    sources: list[dict] = field(default_factory=list)
    # Each: {"source": "jobspy", "query": "AI engineer", "sites": "linkedin, indeed", "count": 35, "warning": ""}

    gates: dict[str, list[str]] = field(default_factory=dict)
    # {"comp_too_low": ["Bonterra: Senior Product Security Engineer", ...]}

    total_ingested: int = 0
    deduped_count: int = 0
    new_count: int = 0
    scored_count: int = 0
    limited: bool = False
    limit_value: int = 0
    label_counts: dict[str, int] = field(default_factory=lambda: {"APPLY": 0, "SELECTIVE": 0, "SKIP": 0, "NEEDS_REVIEW": 0})
    run_at: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))

    def add_source(
        self,
        source: str,
        query: str,
        sites: str,
        count: int,
        warning: str = "",
    ) -> None:
        self.sources.append({
            "source": source,
            "query": query,
            "sites": sites,
            "count": count,
            "warning": warning,
        })

    def record_gate(self, gate: str, company: str, title: str) -> None:
        """Record a hard-gate firing. Normalizes comp gate variants to a single key."""
        # comp_too_low_max_130000 → comp_too_low
        base = gate.split("_max_")[0].split("_min_")[0]
        entry = f"{company or '?'}: {title or '?'}"[:60]
        if base not in self.gates:
            self.gates[base] = []
        self.gates[base].append(entry)

    @property
    def total_gate_filtered(self) -> int:
        return sum(len(v) for v in self.gates.values())

    @property
    def salary_floor(self) -> int:
        from apps.job_engine.scorer import SALARY_HARD_FLOOR
        return SALARY_HARD_FLOOR

    @property
    def provider_label(self) -> str:
        return f"{config.llm_provider} / {config.reasoning_model}"
