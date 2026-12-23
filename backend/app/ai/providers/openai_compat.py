"""Shared OpenAI-compatible HTTP helpers."""

from __future__ import annotations

import logging
import os
import time
from typing import Any
from urllib.parse import urlparse, urlsplit

import httpx

from app.ai.providers.errors import AIProviderError
from app.ai.providers.isolated_trace import (
    active_vlm_budget, capture_completion, validate_captured_completion,
)
from app.ai.providers.vlm_budget import VLMBudgetHold

logger = logging.getLogger(__name__)


_GATEWAY_HOST = "modelops-gateway.openlink.kr"


def _is_gateway_origin(url: str) -> bool:
    """Match the configured HTTPS Gateway without ambiguous URL syntax."""
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname == _GATEWAY_HOST
            and parsed.netloc in {_GATEWAY_HOST, f"{_GATEWAY_HOST}:443"}
            and not parsed.query
            and not parsed.fragment
            and not any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in url)
        )
    except ValueError:
        return False


def _json_headers(
    api_key: str, *, base_url: str, request_url: str
) -> dict[str, str]:
    """Keep provider auth independent and send ModelOps secrets only to its origin."""
    headers = {"Content-Type": "application/json"}
    key = (api_key or "").strip()
    if key == "change-me":
        key = ""
    gateway_key = os.getenv("MODELOPS_API_KEY", "").strip()
    trusted = _is_gateway_origin(base_url) and _is_gateway_origin(request_url)

    if gateway_key:
        if trusted:
            if gateway_key == "change-me" or not all(
                33 <= ord(c) <= 126 for c in gateway_key
            ):
                raise AIProviderError("Invalid ModelOps Gateway credential format")
            if key and key != gateway_key:
                raise AIProviderError("Conflicting AI credentials for ModelOps Gateway")
            key = gateway_key
        elif key == gateway_key:
            raise AIProviderError("ModelOps Gateway credential cannot be used at this origin")

    if key:
        headers["Authorization"] = f"Bearer {key}"
    if trusted:
        client_key = os.getenv("MODELOPS_CLIENT_KEY", "").strip()
        if client_key:
            headers["X-AI-Client"] = client_key
    return headers


def normalize_chat_completions_url(base_url: str) -> str:
    """Normalize provider base URL to ``.../v1/chat/completions``."""
    raw = (base_url or "").strip().rstrip("/")
    if not raw:
        raise AIProviderError("AI base URL이 비어 있습니다.")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise AIProviderError("AI base URL scheme이 올바르지 않습니다.")
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        return raw
    if path.endswith("/v1"):
        return f"{raw}/chat/completions"
    # Treat bare host or custom prefix as needing /v1/chat/completions.
    return f"{raw}/v1/chat/completions"


def completion_response_meta(
    data: dict[str, Any], *, fallback_model: Any = None
) -> dict[str, Any]:
    """Extract safe completion diagnostics (never content / tool_calls / body)."""
    finish_reason: Any = None
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            finish_reason = first.get("finish_reason")

    prompt_tokens: Any = None
    completion_tokens: Any = None
    total_tokens: Any = None
    usage = data.get("usage")
    if isinstance(usage, dict):
        prompt_tokens = usage.get("prompt_tokens")
        completion_tokens = usage.get("completion_tokens")
        total_tokens = usage.get("total_tokens")

    model = data.get("model")
    if model is None:
        model = fallback_model

    return {
        "model": model,
        "finish_reason": finish_reason,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def post_chat_completions(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    timeout_seconds: float,
    log_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """POST chat completions. Never logs API keys or full prompt/response bodies."""
    url = normalize_chat_completions_url(base_url)
    budget = active_vlm_budget()
    if budget is not None and not (_is_gateway_origin(base_url) and _is_gateway_origin(url)):
        raise VLMBudgetHold("VLM_BUDGET_SCOPE")
    headers = _json_headers(api_key, base_url=base_url, request_url=url)
    ctx = dict(log_context or {}) if budget is None else {"provider": "vlm"}
    started = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=False) as client:
            if budget is None:
                response = client.post(url, headers=headers, json=payload)
            else:
                request = client.build_request("POST", url, headers=headers, json=payload)
                response = budget.dispatch(request, lambda: client.send(request))
    except httpx.TimeoutException:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.warning(
            "ai_request timeout model=%s elapsed_ms=%s context=%s",
            payload.get("model"),
            elapsed_ms,
            ctx,
        )
        raise AIProviderError("AI provider request timed out") from None
    except httpx.HTTPError:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.warning(
            "ai_request http_error model=%s elapsed_ms=%s context=%s",
            payload.get("model"),
            elapsed_ms,
            ctx,
        )
        raise AIProviderError("AI provider request failed") from None

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    status = response.status_code
    logger.info(
        "ai_request model=%s http_status=%s elapsed_ms=%s context=%s",
        payload.get("model"),
        status,
        elapsed_ms,
        ctx,
    )
    if not 200 <= status < 300:
        # Do not include response body (may contain sensitive prompt echoes).
        raise AIProviderError(f"AI provider HTTP {status}")

    try:
        data = response.json()
    except ValueError:
        raise AIProviderError("AI provider returned non-JSON response") from None
    if not isinstance(data, dict):
        raise AIProviderError("AI provider returned unexpected JSON shape")

    meta = completion_response_meta(data, fallback_model=payload.get("model"))
    capture_completion(meta)
    validate_captured_completion()
    if budget is not None:
        budget.complete(data)
        # Successful trace emits only validated bounded numeric metadata.
        return data
    logger.info(
        "ai_completion_meta model=%s finish_reason=%s prompt_tokens=%s "
        "completion_tokens=%s total_tokens=%s context=%s",
        meta["model"],
        meta["finish_reason"],
        meta["prompt_tokens"],
        meta["completion_tokens"],
        meta["total_tokens"],
        ctx,
    )
    return data


def extract_message_content(data: dict[str, Any]) -> str:
    """Extract assistant message content from an OpenAI-compatible response."""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise AIProviderError("AI provider response missing choices")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        raise AIProviderError("AI provider response missing message")
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # Some VLM runtimes return content parts.
        texts: list[str] = []
        for part in content:
            if isinstance(part, str):
                texts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                texts.append(part["text"])
        if texts:
            return "\n".join(texts)
    raise AIProviderError("AI provider response missing text content")


def normalize_embeddings_url(base_url: str) -> str:
    """Normalize provider base URL to ``.../v1/embeddings``."""
    raw = (base_url or "").strip().rstrip("/")
    if not raw:
        raise AIProviderError("embedding base URL이 비어 있습니다.")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise AIProviderError("embedding base URL scheme이 올바르지 않습니다.")
    path = parsed.path.rstrip("/")
    if path.endswith("/embeddings"):
        return raw
    if path.endswith("/v1"):
        return f"{raw}/embeddings"
    return f"{raw}/v1/embeddings"


def post_embeddings(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    timeout_seconds: float,
    log_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """POST OpenAI-compatible embeddings. Never logs API keys, input text, or vectors."""
    url = normalize_embeddings_url(base_url)
    headers = _json_headers(api_key, base_url=base_url, request_url=url)

    inputs = payload.get("input")
    if isinstance(inputs, list):
        input_count = len(inputs)
        total_chars = sum(len(x) for x in inputs if isinstance(x, str))
    elif isinstance(inputs, str):
        input_count = 1
        total_chars = len(inputs)
    else:
        input_count = 0
        total_chars = 0

    ctx = dict(log_context or {})
    started = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=False) as client:
            response = client.post(url, headers=headers, json=payload)
    except httpx.TimeoutException:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.warning(
            "embedding_request timeout model=%s input_count=%s total_chars=%s "
            "elapsed_ms=%s context=%s",
            payload.get("model"),
            input_count,
            total_chars,
            elapsed_ms,
            ctx,
        )
        raise AIProviderError("embedding provider timeout") from None
    except httpx.HTTPError:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.warning(
            "embedding_request http_error model=%s input_count=%s total_chars=%s "
            "elapsed_ms=%s context=%s",
            payload.get("model"),
            input_count,
            total_chars,
            elapsed_ms,
            ctx,
        )
        raise AIProviderError("embedding provider request failed") from None

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    status = response.status_code
    logger.info(
        "embedding_request model=%s input_count=%s total_chars=%s "
        "http_status=%s elapsed_ms=%s context=%s",
        payload.get("model"),
        input_count,
        total_chars,
        status,
        elapsed_ms,
        ctx,
    )
    if not 200 <= status < 300:
        # Never include response body (may echo request text).
        raise AIProviderError(f"embedding provider HTTP {status}")

    try:
        data = response.json()
    except ValueError:
        raise AIProviderError("embedding response invalid") from None
    if not isinstance(data, dict):
        raise AIProviderError("embedding response invalid")
    return data
