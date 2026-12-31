"""VLM provider protocol and OpenAI-compatible implementation."""

from __future__ import annotations

import base64
from typing import Protocol

from app.ai.prompts.vlm_transcribe_v1 import (
    VLM_TRANSCRIBE_SYSTEM,
    VLM_TRANSCRIBE_USER,
)
from app.ai.providers.errors import AIProviderError, AIResponseValidationError
from app.ai.providers.isolated_trace import (
    active_vlm_budget, isolated_completion_active, record_vlm_plan,
)
from app.ai.providers.vlm_budget import VLMBudgetHold
from app.ai.providers.openai_compat import (
    extract_message_content,
    post_chat_completions,
)
from app.core.config import Settings, get_settings


class VLMProvider(Protocol):
    def transcribe_image(
        self,
        *,
        image_bytes: bytes,
        mime_type: str = "image/png",
        log_context: dict | None = None,
        user_prompt: str | None = None,
    ) -> str: ...


def build_vlm_chat_payload(
    settings: Settings, *, image_bytes: bytes, mime_type: str = "image/png",
    user_prompt: str | None = None,
) -> dict:
    """One exact pre-budget request for measurement and generation."""
    if not image_bytes:
        raise AIProviderError("empty image for VLM")
    b64 = base64.b64encode(image_bytes).decode("ascii")
    return {
        "model": settings.vlm_model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": VLM_TRANSCRIBE_SYSTEM},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_prompt or VLM_TRANSCRIBE_USER},
                    {"type": "image_url", "image_url": {
                        "url": f"data:{mime_type};base64,{b64}"}},
                ],
            },
        ],
    }


class OpenAICompatibleVLMProvider:
    """Vision chat completions used only for visible-text transcription."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def transcribe_image(
        self,
        *,
        image_bytes: bytes,
        mime_type: str = "image/png",
        log_context: dict | None = None,
        user_prompt: str | None = None,
    ) -> str:
        payload = build_vlm_chat_payload(
            self.settings, image_bytes=image_bytes, mime_type=mime_type,
            user_prompt=user_prompt,
        )
        timeout = float(self.settings.ai_request_timeout_seconds)
        ctx = {
            **(log_context or {}),
            "provider": "vlm",
            "image_bytes": len(image_bytes),
        }
        budget = active_vlm_budget()
        if budget is not None:
            if self.settings.app_env != "test" or self.settings.embedding_enabled is not False:
                raise VLMBudgetHold("VLM_BUDGET_SCOPE")
            plan = budget.prepare(payload)
            record_vlm_plan(plan)
            payload["max_tokens"] = plan.max_tokens
            # No user text, IDs, images, response bodies or request digests in R9B logs.
            ctx = {"provider": "vlm", "image_bytes": len(image_bytes),
                   "prompt_tokens": plan.prompt_tokens, "max_tokens": plan.max_tokens,
                   "safety_margin": plan.safety_margin}
        data = post_chat_completions(
            base_url=self.settings.vlm_base_url,
            api_key=self.settings.vlm_api_key,
            payload=payload,
            timeout_seconds=timeout,
            log_context=ctx,
        )
        text = extract_message_content(data).strip()
        if isolated_completion_active("vlm") and not text:
            raise AIResponseValidationError("ISOLATED_VLM_EMPTY")
        return text


class FakeVLMProvider:
    """Deterministic VLM for tests."""

    def __init__(self, text: str = "홍길동\nABC테크\n010-1234-5678", *, fail: bool = False) -> None:
        self.text = text
        self.fail = fail
        self.calls = 0

    def transcribe_image(
        self,
        *,
        image_bytes: bytes,
        mime_type: str = "image/png",
        log_context: dict | None = None,
        user_prompt: str | None = None,
    ) -> str:
        self.calls += 1
        _ = (image_bytes, mime_type, log_context, user_prompt)
        if self.fail:
            raise AIProviderError("injected VLM failure")
        return self.text
