"""R9B opt-in isolated VLM budget; no I/O, tokenizer, or admission authority.

The receipt reader is a trusted, in-process, non-generating/cache-only boundary.
The current ModelOps text /token-count cannot produce these receipts. A future
approved runner must independently prove multimodal rendering parity and bind
its existing shared-GPU admission to guarded_dispatch (not a second sender).
No configured receipt/guard means HOLD, not a legacy unbounded call.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
import threading
from dataclasses import dataclass
from typing import Callable

from app.ai.providers.errors import (
    AIProviderError, AIResponseTruncatedError, AIResponseValidationError,
)

MAX_VLM_CALLS = 5
MAX_EVIDENCE_AGE_SECONDS = 10
MAX_GUARD_HANDOFF_SECONDS = 45
MIN_OUTPUT_RESERVE = 2048


class VLMBudgetHold(AIProviderError):
    """Fixed diagnostic code; never includes receipt, input or response data."""

    def __init__(self, code):
        self.safe_code = code if type(code) is str and code in _HOLD_CODES else "VLM_BUDGET_UNVERIFIED"
        super().__init__(self.safe_code)


_HOLD_CODES = frozenset({
    "VLM_BUDGET_CLOSED",
    "VLM_BUDGET_SCOPE",
    "VLM_CALL_LIMIT",
    "VLM_CAPABILITY_UNVERIFIED",
    "VLM_DUPLICATE_DISPATCH",
    "VLM_DUPLICATE_REQUEST",
    "VLM_GUARDED_DISPATCH_FAILED",
    "VLM_GRANT_EXPIRED",
    "VLM_GUARDED_DISPATCH_UNAVAILABLE",
    "VLM_GUARD_HANDOFF_UNVERIFIED",
    "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE",
    "VLM_OUTPUT_BUDGET_INSUFFICIENT",
    "VLM_REQUEST_DRIFT",
    "VLM_REQUEST_OR_BUDGET_DRIFT",
    "VLM_REQUEST_SHAPE",
    "VLM_RESPONSE_EMPTY",
    "VLM_RESPONSE_FINISH",
    "VLM_RESPONSE_MODEL",
    "VLM_RESPONSE_SHAPE",
    "VLM_RESPONSE_USAGE",
    "VLM_ROUTE_DRIFT",
    "VLM_RUNTIME_GENERATION_UNVERIFIED",
    "VLM_BATCH_CALL_LIMIT",
    "VLM_MM_CAPABILITY_HOLD",
    "VLM_MM_RESPONSE_INVALID",
    "VLM_MM_HTTP_FAILED",
    "VLM_MM_REQUEST_LIMIT",
    "VLM_TOKEN_BREAKDOWN",
})


def _need(condition: bool, code: str) -> None:
    if not condition:
        raise VLMBudgetHold(code)


def _int(value, minimum=1, maximum=2**31 - 1):
    return type(value) is int and minimum <= value <= maximum


@dataclass(frozen=True)
class VLMRoute:
    model: str
    deployment_id: str
    route_id: str
    routing_version: int
    context_window: int
    # Separate output cap, only if verified by both sources. None means unknown,
    # not evidence of unlimited runtime output.
    max_output_tokens: int | None = None


@dataclass(frozen=True)
class VLMCapability:
    route: VLMRoute
    observed_at: float  # runner monotonic clock, NOT timestamp of cache retrieval
    source: str
    status: str = "VERIFIED"
    # Runtime generation is joined by the trusted reader, not inferred from
    # a Gateway context_window alone. Same route can survive a model restart.
    container_id: str | None = None


@dataclass(frozen=True)
class VLMMeasurement:
    route: VLMRoute
    request_sha256: str
    prompt_tokens: int
    observed_at: float
    source: str
    container_id: str
    # Exact processor/template total. Breakdown optional, never estimated.
    breakdown: tuple[int, int, int] | None = None


@dataclass(frozen=True)
class VLMEvidence:
    gateway: VLMCapability
    runtime: VLMCapability
    measurement: VLMMeasurement


@dataclass(frozen=True)
class VLMPlan:
    route: VLMRoute
    container_id: str
    request_sha256: str
    prompt_tokens: int
    max_tokens: int
    safety_margin: int
    required_output: int


def _digest(payload: dict) -> str:
    try:
        return hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")).hexdigest()
    except (TypeError, ValueError, UnicodeError):
        raise VLMBudgetHold("VLM_REQUEST_SHAPE") from None


def request_fingerprint(payload: dict) -> str:
    """Bind exact image bytes (data URL), text, template inputs and model.

    Only the current VLM provider request shape is supported. No silent removal
    of rendering-sensitive arguments, resizing, or text-only tokenization.
    """
    _need(type(payload) is dict and set(payload) == {"model", "messages", "temperature"}
          and payload["model"] == "qwen25-vl" and type(payload["temperature"]) is int
          and payload["temperature"] == 0, "VLM_REQUEST_SHAPE")
    messages = payload["messages"]
    _need(type(messages) is list and len(messages) == 2, "VLM_REQUEST_SHAPE")
    system, user = messages
    _need(type(system) is dict and set(system) == {"role", "content"}
          and system["role"] == "system" and type(system["content"]) is str
          and bool(system["content"].strip()) and type(user) is dict
          and set(user) == {"role", "content"} and user["role"] == "user", "VLM_REQUEST_SHAPE")
    parts = user["content"]
    _need(type(parts) is list and len(parts) == 2, "VLM_REQUEST_SHAPE")
    text, image = parts
    _need(type(text) is dict and set(text) == {"type", "text"} and text["type"] == "text"
          and type(text["text"]) is str and bool(text["text"].strip())
          and type(image) is dict and set(image) == {"type", "image_url"}
          and image["type"] == "image_url" and type(image["image_url"]) is dict
          and set(image["image_url"]) == {"url"}, "VLM_REQUEST_SHAPE")
    url = image["image_url"]["url"]
    _need(type(url) is str and url.startswith(("data:image/png;base64,", "data:image/jpeg;base64,"))
          and bool(url.partition(",")[2]), "VLM_REQUEST_SHAPE")
    return _digest(payload)


def _fresh(stamp, now):
    return (type(stamp) in (int, float) and type(now) in (int, float)
            and math.isfinite(stamp) and math.isfinite(now)
            and 0 <= now - stamp <= MAX_EVIDENCE_AGE_SECONDS)


def _valid_route(route):
    return (type(route) is VLMRoute and route.model == "qwen25-vl"
            and all(type(x) is str and bool(x.strip()) for x in
                    (route.deployment_id, route.route_id))
            and _int(route.routing_version, 0) and _int(route.context_window)
            and (route.max_output_tokens is None or
                 _int(route.max_output_tokens, 1, route.context_window)))


def plan_vlm_budget(payload: dict, evidence: VLMEvidence, now: float) -> VLMPlan:
    """A plan is request/route-bound and NOT permission to generate."""
    fingerprint = request_fingerprint(payload)
    _need(type(evidence) is VLMEvidence, "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE")
    gateway, runtime, count = evidence.gateway, evidence.runtime, evidence.measurement
    for cap, source in ((gateway, "GATEWAY_VERIFIED"), (runtime, "CURRENT_RUNTIME_VERIFIED")):
        _need(type(cap) is VLMCapability and cap.source == source
              and cap.status == "VERIFIED" and _valid_route(cap.route)
              and _fresh(cap.observed_at, now), "VLM_CAPABILITY_UNVERIFIED")
    _need(gateway.route == runtime.route, "VLM_ROUTE_DRIFT")
    _need(type(runtime.container_id) is str and len(runtime.container_id) == 64
          and all(c in "0123456789abcdef" for c in runtime.container_id)
          and gateway.container_id == runtime.container_id, "VLM_RUNTIME_GENERATION_UNVERIFIED")
    route = gateway.route
    _need(type(count) is VLMMeasurement and count.source == "EXACT_MULTIMODAL_RENDER"
          and type(count.route) is VLMRoute and count.route == route
          and count.container_id == runtime.container_id
          and type(count.request_sha256) is str and count.request_sha256 == fingerprint
          and _fresh(count.observed_at, now) and _int(count.prompt_tokens),
          "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE")
    if count.breakdown is not None:
        _need(type(count.breakdown) is tuple and len(count.breakdown) == 3
              and _int(count.breakdown[0], 0) and _int(count.breakdown[1])
              and _int(count.breakdown[2], 0)
              and sum(count.breakdown) == count.prompt_tokens, "VLM_TOKEN_BREAKDOWN")
    window = route.context_window
    # Conservative policy, not a claim about semantic output length.
    # Preserve at least half the context for transcription and 10% headroom.
    safety = max(256, (window + 9) // 10)
    required = max(MIN_OUTPUT_RESERVE, (window + 1) // 2, count.prompt_tokens)
    available = window - count.prompt_tokens - safety
    if route.max_output_tokens is not None:
        available = min(available, route.max_output_tokens)
    _need(available >= required, "VLM_OUTPUT_BUDGET_INSUFFICIENT")
    return VLMPlan(route, runtime.container_id, fingerprint, count.prompt_tokens, available, safety, required)


def plan_vlm_batch(payloads: tuple, evidence: tuple, now: float, *, already_attempted=0) -> tuple[VLMPlan, ...]:
    """Optional preflight for an entire proposed page/band set, with no sends.

    Reject over-cap candidate plans before any generation; no new band/crop
    policy or semantic coverage assertion. Each unchanged image needs its own
    exact measurement. Per-call revalidation remains mandatory.
    """
    _need(type(payloads) is tuple and type(evidence) is tuple
          and len(payloads) == len(evidence) and _int(already_attempted, 0, MAX_VLM_CALLS)
          and 1 <= len(payloads) <= MAX_VLM_CALLS - already_attempted, "VLM_BATCH_CALL_LIMIT")
    plans = tuple(plan_vlm_budget(payload, receipt, now)
                  for payload, receipt in zip(payloads, evidence))
    _need(len({(p.route, p.container_id) for p in plans}) == 1, "VLM_ROUTE_DRIFT")
    _need(len({p.request_sha256 for p in plans}) == len(plans), "VLM_DUPLICATE_REQUEST")
    return plans


def check_vlm_completion(data: dict, plan: VLMPlan) -> None:
    """Transport/shape/usage completeness; not semantic transcription proof."""
    def require(condition, code):
        if not condition:
            raise AIResponseValidationError(code)

    require(type(data) is dict and data.get("model") == plan.route.model, "VLM_RESPONSE_MODEL")
    choices = data.get("choices")
    require(type(choices) is list and len(choices) == 1 and type(choices[0]) is dict,
            "VLM_RESPONSE_SHAPE")
    choice = choices[0]
    if choice.get("finish_reason") == "length":
        raise AIResponseTruncatedError()
    require(choice.get("finish_reason") == "stop", "VLM_RESPONSE_FINISH")
    message = choice.get("message")
    require(type(message) is dict and message.get("role") == "assistant"
            and not any(message.get(key) for key in ("tool_calls", "function_call", "refusal")),
            "VLM_RESPONSE_SHAPE")
    content = message.get("content")
    require(type(content) is str and bool(content.strip()), "VLM_RESPONSE_EMPTY")
    usage = data.get("usage")
    require(type(usage) is dict and _int(usage.get("prompt_tokens"))
            and usage["prompt_tokens"] == plan.prompt_tokens
            and _int(usage.get("completion_tokens"), 1, plan.max_tokens)
            and _int(usage.get("total_tokens"))
            and usage["total_tokens"] == usage["prompt_tokens"] + usage["completion_tokens"]
            and usage["total_tokens"] + plan.safety_margin <= plan.route.context_window,
            "VLM_RESPONSE_USAGE")


class VLMBudgetSession:
    """One explicitly opted-in isolated trace. No default network transport.

    guarded_dispatch(request, checked_send) is the already-approved common GPU
    guard handoff. It must invoke checked_send(grant_deadline) exactly once
    *after* the final admission grant, with the original monotonic deadline.
    It returns the same response. checked_send revalidates the
    exact request and fresh receipts immediately before the underlying send.
    The reader must not perform I/O or wait; no budget or guard reset is allowed.
    """

    def __init__(self, *, receipt_reader: Callable | None = None,
                 guarded_dispatch: Callable | None = None, clock=time.monotonic):
        self._reader = receipt_reader
        self._guard = guarded_dispatch
        self._clock = clock
        self._attempts = 0
        self._seen = set()
        self._route = None
        self._plan = None
        self._sent = False
        self._closed = False
        self._lock = threading.RLock()

    @property
    def attempts(self):
        return self._attempts

    @property
    def closed(self):
        return self._closed

    @property
    def completed_attempt(self):
        return not self._closed and self._plan is None and not self._sent and self._attempts > 0

    def close(self):
        with self._lock:
            self._closed = True

    def _review(self, payload):
        _need(callable(self._reader), "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE")
        fingerprint = request_fingerprint(payload)
        try:
            evidence = self._reader(fingerprint)
        except Exception:
            raise VLMBudgetHold("VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE") from None
        return plan_vlm_budget(payload, evidence, self._clock())

    def prepare(self, payload):
        with self._lock:
            return self._prepare(payload)

    def _prepare(self, payload):
        _need(not self._closed and self._plan is None, "VLM_BUDGET_CLOSED")
        try:
            _need(self._attempts < MAX_VLM_CALLS, "VLM_CALL_LIMIT")
            self._attempts += 1
            plan = self._review(payload)
            _need(callable(self._guard), "VLM_GUARDED_DISPATCH_UNAVAILABLE")
            _need(self._route is None or self._route == (plan.route, plan.container_id), "VLM_ROUTE_DRIFT")
            _need(plan.request_sha256 not in self._seen, "VLM_DUPLICATE_REQUEST")
            self._route = (plan.route, plan.container_id)
            self._seen.add(plan.request_sha256)
            self._plan, self._sent = plan, False
            return plan
        except Exception:
            self.close()
            raise

    def dispatch(self, request, send):
        try:
            _need(not self._closed and self._plan is not None and not self._sent,
                  "VLM_BUDGET_CLOSED")
            plan = self._plan
            before = (request.method, str(request.url), tuple(request.headers.raw), request.content)
            result = None

            def checked_send(grant_deadline):
                nonlocal result
                try:
                    with self._lock:
                        _need(not self._closed and not self._sent, "VLM_DUPLICATE_DISPATCH")
                        now = self._clock()
                        _need(type(grant_deadline) in (int, float) and math.isfinite(grant_deadline)
                              and type(now) in (int, float) and math.isfinite(now)
                              and now < grant_deadline <= now + MAX_GUARD_HANDOFF_SECONDS,
                              "VLM_GRANT_EXPIRED")
                        _need(before == (request.method, str(request.url), tuple(request.headers.raw),
                                         request.content), "VLM_REQUEST_DRIFT")
                        payload = json.loads(request.content)
                        _need(type(payload) is dict and _int(payload.get("max_tokens"))
                              and payload.pop("max_tokens") == plan.max_tokens,
                              "VLM_REQUEST_DRIFT")
                        _need(self._review(payload) == plan, "VLM_REQUEST_OR_BUDGET_DRIFT")
                        self._sent = True
                        # Do not let R9B's local recheck extend the existing
                        # shared GPU grant. Check again at the send boundary.
                        _need(now <= self._clock() < grant_deadline, "VLM_GRANT_EXPIRED")
                        result = send()
                        return result
                except Exception:
                    self.close()
                    raise

            response = self._guard(request, checked_send)
            _need(self._sent and not self._closed and result is not None and response is result,
                  "VLM_GUARD_HANDOFF_UNVERIFIED")
            return response
        except Exception as exc:
            self.close()
            if isinstance(exc, VLMBudgetHold):
                raise
            raise VLMBudgetHold("VLM_GUARDED_DISPATCH_FAILED") from None

    def complete(self, data):
        with self._lock:
            return self._complete(data)

    def _complete(self, data):
        try:
            _need(not self._closed and self._sent and self._plan is not None,
                  "VLM_GUARD_HANDOFF_UNVERIFIED")
            check_vlm_completion(data, self._plan)
            self._plan, self._sent = None, False
        except Exception:
            self.close()
            raise
