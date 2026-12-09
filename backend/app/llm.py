"""OpenAI client: strict JSON, no temperature, one retry.

Chat Completions takes `reasoning_effort`. The reasoning guide lists `none` as
the lowest effort. `gpt-6-luna` is not one of the models that reject it.
`max_completion_tokens` is the chat-completions cap (Responses calls it
`max_output_tokens`).
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

from app.config import get_settings

logger = logging.getLogger(__name__)

# Lowest effort in the current reasoning guide. Cleared if this process sees a rejection.
_reasoning_rejected = False
_reasoning_logged = False
LOWEST_REASONING_EFFORT = "none"
_MAX_COMPLETION_TOKENS = {"route": 200, "answer": 800, "g3_judge": 300}


class LLMUnavailable(Exception):
    """The model could not be called. Callers use the non-LLM fallback."""


@dataclass(frozen=True)
class LLMResult:
    data: dict
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int
    model: str
    reasoning_effort: str | None


def reasoning_label() -> str:
    """The effort actually sent, or `omitted` after the API has rejected it."""
    return "omitted" if _reasoning_rejected else LOWEST_REASONING_EFFORT


def probe_llm() -> dict | None:
    """One structured call. None when it succeeds; otherwise the API error fields."""
    settings = get_settings()
    if not settings.openai_api_key:
        return _error_fields(None, "no API key")
    try:
        from openai import OpenAI
    except ImportError:
        return _error_fields(None, "openai package is not installed")
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    }
    client = OpenAI(api_key=settings.openai_api_key, timeout=20.0, max_retries=0)
    request = _request(settings.llm_model, "route", schema, "Return ok true.", "ping")
    try:
        response = client.chat.completions.create(**request)
    except Exception as exc:
        return _error_fields(exc)
    content = response.choices[0].message.content or ""
    if not content:
        return _error_fields(None, "empty response")
    return None


def _error_fields(exc: Exception | None, fallback: str = "") -> dict:
    body = getattr(exc, "body", None)
    error = body if isinstance(body, dict) else {}
    nested = error.get("error")
    if isinstance(nested, dict):
        error = nested
    message = error.get("message") or fallback or (type(exc).__name__ if exc else "unknown")
    return {
        "status": getattr(exc, "status_code", None),
        "type": error.get("type") or (type(exc).__name__ if exc else "LLMUnavailable"),
        "code": error.get("code"),
        "parameter": error.get("param"),
        "message": re.sub(r"sk-[A-Za-z0-9_\-]+", "[key]", str(message)),
    }


class OpenAIClient:
    """Chat completion with a JSON schema. Timeout is 20 seconds, then one retry."""

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        settings = get_settings()
        self.api_key = settings.openai_api_key if api_key is None else api_key
        self.model = model or settings.llm_model

    def complete(
        self,
        *,
        name: str,
        schema: dict,
        system: str,
        user: str,
        timeout: float = 20.0,
        attempts: int = 2,
    ) -> LLMResult:
        if not self.api_key:
            raise LLMUnavailable("no API key")
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise LLMUnavailable("openai package is not installed") from exc
        client = OpenAI(api_key=self.api_key, timeout=timeout, max_retries=0)
        last_error: Exception | None = None
        for _attempt in range(max(1, attempts)):
            started = time.perf_counter()
            request = _request(self.model, name, schema, system, user)
            try:
                response = client.chat.completions.create(**request)
            except Exception as exc:
                last_error = exc
                if _rejects_reasoning(exc):
                    _omit_reasoning()
                    continue
                if type(exc).__name__ == "RateLimitError":
                    break
                continue
            latency_ms = int((time.perf_counter() - started) * 1000)
            content = response.choices[0].message.content or ""
            usage = response.usage
            import json

            try:
                data = json.loads(content)
            except json.JSONDecodeError as exc:
                last_error = exc
                continue
            return LLMResult(
                data=data,
                prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
                latency_ms=latency_ms,
                model=self.model,
                reasoning_effort=request.get("reasoning_effort"),
            )
        raise LLMUnavailable(type(last_error).__name__ if last_error else "empty response")


def _request(model: str, name: str, schema: dict, system: str, user: str) -> dict:
    request = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_completion_tokens": _MAX_COMPLETION_TOKENS.get(name, 800),
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": name, "strict": True, "schema": schema},
        },
    }
    if not _reasoning_rejected:
        request["reasoning_effort"] = LOWEST_REASONING_EFFORT
    return request


def _rejects_reasoning(exc: Exception) -> bool:
    text = str(exc).lower()
    if "reasoning" not in text:
        return False
    return any(phrase in text for phrase in ("unsupported", "does not support", "not supported", "invalid"))


def _omit_reasoning() -> None:
    global _reasoning_rejected, _reasoning_logged
    _reasoning_rejected = True
    if _reasoning_logged:
        return
    _reasoning_logged = True
    logger.warning("reasoning_effort=%s was rejected; omitting it", LOWEST_REASONING_EFFORT)
