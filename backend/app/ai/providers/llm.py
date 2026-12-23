"""LLM provider protocol and OpenAI-compatible implementation."""

from __future__ import annotations

import json
import re
from typing import Protocol

from app.ai.providers.errors import (
    AIProviderError,
    AIResponseTruncatedError,
    AIResponseValidationError,
)
from app.ai.providers.isolated_trace import isolated_completion_active
from app.ai.providers.openai_compat import (
    completion_response_meta,
    extract_message_content,
    post_chat_completions,
)
from app.ai.providers.token_count import TokenCountResult, count_chat_prompt_tokens
from app.ai.schemas.identity import IdentityExtraction
from app.ai.utils.json_extract import parse_json_object
from app.core.config import Settings, get_settings


class LLMProvider(Protocol):
    def extract_identity(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        log_context: dict | None = None,
    ) -> IdentityExtraction: ...

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        log_context: dict | None = None,
        max_completion_tokens: int | None = None,
    ) -> dict: ...

    def count_prompt_tokens(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        log_context: dict | None = None,
    ) -> TokenCountResult: ...


class OpenAICompatibleLLMProvider:
    """Chat Completions LLM for identity and profile extraction."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def extract_identity(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        log_context: dict | None = None,
    ) -> IdentityExtraction:
        content = self._chat(
            system_prompt,
            user_prompt,
            log_context,
            timeout_seconds=float(self.settings.ai_request_timeout_seconds),
        )
        return _parse_identity_content(content, allow_repair=True)

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        log_context: dict | None = None,
        max_completion_tokens: int | None = None,
    ) -> dict:
        content = self._chat(
            system_prompt,
            user_prompt,
            log_context,
            timeout_seconds=float(self.settings.analysis_ai_request_timeout_seconds),
            enable_thinking=self.settings.analysis_llm_enable_thinking,
            max_completion_tokens=max_completion_tokens,
        )
        if isolated_completion_active():
            # Never salvage a nested object from an incomplete root, even
            # when a provider incorrectly reports finish_reason=stop.
            return _parse_isolated_json_dict(content)
        return _parse_json_dict(content, allow_repair=True)

    def count_prompt_tokens(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        log_context: dict | None = None,
    ) -> TokenCountResult:
        """Exact ModelOps token-count using the same thinking toggle as Chat."""
        return count_chat_prompt_tokens(
            self.settings,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            enable_thinking=self.settings.analysis_llm_enable_thinking,
            log_context=log_context,
        )

    def _chat(
        self,
        system_prompt: str,
        user_prompt: str,
        log_context: dict | None,
        *,
        timeout_seconds: float,
        enable_thinking: bool | None = None,
        max_completion_tokens: int | None = None,
    ) -> str:
        payload: dict = {
            "model": self.settings.llm_model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        # Profile-analysis toggle only: omit key entirely when unset.
        if enable_thinking is not None:
            payload["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
        if max_completion_tokens is not None:
            payload["max_completion_tokens"] = int(max_completion_tokens)
        ctx = {
            **(log_context or {}),
            "provider": "llm",
            "input_char_count": len(system_prompt) + len(user_prompt),
        }
        if max_completion_tokens is not None:
            ctx["max_completion_tokens"] = int(max_completion_tokens)
        data = post_chat_completions(
            base_url=self.settings.llm_base_url,
            api_key=self.settings.llm_api_key,
            payload=payload,
            timeout_seconds=timeout_seconds,
            log_context=ctx,
        )
        meta = completion_response_meta(data, fallback_model=payload.get("model"))
        if meta.get("finish_reason") == "length":
            # Do not parse/repair truncated content — nested objects must not
            # become a false root Candidate.
            raise AIResponseTruncatedError(
                meta={
                    "model": meta.get("model"),
                    "finish_reason": meta.get("finish_reason"),
                    "prompt_tokens": meta.get("prompt_tokens"),
                    "completion_tokens": meta.get("completion_tokens"),
                    "total_tokens": meta.get("total_tokens"),
                }
            )
        return extract_message_content(data)


def _parse_isolated_json_dict(content: str) -> dict:
    raw = content.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*([\s\S]*?)\s*```", raw, re.IGNORECASE)
    if fenced:
        raw = fenced.group(1)

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON member")
            result[key] = value
        return result

    def invalid_constant(_value):
        raise ValueError("non-JSON constant")

    try:
        obj = json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=invalid_constant)
    except (ValueError, TypeError):
        raise AIResponseValidationError("ISOLATED_JSON_ROOT_INVALID") from None
    if not isinstance(obj, dict):
        raise AIResponseValidationError("ISOLATED_JSON_ROOT_INVALID")
    return obj


def _parse_json_dict(content: str, *, allow_repair: bool) -> dict:
    try:
        obj = parse_json_object(content)
        if not isinstance(obj, dict):
            raise AIResponseValidationError("AI JSON root is not an object")
        return obj
    except (AIResponseValidationError, ValueError, TypeError) as first_exc:
        if not allow_repair:
            raise AIResponseValidationError("JSON validation failed") from first_exc
        try:
            obj = parse_json_object(content, aggressive=True)
            if not isinstance(obj, dict):
                raise AIResponseValidationError("AI JSON root is not an object")
            return obj
        except Exception as exc:
            raise AIResponseValidationError("JSON validation failed") from exc


def _parse_identity_content(
    content: str, *, allow_repair: bool
) -> IdentityExtraction:
    obj = _parse_json_dict(content, allow_repair=allow_repair)
    try:
        return IdentityExtraction.model_validate(obj)
    except Exception as exc:
        raise AIResponseValidationError("identity JSON validation failed") from exc


class FakeLLMProvider:
    """Deterministic LLM for tests — never calls the network."""

    def __init__(
        self,
        identity: IdentityExtraction | dict | None = None,
        *,
        raw_content: str | None = None,
        fail: bool = False,
        fail_validation: bool = False,
        profile_json: dict | None = None,
    ) -> None:
        if isinstance(identity, dict):
            self.identity = IdentityExtraction.model_validate(identity)
        else:
            self.identity = identity or IdentityExtraction(
                name="홍길동",
                company="ABC테크",
                phone="010-1234-5678",
                email="hong@example.com",
            )
        self.raw_content = raw_content
        self.fail = fail
        self.fail_validation = fail_validation
        self.profile_json = profile_json
        self.calls = 0
        self.last_system_prompt: str | None = None
        self.last_user_prompt: str | None = None
        self.last_max_completion_tokens: int | None = None

    def extract_identity(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        log_context: dict | None = None,
    ) -> IdentityExtraction:
        self.calls += 1
        _ = (system_prompt, user_prompt, log_context)
        if self.fail:
            raise AIProviderError("injected LLM failure")
        if self.fail_validation:
            raise AIResponseValidationError("injected validation failure")
        if self.raw_content is not None:
            return _parse_identity_content(self.raw_content, allow_repair=True)
        return self.identity.model_copy()

    def count_prompt_tokens(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        log_context: dict | None = None,
    ) -> TokenCountResult:
        from app.ai.providers.token_count import TokenCountResult as TCR

        _ = log_context
        if self.fail:
            raise AIProviderError("injected token-count failure")
        # Test double only — prompt_tokens scales with input length; window from ctor.
        prompt_tokens = max(1, (len(system_prompt) + len(user_prompt)) // 4)
        window = int(getattr(self, "fake_context_window", 100_000))
        return TCR(
            model="fake",
            prompt_tokens=prompt_tokens,
            context_window=window,
            status="VERIFIED",
            deployment_id="fake-dep",
            route_id="fake-route",
            routing_version=1,
        )

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        log_context: dict | None = None,
        max_completion_tokens: int | None = None,
    ) -> dict:
        self.calls += 1
        self.last_system_prompt = system_prompt
        self.last_user_prompt = user_prompt
        self.last_max_completion_tokens = max_completion_tokens
        _ = log_context
        if self.fail:
            raise AIProviderError("injected LLM failure")
        if self.fail_validation:
            raise AIResponseValidationError("injected validation failure")
        if self.raw_content is not None:
            return _parse_json_dict(self.raw_content, allow_repair=True)
        if self.profile_json is not None:
            return dict(self.profile_json)
        return {
            "schema_version": "profile-candidate-v1",
            "profile": {"name": self.identity.name},
            "jobs": [],
            "skills": [],
            "expertise": [],
            "employment_history": [],
            "education": [],
            "certifications": [],
            "projects": [],
            "summary": {},
            "analysis": {"overall_confidence": 0.8},
        }
