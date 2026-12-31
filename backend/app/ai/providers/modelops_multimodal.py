"""Opt-in MM-TOK-06 receipt adapter for an explicitly approved isolated runner.

No default HTTP client, runtime discovery, live runner, approval or generation.
The caller supplies the network client and an independently verified, cache-only
runtime binding. R9B reads only this adapter's local receipt, never the network.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import threading
import time
from typing import Callable
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from app.ai.providers.isolated_trace import IsolatedTrace
from app.ai.providers.model_capabilities import normalize_v1_base_url
from app.ai.providers.vlm import OpenAICompatibleVLMProvider, build_vlm_chat_payload
from app.ai.providers.openai_compat import _is_gateway_origin, _json_headers
from app.ai.providers.vlm_budget import (
    MAX_EVIDENCE_AGE_SECONDS, MAX_VLM_CALLS, VLMBudgetHold, VLMBudgetSession,
    VLMCapability, VLMEvidence, VLMMeasurement, VLMRoute,
    plan_vlm_budget, request_fingerprint,
)
from app.core.config import Settings

MODEL = "qwen25-vl"
PROFILE = "mm-render-v1"
# Initial Gateway profile's existing default; no resizing or limit override.
MAX_REQUEST_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 64 * 1024
HTTP_TIMEOUT = 5.0


def _need(ok, code="VLM_MM_RESPONSE_INVALID"):
    if not ok:
        raise VLMBudgetHold(code)


def _sha(value, *, ascii=True):
    return hashlib.sha256(_json(value, ascii=ascii)).hexdigest()


def _json(value, *, ascii=True):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=ascii, allow_nan=False).encode("utf-8")


def _hash(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def _positive(value):
    return type(value) is int and 0 < value <= 2**31 - 1


def _uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def _fresh(stamp, now):
    return (type(stamp) in (int, float) and type(now) in (int, float)
            and math.isfinite(stamp) and math.isfinite(now)
            and 0 <= now - stamp <= MAX_EVIDENCE_AGE_SECONDS)


def _timestamp(value):
    _need(type(value) is str and len(value) <= 64)
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        _need(stamp.tzinfo is not None)
        return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise VLMBudgetHold("VLM_MM_RESPONSE_INVALID") from None


def _strict_json(raw):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            _need(key not in obj)
            obj[key] = value
        return obj
    def reject(_):
        raise VLMBudgetHold("VLM_MM_RESPONSE_INVALID")
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                         parse_constant=reject)
    except (ValueError, UnicodeError, RecursionError):
        raise VLMBudgetHold("VLM_MM_RESPONSE_INVALID") from None
    _need(type(obj) is dict)
    return obj


@dataclass(frozen=True)
class VerifiedRuntimeBinding:
    """Independent runtime + reviewed contract, NOT constructed from Gateway GET.

    The approved runner verifies provenance and keeps this cache current. The
    generation must bind start/PID/restart and rendering artifacts, not just CID.
    """
    capability: VLMCapability
    runtime_generation: str
    render_identity_sha256: str
    contract_id: str

    @property
    def identity(self):
        return (self.capability.route, self.capability.container_id,
                self.runtime_generation, self.render_identity_sha256, self.contract_id)


@dataclass(frozen=True)
class _HTTPReceipt:
    data: dict
    started: float
    received: float
    started_utc: datetime
    received_utc: datetime

    def observation(self):
        """Original observation mapped conservatively onto monotonic clock."""
        stamp = _timestamp(self.data.get("observed_at"))
        reported = self.data.get("observed_age_seconds")
        _need(_fresh(0, reported), "VLM_CAPABILITY_UNVERIFIED")
        local_age = (self.received_utc - stamp).total_seconds()
        _need(_fresh(0, local_age), "VLM_CAPABILITY_UNVERIFIED")
        # Server age was sampled sometime AFTER request start; do not restamp
        # at receipt retrieval or exclude in-flight time from age.
        observed = min(self.received - local_age, self.started - reported)
        _need(_fresh(observed, self.received), "VLM_CAPABILITY_UNVERIFIED")
        return stamp, observed


def _match_identity(data, binding):
    cap = binding.capability
    route = cap.route
    _need(_positive(data.get("context_window")) and data["context_window"] == route.context_window
          and type(data.get("routing_version")) is int
          and data["routing_version"] == route.routing_version
          and data.get("deployment_id") == route.deployment_id
          and data.get("route_id") == route.route_id, "VLM_ROUTE_DRIFT")
    _need(data.get("container_id") == cap.container_id
          and data.get("runtime_generation") == binding.runtime_generation,
          "VLM_RUNTIME_GENERATION_UNVERIFIED")
    _need(data.get("render_identity_sha256") == binding.render_identity_sha256
          and data.get("contract_id") == binding.contract_id, "VLM_MM_CAPABILITY_HOLD")


class ModelOpsMultimodalSession:
    """Serial isolated premeasurement + one existing R9B budget per replay.

    Use transcribe_image() in place of trace.wrap("vlm", provider...) so a
    measurement failure latches the same trace before any generation. Never
    collect from the receipt reader or inside the existing Child.send grant.
    The separately
    authorized runner owns the supplied client and all actual admission,
    transport authorization, runtime evidence and one-shot markers.
    """

    def __init__(self, settings: Settings, *, client: httpx.Client,
                 runtime_reader: Callable[[], VerifiedRuntimeBinding | None],
                 guarded_dispatch: Callable, clock=time.monotonic,
                 utcnow=lambda: datetime.now(timezone.utc)):
        self._settings = settings
        self._client = client
        self._runtime_reader = runtime_reader
        self._clock, self._utcnow = clock, utcnow
        self._identity = None
        self._evidence = None
        self._header_pin = None
        self._seen = set()
        self._collect_lock = threading.Lock()
        self._closed = False
        _need(isinstance(client, httpx.Client) and callable(runtime_reader)
              and callable(guarded_dispatch), "VLM_BUDGET_SCOPE")
        self._base, _ = self._scope()
        self.budget = VLMBudgetSession(receipt_reader=self.read,
                                       guarded_dispatch=guarded_dispatch, clock=clock)

    def _scope(self):
        cfg = self._settings
        _need(cfg.app_env == "test" and cfg.embedding_enabled is False
              and cfg.vlm_model == MODEL and _is_gateway_origin(cfg.vlm_base_url),
              "VLM_BUDGET_SCOPE")
        base = normalize_v1_base_url(cfg.vlm_base_url)
        _need(urlsplit(base).path == "/v1" and _is_gateway_origin(base),
              "VLM_BUDGET_SCOPE")
        try:
            headers = _json_headers(cfg.vlm_api_key, base_url=base, request_url=base)
            key = headers.get("X-AI-Client")
            _need(type(key) is str and 0 < len(key) <= 512
                  and all(33 <= ord(c) <= 126 for c in key), "VLM_BUDGET_SCOPE")
            headers.update({"Accept": "application/json", "Accept-Encoding": "identity",
                            "Cache-Control": "no-cache"})
            return base, headers
        except Exception:
            raise VLMBudgetHold("VLM_BUDGET_SCOPE") from None

    def close(self):
        self._closed = True
        self._evidence = None
        self.budget.close()

    def _runtime(self):
        binding = self._runtime_reader()
        _need(type(binding) is VerifiedRuntimeBinding, "VLM_RUNTIME_GENERATION_UNVERIFIED")
        cap = binding.capability
        _need(type(cap) is VLMCapability and cap.source == "CURRENT_RUNTIME_VERIFIED"
              and cap.status == "VERIFIED" and _fresh(cap.observed_at, self._clock()),
              "VLM_CAPABILITY_UNVERIFIED")
        r = cap.route
        # MM v1 has no verified separate output cap. Do not invent one.
        _need(type(r) is VLMRoute and r.model == MODEL and _positive(r.context_window)
              and r.max_output_tokens is None and _uuid(r.deployment_id) and _uuid(r.route_id)
              and type(r.routing_version) is int and r.routing_version >= 0,
              "VLM_ROUTE_DRIFT")
        _need(_hash(cap.container_id) and _hash(binding.runtime_generation)
              and _hash(binding.render_identity_sha256)
              and type(binding.contract_id) is str and 0 < len(binding.contract_id) <= 256
              and binding.contract_id == binding.contract_id.strip(),
              "VLM_RUNTIME_GENERATION_UNVERIFIED")
        _need(self._identity is None or binding.identity == self._identity,
              "VLM_RUNTIME_GENERATION_UNVERIFIED")
        return binding

    def _request(self, method, path, headers, *, body=None):
        # Fixed paths, existing auth, no redirects or automatic fallback. The
        # client is explicitly supplied; no default real transport is created.
        _need(not self._closed and not self.budget.closed, "VLM_BUDGET_CLOSED")
        req = httpx.Request(method, self._base + path, headers=headers, content=body,
                            extensions={"timeout": httpx.Timeout(HTTP_TIMEOUT).as_dict()})
        started, started_utc = self._clock(), self._utcnow()
        try:
            response = self._client.send(req, stream=True, follow_redirects=False, auth=None)
            try:
                _need(response.status_code == 200 and not response.history
                      and response.request is req, "VLM_MM_HTTP_FAILED")
                _need(response.headers.get("content-encoding", "identity") == "identity")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    _need(len(raw) + len(chunk) <= MAX_RESPONSE_BYTES)
                    raw.extend(chunk)
                data = _strict_json(bytes(raw))
            finally:
                response.close()
        except VLMBudgetHold:
            raise
        except Exception:
            raise VLMBudgetHold("VLM_MM_HTTP_FAILED") from None
        received, received_utc = self._clock(), self._utcnow()
        _need(_fresh(started, received) and started_utc <= received_utc,
              "VLM_CAPABILITY_UNVERIFIED")
        return _HTTPReceipt(data, started, received, started_utc, received_utc)

    def transcribe_image(self, trace: IsolatedTrace, provider: OpenAICompatibleVLMProvider,
                         *, image_bytes: bytes, mime_type: str = "image/png",
                         log_context: dict | None = None, user_prompt: str | None = None):
        """Explicit isolated VLM entry point, with the existing terminal trace."""
        _need(type(trace) is IsolatedTrace and trace.vlm_budget is self.budget
              and type(provider) is OpenAICompatibleVLMProvider
              and provider.settings is self._settings, "VLM_BUDGET_SCOPE")
        with trace.call("vlm", log_context or {}):
            self.collect(build_vlm_chat_payload(
                self._settings, image_bytes=image_bytes, mime_type=mime_type,
                user_prompt=user_prompt,
            ))
            return provider.transcribe_image(image_bytes=image_bytes, mime_type=mime_type,
                                             log_context=log_context, user_prompt=user_prompt)

    def collect(self, payload: dict):
        """Explicit premeasurement primitive; normal isolated use is through transcribe_image."""
        if not self._collect_lock.acquire(False):
            self.close()
            raise VLMBudgetHold("VLM_BUDGET_CLOSED")
        try:
            return self._collect(payload)
        finally:
            self._collect_lock.release()

    def _collect(self, payload):
        try:
            _need(not self._closed and not self.budget.closed, "VLM_BUDGET_CLOSED")
            _need(self.budget.attempts == len(self._seen)
                  and (not self._seen or self.budget.completed_attempt), "VLM_BUDGET_CLOSED")
            _need(len(self._seen) < MAX_VLM_CALLS, "VLM_CALL_LIMIT")
            # Snapshot once; the R9B request fingerprint must match at send.
            snapshot = _strict_json(_json(payload, ascii=False))
            fingerprint = request_fingerprint(snapshot)
            _need(fingerprint not in self._seen, "VLM_DUPLICATE_REQUEST")
            body = _json({**snapshot, "max_observation_age_seconds": MAX_EVIDENCE_AGE_SECONDS},
                         ascii=False)
            _need(len(body) <= MAX_REQUEST_BYTES, "VLM_MM_REQUEST_LIMIT")
            base, headers = self._scope()
            _need(base == self._base, "VLM_BUDGET_SCOPE")
            header_pin = _sha(headers)
            _need(self._header_pin is None or header_pin == self._header_pin, "VLM_BUDGET_SCOPE")
            binding = self._runtime()
            self._identity, self._header_pin = binding.identity, header_pin
            self._seen.add(fingerprint)  # before possible I/O, no replay after HOLD
            self._evidence = None
            cap = self._request("GET", "/models/qwen25-vl/multimodal-capabilities"
                                "?max_observation_age_seconds=10", headers)
            d = cap.data
            _need(d.get("id") == MODEL and d.get("object") == "model.multimodal_capabilities"
                  and d.get("status") == d.get("measurement_status") == "VERIFIED"
                  and d.get("source") == d.get("context_status") == "CURRENT_CONTAINER_ARGV"
                  and d.get("evidence_reason") == "MM_EXACT_RENDER_CONTRACT_VERIFIED",
                  "VLM_MM_CAPABILITY_HOLD")
            _match_identity(d, binding)
            cap_stamp, cap_mono = cap.observation()
            _need(_fresh(cap_mono, self._clock()), "VLM_CAPABILITY_UNVERIFIED")
            self._runtime()  # cache-only refresh check before measurement
            base, current_headers = self._scope()
            _need(base == self._base and _sha(current_headers) == header_pin, "VLM_BUDGET_SCOPE")
            count = self._request("POST", "/token-count/multimodal", headers, body=body)
            d = count.data
            _need(d.get("object") == "modelops.multimodal_token_count" and d.get("status") == "VERIFIED"
                  and d.get("model") == MODEL and d.get("measurement_source") == "EXACT_MULTIMODAL_RENDER"
                  and d.get("measurement_contract_version") == PROFILE
                  and d.get("route_pinned_for_chat") is False and d.get("generation_authorized") is False
                  and "max_output_tokens" in d and d["max_output_tokens"] is None
                  and "breakdown" in d and d["breakdown"] is None
                  and d.get("rendering_fingerprint_format") == "sorted-json-ascii-v1"
                  and d.get("request_fingerprint_format") == "sorted-json-utf8-v1")
            _match_identity(d, binding)
            rendered = _sha({"model": MODEL, "messages": snapshot["messages"]})
            _need(d.get("rendering_sha256") == rendered and d.get("request_sha256") == fingerprint,
                  "VLM_REQUEST_DRIFT")
            prompt = d.get("prompt_tokens")
            _need(_positive(prompt) and prompt <= binding.capability.route.context_window)
            count_stamp, count_mono = count.observation()
            measured = _timestamp(d.get("measured_at"))
            _need(cap_stamp <= count_stamp <= measured
                  and count.started_utc <= measured <= count.received_utc,
                  "VLM_CAPABILITY_UNVERIFIED")
            _need(d.get("receipt_sha256") == _sha({
                "profile": PROFILE, "identity": binding.render_identity_sha256,
                "contract_id": binding.contract_id,
                "routing_version": binding.capability.route.routing_version,
                "rendering_sha256": rendered, "request_sha256": fingerprint,
                "prompt_tokens": prompt, "context_window": binding.capability.route.context_window,
                "observed_at": d["observed_at"], "measured_at": d["measured_at"],
            }))
            current = self._runtime()
            base, current_headers = self._scope()
            _need(base == self._base and _sha(current_headers) == header_pin, "VLM_BUDGET_SCOPE")
            evidence = VLMEvidence(
                VLMCapability(binding.capability.route, cap_mono, "GATEWAY_VERIFIED",
                              container_id=binding.capability.container_id),
                current.capability,
                VLMMeasurement(binding.capability.route, fingerprint, prompt,
                               min(cap_mono, count_mono), "EXACT_MULTIMODAL_RENDER",
                               binding.capability.container_id),
            )
            plan = plan_vlm_budget(snapshot, evidence, self._clock())
            _need(not self._closed and not self.budget.closed, "VLM_BUDGET_CLOSED")
            self._evidence = evidence
            return plan
        except Exception as exc:
            self.close()
            if isinstance(exc, VLMBudgetHold):
                raise
            raise VLMBudgetHold("VLM_MM_RESPONSE_INVALID") from None

    def read(self, fingerprint):
        """Cache only; called at R9B prepare and immediately after E3D GO."""
        try:
            _need(not self._closed and not self.budget.closed, "VLM_BUDGET_CLOSED")
            ev = self._evidence
            _need(ev is not None and ev.measurement.request_sha256 == fingerprint,
                  "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE")
            base, headers = self._scope()
            _need(base == self._base and _sha(headers) == self._header_pin, "VLM_BUDGET_SCOPE")
            current = self._runtime()
            # Never refresh old evidence on cache read; independent current
            # runtime must still match, and the original sample stays intact.
            now = self._clock()
            _need(all(_fresh(x.observed_at, now) for x in
                      (ev.gateway, ev.runtime, ev.measurement, current.capability)),
                  "VLM_CAPABILITY_UNVERIFIED")
            return ev
        except Exception:
            self.close()
            return None
