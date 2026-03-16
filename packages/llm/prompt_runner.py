"""
prompt_runner.py — run LLM prompts and return validated JSON dicts.

Usage:
    from packages.llm.prompt_runner import run_prompt

    result = run_prompt(
        system="You are a job scoring assistant.",
        user="Score this job: ...",
        provider="anthropic",       # or "openai"
        model="claude-haiku-4-5",   # optional override
        expect_json=True,           # validate + retry on bad JSON
    )

If expect_json=True and the model returns invalid JSON, one retry is attempted
with an explicit repair instruction. If still invalid, raises ValueError.
"""

import json
import re
import time

from packages.common.config import config
from packages.common.logger import get_logger
from packages.llm.client import get_anthropic_client, get_openai_client

log = get_logger(__name__)

DEFAULT_MAX_TOKENS = 2048


def _is_retryable(exc: Exception) -> bool:
    """Check if an exception is transient and worth retrying."""
    import anthropic
    import openai

    retryable_types = (
        anthropic.RateLimitError,
        anthropic.InternalServerError,
        anthropic.APITimeoutError,
        anthropic.APIConnectionError,
        openai.RateLimitError,
        openai.InternalServerError,
        openai.APITimeoutError,
        openai.APIConnectionError,
        ConnectionError,
        TimeoutError,
    )
    return isinstance(exc, retryable_types)


def _retry_with_backoff(fn, max_attempts: int = 3, base_delay: float = 1.0):
    """Call fn() with exponential backoff on transient errors."""
    for attempt in range(max_attempts):
        try:
            return fn()
        except Exception as e:
            if attempt == max_attempts - 1 or not _is_retryable(e):
                raise
            delay = base_delay * (2 ** attempt)  # 1s, 2s, 4s
            log.warning(
                "Retryable error (attempt %d/%d, retry in %.1fs): %s",
                attempt + 1, max_attempts, delay, e,
            )
            time.sleep(delay)


def run_prompt(
    system: str,
    user: str,
    provider: str = "anthropic",
    model: str | None = None,
    expect_json: bool = True,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict | str:
    """
    Call an LLM with system + user messages and return the response.

    Args:
        system: System prompt string
        user: User prompt string
        provider: "anthropic" (default) or "openai"
        model: Model override. Defaults to config.reasoning_model (anthropic)
               or config.extraction_model (openai)
        expect_json: If True, parse response as JSON and retry once on failure
        max_tokens: Max tokens for response

    Returns:
        dict if expect_json=True, str otherwise

    Raises:
        ValueError: If expect_json=True and JSON cannot be parsed after retry
    """
    if provider == "anthropic":
        return _run_anthropic(system, user, model, expect_json, max_tokens)
    elif provider == "openai":
        return _run_openai(system, user, model, expect_json, max_tokens)
    else:
        raise ValueError(f"Unknown provider: {provider!r}. Use 'anthropic' or 'openai'.")


def _run_anthropic(
    system: str, user: str, model: str | None, expect_json: bool, max_tokens: int
) -> dict | str:
    client = get_anthropic_client()
    model = model or config.anthropic_model

    log.debug("Anthropic call model=%s expect_json=%s tokens=%d", model, expect_json, max_tokens)

    try:
        response = _retry_with_backoff(
            lambda: client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
        )
        text = response.content[0].text
        log.debug("Anthropic response: %d chars", len(text))

        if not expect_json:
            return text

        return _parse_json_with_retry(
            text=text,
            retry_fn=lambda repair_user: _run_anthropic(
                system, repair_user, model, False, max_tokens
            ),
        )

    except Exception as e:
        log.error("Anthropic API call failed: %s", e)
        raise


def _run_openai(
    system: str, user: str, model: str | None, expect_json: bool, max_tokens: int
) -> dict | str:
    client = get_openai_client()
    model = model or config.openai_model

    log.debug("OpenAI call model=%s expect_json=%s tokens=%d", model, expect_json, max_tokens)

    try:
        response = _retry_with_backoff(
            lambda: client.chat.completions.create(
                model=model,
                max_tokens=max_tokens,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                response_format={"type": "json_object"} if expect_json else {"type": "text"},
            )
        )
        text = response.choices[0].message.content
        log.debug("OpenAI response: %d chars", len(text))

        if not expect_json:
            return text

        return _parse_json_with_retry(
            text=text,
            retry_fn=lambda repair_user: _run_openai(
                system, repair_user, model, False, max_tokens
            ),
        )

    except Exception as e:
        log.error("OpenAI API call failed: %s", e)
        raise


def _parse_json_with_retry(text: str, retry_fn) -> dict:
    """
    Try to parse text as JSON. On failure, call retry_fn with a repair prompt.
    Raises ValueError if still invalid after retry.
    """
    parsed = _try_parse_json(text)
    if parsed is not None:
        return parsed

    log.warning("Initial JSON parse failed — attempting repair pass")
    repair_prompt = (
        f"Your previous response was not valid JSON. "
        f"Return ONLY a valid JSON object, no explanation, no markdown.\n\n"
        f"Previous response:\n{text[:1000]}"
    )
    retry_text = retry_fn(repair_prompt)
    parsed = _try_parse_json(retry_text if isinstance(retry_text, str) else str(retry_text))
    if parsed is not None:
        log.info("JSON repair pass succeeded")
        return parsed

    raise ValueError(
        f"LLM returned invalid JSON after retry.\nOriginal: {text[:500]}\nRetry: {retry_text[:500] if retry_text else 'None'}"
    )


def _try_parse_json(text: str) -> dict | None:
    """Try to parse text as JSON. Returns None on failure."""
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Try extracting JSON from markdown code block
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    # Try extracting bare JSON object
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass

    return None
