"""
config.py — loads config.json and .env into a single Config object.
Every other module imports from here. Never import os.environ directly elsewhere.
"""

import json
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

# Repo root is 2 levels up from this file (packages/common/config.py)
ROOT = Path(__file__).resolve().parents[2]

load_dotenv(ROOT / ".env", override=True)


def _require(key: str) -> str:
    val = os.getenv(key)
    if not val:
        raise EnvironmentError(f"Missing required env var: {key}")
    return val


def _load_json() -> dict:
    path = ROOT / "config.json"
    if not path.exists():
        raise FileNotFoundError(f"config.json not found at {path}")
    with open(path) as f:
        return json.load(f)


def _load_policy_yaml() -> dict:
    """Load decision policy YAML — single source of truth for scoring thresholds."""
    path = ROOT / "policies" / "decision_policy.yaml"
    if not path.exists():
        return {
            "global_thresholds": {
                "salary_floor": 120000,
                "apply_score": 80,
                "selective_score": 50,
                "skip_score": 40,
            }
        }
    with open(path) as f:
        return yaml.safe_load(f) or {}


_cfg = _load_json()


class Config:
    # Paths
    root: Path = ROOT
    profile_dir: Path = ROOT / "profile"
    data_dir: Path = ROOT / "data"

    # LLM
    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    llm_provider: str = os.getenv("LLM_PROVIDER", "anthropic")  # "anthropic" or "openai"
    extraction_model: str = os.getenv("EXTRACTION_MODEL", "gpt-4o-mini")
    default_model: str = os.getenv("DEFAULT_LLM_MODEL", "gpt-4o-mini")
    reasoning_model: str = os.getenv("REASONING_LLM_MODEL", "gpt-4o-mini")
    # Provider-specific model defaults (used by prompt_runner when no model is passed)
    anthropic_model: str = os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    # Google
    google_client_id: str = os.getenv("GOOGLE_CLIENT_ID", "")
    google_client_secret: str = os.getenv("GOOGLE_CLIENT_SECRET", "")
    google_token_path: Path = ROOT / os.getenv("GOOGLE_TOKEN_PATH", "data/google_token.json")
    google_credentials_path: Path = ROOT / "data" / "credentials.json"

    # Notion
    notion_api_key: str = os.getenv("NOTION_API_KEY", "")
    notion_personal_tasks_db: str = os.getenv("NOTION_PERSONAL_TASKS_DB", "")
    notion_family_tasks_db: str = os.getenv("NOTION_FAMILY_TASKS_DB", "")
    notion_morning_routine_page: str = os.getenv("NOTION_MORNING_ROUTINE_PAGE", "")

    @property
    def notion_sync_enabled(self) -> bool:
        return bool(self.job_engine.get("notion_sync", {}).get("enabled", False))

    @property
    def notion_jobs_database_id(self) -> str:
        return (
            self.job_engine.get("notion_sync", {}).get("database_id", "")
            or os.getenv("NOTION_JOBS_DB", "")
        )

    # Feature flags
    jobspy_enabled: bool = os.getenv("JOBSPY_ENABLED", "false").lower() == "true"

    # App-specific config (from config.json)
    daily_planner: dict = _cfg.get("daily_planner", {})
    job_engine: dict = _cfg.get("job_engine", {})
    gig_engine: dict = _cfg.get("gig_engine", {})
    tracker: dict = _cfg.get("tracker", {})
    policy: dict = _load_policy_yaml()
    learning: dict = _cfg.get("learning", {})

    @property
    def tracker_enabled(self) -> bool:
        return bool(self.tracker.get("enabled", False))

    @property
    def tracker_lookback_hours(self) -> int:
        return int(self.tracker.get("lookback_hours", 48))

    @property
    def tracker_confidence_threshold(self) -> int:
        return int(self.tracker.get("confidence_threshold", 85))

    @property
    def tracker_stale_applied_days(self) -> int:
        return int(self.tracker.get("stale_applied_days", 7))

    @property
    def tracker_stale_new_days(self) -> int:
        return int(self.tracker.get("stale_new_days", 3))

    @property
    def tracker_stale_active_days(self) -> int:
        return int(self.tracker.get("stale_active_days", 5))

    @property
    def tracker_digest_to_email(self) -> str:
        return self.tracker.get("digest_to_email", "")

    @property
    def tracker_digest_enabled(self) -> bool:
        return bool(self.tracker.get("digest_enabled", True))

    @property
    def learning_digest_enabled(self) -> bool:
        return bool(self.learning.get("digest_enabled", True))

    @property
    def learning_digest_to_email(self) -> str:
        return self.learning.get("digest_to_email", self.tracker_digest_to_email)

    # Logging
    log_level: str = os.getenv("LOG_LEVEL", "INFO")


config = Config()


def load_profile() -> str:
    """Read PROFILE.md and return contents as string."""
    path = config.profile_dir / "PROFILE.md"
    if not path.exists():
        return "[PROFILE.md not found — fill in profile/PROFILE.md]"
    return path.read_text()


def load_decision_policy() -> str:
    """Read DECISION_POLICY.md and return contents as string."""
    path = config.profile_dir / "DECISION_POLICY.md"
    if not path.exists():
        return "[DECISION_POLICY.md not found — fill in profile/DECISION_POLICY.md]"
    return path.read_text()


def load_goals() -> str:
    """Read GOALS.md and return contents as string."""
    path = config.profile_dir / "GOALS.md"
    if not path.exists():
        return "[GOALS.md not found — fill in profile/GOALS.md]"
    return path.read_text()
