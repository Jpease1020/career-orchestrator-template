"""
logger.py — structured logger that writes to stdout and audit.log.
Import get_logger() in every module. Never use print() in production code.
"""

import logging
import sys
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]
AUDIT_LOG = ROOT / "audit.log"


class AuditHandler(logging.FileHandler):
    """Appends structured log lines to audit.log."""
    def __init__(self):
        AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(AUDIT_LOG, mode="a", encoding="utf-8")
        self.setFormatter(logging.Formatter(
            "%(asctime)s\t%(levelname)s\t%(name)s\t%(message)s",
            datefmt="%Y-%m-%dT%H:%M:%SZ"
        ))


def get_logger(name: str) -> logging.Logger:
    """
    Returns a logger that writes to both stdout and audit.log.

    Usage:
        from packages.common.logger import get_logger
        log = get_logger(__name__)
        log.info("Fetched 12 emails")
        log.error("Gmail auth failed: %s", err)
    """
    logger = logging.getLogger(name)

    if logger.handlers:
        return logger  # already configured

    logger.setLevel(logging.DEBUG)

    # Stdout handler — INFO and above
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setLevel(logging.INFO)
    stdout_handler.setFormatter(logging.Formatter(
        "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        datefmt="%H:%M:%S"
    ))

    # Audit log handler — DEBUG and above (full trace)
    audit_handler = AuditHandler()
    audit_handler.setLevel(logging.DEBUG)

    logger.addHandler(stdout_handler)
    logger.addHandler(audit_handler)
    logger.propagate = False

    return logger


def log_run_start(app_name: str) -> logging.Logger:
    """Log a run separator to audit.log so each run is easy to find."""
    log = get_logger(app_name)
    log.info("=" * 60)
    log.info("RUN START  app=%s  time=%s", app_name, datetime.now(timezone.utc).isoformat())
    return log


def log_run_end(log: logging.Logger, app_name: str, success: bool = True) -> None:
    """Log run completion with status."""
    status = "SUCCESS" if success else "FAILED"
    log.info("RUN END  app=%s  status=%s", app_name, status)
    log.info("=" * 60)
