"""
client.py — returns configured LLM client (Anthropic or OpenAI).

Usage:
    from packages.llm.client import get_anthropic_client, get_openai_client

    client = get_anthropic_client()   # for Claude Haiku (scoring, planning)
    client = get_openai_client()      # for GPT-4o-mini (bulk extraction)
"""

import anthropic
import openai

from packages.common.config import config
from packages.common.logger import get_logger

log = get_logger(__name__)


def get_anthropic_client() -> anthropic.Anthropic:
    """Return configured Anthropic client. Raises if key missing."""
    if not config.anthropic_api_key:
        raise EnvironmentError(
            "ANTHROPIC_API_KEY not set. Get a key from console.anthropic.com"
        )
    return anthropic.Anthropic(api_key=config.anthropic_api_key)


def get_openai_client() -> openai.OpenAI:
    """Return configured OpenAI client. Raises if key missing."""
    if not config.openai_api_key:
        raise EnvironmentError(
            "OPENAI_API_KEY not set. Get a key from platform.openai.com"
        )
    return openai.OpenAI(api_key=config.openai_api_key)
