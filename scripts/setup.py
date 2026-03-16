#!/usr/bin/env python3
"""
setup.py — Interactive Setup Wizard for Career Orchestrator.

Walks users through configuring API keys, Gmail OAuth, Notion integration,
and profile files. Safe to re-run (idempotent).

Usage:
    python scripts/setup.py
"""

import getpass
import json
import os
import re
import signal
import sys
from pathlib import Path

# ── Resolve project root ─────────────────────────────────────────────────────

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / ".env"
DATA_DIR = ROOT / "data"
PROFILE_DIR = ROOT / "profile"
CREDENTIALS_PATH = DATA_DIR / "credentials.json"

# ── Color helpers (ANSI — degrades gracefully on non-color terminals) ─────────

_COLOR = hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


def _green(text: str) -> str:
    return f"\033[32m{text}\033[0m" if _COLOR else text


def _red(text: str) -> str:
    return f"\033[31m{text}\033[0m" if _COLOR else text


def _yellow(text: str) -> str:
    return f"\033[33m{text}\033[0m" if _COLOR else text


def _bold(text: str) -> str:
    return f"\033[1m{text}\033[0m" if _COLOR else text


def _ok(msg: str) -> str:
    return _green(f"  \u2713 {msg}")


def _fail(msg: str) -> str:
    return _red(f"  \u2717 {msg}")


def _warn(msg: str) -> str:
    return _yellow(f"  ! {msg}")


def _header(step: int, title: str) -> None:
    total = 5
    print(f"\n{'='*60}")
    print(_bold(f"  Step {step}/{total}: {title}"))
    print(f"{'='*60}\n")


# ── .env helpers ──────────────────────────────────────────────────────────────

def _load_env() -> dict:
    """Parse existing .env into a dict (simple key=value format)."""
    env = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, _, value = line.partition("=")
                # Strip surrounding quotes if present
                value = value.strip().strip('"').strip("'")
                env[key.strip()] = value
    return env


def _save_env(env: dict) -> None:
    """Write env dict back to .env, preserving comments from original file."""
    lines = []
    existing_keys = set()

    # Preserve original file structure (comments, blank lines) and update values
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text().splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key = stripped.split("=", 1)[0].strip()
                if key in env:
                    lines.append(f"{key}={env[key]}")
                    existing_keys.add(key)
                else:
                    lines.append(line)
            else:
                lines.append(line)

    # Append any new keys not already in the file
    for key, value in env.items():
        if key not in existing_keys:
            lines.append(f"{key}={value}")

    ENV_PATH.write_text("\n".join(lines) + "\n")


def _prompt_key(name: str, pattern: str, hint: str, env: dict) -> str:
    """Prompt for an API key. Returns the value (may be empty if user skips)."""
    current = env.get(name, "")
    if current:
        masked = current[:8] + "..." + current[-4:] if len(current) > 16 else current[:4] + "..."
        print(f"  Current {name}: {masked}")
        replace = input(f"  Replace? [y/N]: ").strip().lower()
        if replace != "y":
            print(_ok(f"{name} — keeping existing key"))
            return current

    print(f"  {hint}")
    value = getpass.getpass(f"  Enter {name}: ").strip()

    if not value:
        print(_warn(f"{name} — skipped (empty)"))
        return ""

    if not re.match(pattern, value):
        print(_warn(f"{name} — value doesn't match expected format ({pattern})"))
        confirm = input("  Save anyway? [y/N]: ").strip().lower()
        if confirm != "y":
            print(_warn(f"{name} — not saved"))
            return env.get(name, "")

    print(_ok(f"{name} — saved"))
    return value


# ── Signal handler ────────────────────────────────────────────────────────────

def _handle_sigint(sig, frame):
    print(f"\n\n{_yellow('Setup interrupted. Progress saved — safe to re-run.')}")
    sys.exit(0)


signal.signal(signal.SIGINT, _handle_sigint)


# ── Step implementations ──────────────────────────────────────────────────────

def step_api_keys() -> dict:
    """Step 1: Prompt for API keys and write to .env."""
    _header(1, "API Keys")

    env = _load_env()

    env["ANTHROPIC_API_KEY"] = _prompt_key(
        "ANTHROPIC_API_KEY",
        r"^sk-ant-",
        "Get your key at https://console.anthropic.com/settings/keys",
        env,
    )

    print()

    env["OPENAI_API_KEY"] = _prompt_key(
        "OPENAI_API_KEY",
        r"^sk-",
        "Get your key at https://platform.openai.com/api-keys",
        env,
    )

    _save_env(env)
    return env


def step_gmail(env: dict) -> dict:
    """Step 2: Gmail OAuth setup guidance."""
    _header(2, "Gmail Integration")

    print("  The job engine reads job alert emails via the Gmail API.")
    print("  You need a Google Cloud OAuth2 credential file.\n")
    print("  Steps:")
    print("    1. Go to https://console.cloud.google.com/apis/credentials")
    print("    2. Create a project (or select an existing one)")
    print("    3. Enable the Gmail API:")
    print("       https://console.cloud.google.com/apis/library/gmail.googleapis.com")
    print("    4. Create an OAuth 2.0 Client ID (Desktop app)")
    print("    5. Download the JSON file")
    print(f"    6. Save it as: {CREDENTIALS_PATH}\n")

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if CREDENTIALS_PATH.exists():
        print(_ok(f"credentials.json found at {CREDENTIALS_PATH}"))
    else:
        input("  Press Enter when you've saved credentials.json (or Enter to skip)... ")
        if CREDENTIALS_PATH.exists():
            print(_ok("credentials.json detected"))
        else:
            print(_warn(f"credentials.json not found at {CREDENTIALS_PATH}"))
            print("  You can add it later. Gmail ingestion won't work until it's configured.\n")

    # Optional: Google client ID/secret for token refresh
    if not env.get("GOOGLE_CLIENT_ID"):
        print("\n  (Optional) You can also set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET")
        print("  in .env for headless token refresh. This is optional for local use.\n")

    return env


def step_notion(env: dict) -> dict:
    """Step 3: Notion integration setup."""
    _header(3, "Notion Integration")

    print("  The job engine syncs scored jobs to a Notion database.\n")
    print("  Steps:")
    print("    1. Go to https://www.notion.so/my-integrations")
    print("    2. Create a new integration (give it a name like 'Career Orchestrator')")
    print("    3. Copy the Internal Integration Secret")
    print("    4. Create a database in Notion for your job pipeline")
    print("    5. Share the database with your integration")
    print("    6. Copy the database ID from the URL:")
    print("       https://notion.so/<workspace>/<DATABASE_ID>?v=...\n")

    # Notion API key
    current_notion = env.get("NOTION_API_KEY", "")
    if current_notion:
        masked = current_notion[:8] + "..." + current_notion[-4:]
        print(f"  Current NOTION_API_KEY: {masked}")
        replace = input("  Replace? [y/N]: ").strip().lower()
        if replace == "y":
            val = getpass.getpass("  Enter NOTION_API_KEY: ").strip()
            if val:
                env["NOTION_API_KEY"] = val
                print(_ok("NOTION_API_KEY — saved"))
            else:
                print(_warn("NOTION_API_KEY — skipped (empty)"))
        else:
            print(_ok("NOTION_API_KEY — keeping existing key"))
    else:
        val = getpass.getpass("  Enter NOTION_API_KEY (or Enter to skip): ").strip()
        if val:
            env["NOTION_API_KEY"] = val
            print(_ok("NOTION_API_KEY — saved"))
        else:
            print(_warn("NOTION_API_KEY — skipped"))

    # Notion database ID
    print()
    print("  The Notion database ID goes in config.json under")
    print('  job_engine.notion_sync.database_id')
    print()
    current_db = ""
    # Try to read from config.json
    config_path = ROOT / "config.json"
    if config_path.exists():
        try:
            cfg = json.loads(config_path.read_text())
            current_db = cfg.get("job_engine", {}).get("notion_sync", {}).get("database_id", "")
        except Exception:
            pass

    if current_db and current_db != "YOUR_DATABASE_ID_HERE":
        print(f"  Current database_id: {current_db[:12]}...")
        print(_ok("Database ID already configured in config.json"))
    else:
        db_id = input("  Enter Notion database ID (or Enter to skip): ").strip()
        if db_id:
            # Update config.json
            if config_path.exists():
                try:
                    cfg = json.loads(config_path.read_text())
                    if "job_engine" not in cfg:
                        cfg["job_engine"] = {}
                    if "notion_sync" not in cfg["job_engine"]:
                        cfg["job_engine"]["notion_sync"] = {"enabled": True}
                    cfg["job_engine"]["notion_sync"]["database_id"] = db_id
                    config_path.write_text(json.dumps(cfg, indent=2) + "\n")
                    print(_ok(f"Database ID saved to config.json"))
                except Exception as e:
                    print(_warn(f"Could not update config.json: {e}"))
                    print(f"  Manually set job_engine.notion_sync.database_id to: {db_id}")
        else:
            print(_warn("Database ID — skipped. Notion sync will be disabled."))

    _save_env(env)
    return env


def step_profile() -> None:
    """Step 4: Check profile files for template placeholders."""
    _header(4, "Profile Setup")

    print("  The scoring engine uses your profile files as context for AI evaluation.\n")

    files = {
        "PROFILE.md": "Your professional background, skills, and experience",
        "GOALS.md": "Your career goals, target roles, and priorities",
        "RESUME.md": "Your full resume in Markdown format",
        "DECISION_POLICY.md": "Scoring rules, hard gates, and preferences",
    }

    all_good = True
    for filename, description in files.items():
        filepath = PROFILE_DIR / filename
        if not filepath.exists():
            print(_fail(f"{filename} — not found"))
            print(f"    Create: {filepath}")
            print(f"    Purpose: {description}\n")
            all_good = False
            continue

        content = filepath.read_text()
        if "[Your" in content or "[TODO" in content or "REPLACE_ME" in content:
            print(_warn(f"{filename} — still contains template placeholders"))
            print(f"    Edit: {filepath}")
            print(f"    Purpose: {description}\n")
            all_good = False
        else:
            print(_ok(f"{filename} — {filepath}"))

    if all_good:
        print(f"\n  All profile files are populated.")
    else:
        print(f"\n  Edit the files above with your real information.")
        print("  The AI scorer uses these as context — generic placeholders will")
        print("  produce poor scoring results.")


def step_validation(env: dict) -> None:
    """Step 5: Print configuration summary."""
    _header(5, "Configuration Summary")

    checks = []

    # API keys
    if env.get("ANTHROPIC_API_KEY"):
        checks.append((_ok("Anthropic API key"), True))
    else:
        checks.append((_fail("Anthropic API key — not set"), False))

    if env.get("OPENAI_API_KEY"):
        checks.append((_ok("OpenAI API key"), True))
    else:
        checks.append((_fail("OpenAI API key — not set (advisor layer disabled)"), False))

    # Gmail credentials
    if CREDENTIALS_PATH.exists():
        checks.append((_ok("Gmail credentials.json"), True))
    else:
        checks.append((_fail("Gmail credentials.json — not found"), False))

    # Notion
    if env.get("NOTION_API_KEY"):
        checks.append((_ok("Notion API key"), True))
    else:
        checks.append((_warn("Notion API key — not set (Notion sync disabled)"), False))

    # Config.json
    config_path = ROOT / "config.json"
    if config_path.exists():
        checks.append((_ok("config.json"), True))
    else:
        checks.append((_fail("config.json — not found"), False))

    # Profile files
    profile_files = ["PROFILE.md", "GOALS.md", "RESUME.md", "DECISION_POLICY.md"]
    profile_ok = all((PROFILE_DIR / f).exists() for f in profile_files)
    if profile_ok:
        checks.append((_ok("Profile files (all 4 present)"), True))
    else:
        missing = [f for f in profile_files if not (PROFILE_DIR / f).exists()]
        checks.append((_fail(f"Profile files — missing: {', '.join(missing)}"), False))

    # Decision policy YAML
    policy_path = ROOT / "policies" / "decision_policy.yaml"
    if policy_path.exists():
        checks.append((_ok("Decision policy YAML"), True))
    else:
        checks.append((_warn("Decision policy YAML — not found (using defaults)"), False))

    # Requirements
    req_path = ROOT / "requirements.txt"
    if req_path.exists():
        checks.append((_ok("requirements.txt"), True))
    else:
        checks.append((_fail("requirements.txt — not found"), False))

    print("  Configuration Status:\n")
    ok_count = 0
    total = len(checks)
    for msg, passed in checks:
        print(msg)
        if passed:
            ok_count += 1

    print(f"\n  {ok_count}/{total} checks passed.\n")

    if ok_count == total:
        print(_green("  Setup complete! You're ready to run the job engine.\n"))
    else:
        print("  Fix the items above, then re-run this wizard:\n")
        print("    python scripts/setup.py\n")

    print("  Next steps:")
    print(f"    1. Install dependencies:  pip install -r requirements.txt")
    print(f"    2. (Optional) Install JobSpy:  pip install git+https://github.com/speedyapply/JobSpy")
    print(f"    3. Test your setup:  python -m apps.job_engine --dry-run --limit 5")
    print(f"    4. Full run:  python -m apps.job_engine")
    print()


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    print()
    print(_bold("  Career Orchestrator — Setup Wizard"))
    print(f"  Project root: {ROOT}")
    print()

    # Ensure data/ directory exists
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    env = step_api_keys()
    env = step_gmail(env)
    env = step_notion(env)
    step_profile()
    step_validation(env)


if __name__ == "__main__":
    main()
