"""R9D focused cross-contract fixtures; all HTTP uses MockTransport."""
import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import sys
import time
import unittest
from unittest.mock import patch
import zlib

import httpx

from app.ai.providers.isolated_trace import IsolatedProviderStop, IsolatedTrace
from app.ai.providers.modelops_multimodal import (
    ModelOpsMultimodalSession, VerifiedRuntimeBinding, MAX_REQUEST_BYTES,
)
from app.ai.providers.vlm import OpenAICompatibleVLMProvider, build_vlm_chat_payload
from app.ai.providers.vlm_budget import VLMCapability, VLMBudgetHold, VLMRoute, request_fingerprint
from app.core.config import Settings

ORIGIN = "https://modelops-gateway.openlink.kr"
CID = "a" * 64
GEN = "b" * 64
IDENTITY = "c" * 64
PRIVATE = "합성 전사 데이터"
DEP = "19757d43-cc62-4b95-a501-23a183161f6c"
ROUTE = "77f3b644-178d-4e9a-9bed-605c8ea2e030"


def digest(data, ascii=True):
    # Independent fixture encoding matching ModelOps canonical_sha256.
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"),
                                      ensure_ascii=ascii, allow_nan=False).encode()).hexdigest()


def png(pixel=0):
    def chunk(kind, raw):
        return struct.pack(">I", len(raw)) + kind + raw + struct.pack(">I", zlib.crc32(kind + raw))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes([0, pixel]))) + chunk(b"IEND", b""))


class R9DTests(unittest.TestCase):
    def setUp(self):
        self.origin_clock = time.monotonic()
        self.wall = datetime(2026, 12, 31, 1, 0, tzinfo=timezone.utc)
        self.offset = 0.0
        self.cfg = Settings(app_env="test", embedding_enabled=False,
                            vlm_base_url=ORIGIN + "/v1", vlm_model="qwen25-vl",
                            vlm_api_key="fixture-auth")
        self.runtime = VerifiedRuntimeBinding(
            VLMCapability(VLMRoute("qwen25-vl", DEP, ROUTE, 25, 16384),
                          self.clock(), "CURRENT_RUNTIME_VERIFIED", container_id=CID),
            GEN, IDENTITY, "synthetic-reviewed-contract",
        )
        self.ordered = []
        self.requests = []
        self.chats = []
        self.events = []
        self.cap_changes = {}
        self.count_changes = {}
        self.cap_status = self.count_status = 200
        self.cap_age = self.count_age = 1.0
        self.count_delay = 0.0
        self.count_hook = lambda: None
        self.cap_hook = lambda: None
        self.guard_hook = lambda: None
        self.response_body = None
        self.prompt_count = 1886
        self.chat_reason = "stop"
        self.count_fail = False
        self.client_key = "fixture-client"
        for patcher in (patch.dict(os.environ, {"MODELOPS_API_KEY": "fixture-auth",
                                                "MODELOPS_CLIENT_KEY": self.client_key}),
                        patch.object(socket.socket, "connect", side_effect=AssertionError("NETWORK_FORBIDDEN")),
                        patch.object(socket.socket, "connect_ex", side_effect=AssertionError("NETWORK_FORBIDDEN")),
                        patch("socket.getaddrinfo", side_effect=AssertionError("NETWORK_FORBIDDEN")),
                        patch("socket.create_connection", side_effect=AssertionError("NETWORK_FORBIDDEN"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.http = httpx.Client(transport=httpx.MockTransport(self.metrology), trust_env=False)
        self.addCleanup(self.http.close)
        self.rebuild()

    def clock(self):
        return self.origin_clock + self.offset

    def utc(self):
        return self.wall + timedelta(seconds=self.offset)

    def rebuild(self, guard=None):
        self.adapter = ModelOpsMultimodalSession(
            self.cfg, client=self.http, runtime_reader=lambda: self.runtime,
            guarded_dispatch=guard or self.guard, clock=self.clock, utcnow=self.utc)
        self.trace = IsolatedTrace(lambda tag, row: self.events.append((tag, row)),
                                   vlm_budget=self.adapter.budget)
        self.provider = OpenAICompatibleVLMProvider(self.cfg)

    def payload(self, pixel=0):
        return build_vlm_chat_payload(self.cfg, image_bytes=png(pixel), user_prompt=PRIVATE)

    def base_fields(self, age):
        return dict(context_window=16384, deployment_id=DEP, route_id=ROUTE,
                    routing_version=25, container_id=CID, runtime_generation=GEN,
                    render_identity_sha256=IDENTITY, contract_id="synthetic-reviewed-contract",
                    observed_at=(self.utc() - timedelta(seconds=age)).isoformat(),
                    observed_age_seconds=age)

    def metrology(self, req):
        self.requests.append(req)
        self.assertEqual(req.url.host, "modelops-gateway.openlink.kr")
        self.assertEqual(req.headers["x-ai-client"], self.client_key)
        self.assertEqual(req.headers["authorization"], "Bearer fixture-auth")
        self.assertEqual(req.headers["accept-encoding"], "identity")
        if req.method == "GET":
            self.ordered.append("GET")
            self.assertEqual(req.url.path, "/v1/models/qwen25-vl/multimodal-capabilities")
            self.assertEqual(req.url.params.get("max_observation_age_seconds"), "10")
            self.assertEqual(req.content, b"")
            d = dict(self.base_fields(self.cap_age), id="qwen25-vl",
                     object="model.multimodal_capabilities", status="VERIFIED",
                     measurement_status="VERIFIED", source="CURRENT_CONTAINER_ARGV",
                     context_status="CURRENT_CONTAINER_ARGV",
                     evidence_reason="MM_EXACT_RENDER_CONTRACT_VERIFIED")
            d.update(self.cap_changes)
            self.cap_hook()
            return httpx.Response(self.cap_status, json=d)
        self.ordered.append("COUNT")
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.url.path, "/v1/token-count/multimodal")
        body = json.loads(req.content)
        self.assertEqual(body.pop("max_observation_age_seconds"), 10)
        self.assertEqual(set(body), {"model", "messages", "temperature"})
        self.assertLessEqual(len(req.content), MAX_REQUEST_BYTES)
        self.assertFalse("max_tokens" in body)
        if self.count_fail:
            raise httpx.ReadTimeout("secret response detail")
        # Original observation may not be re-stamped during count.
        fields = self.base_fields(self.count_age)
        self.offset += self.count_delay
        d = dict(fields, object="modelops.multimodal_token_count", status="VERIFIED",
                 model="qwen25-vl", prompt_tokens=self.prompt_count, max_output_tokens=None,
                 measurement_source="EXACT_MULTIMODAL_RENDER", measurement_contract_version="mm-render-v1",
                 rendering_sha256=digest({"model": body["model"], "messages": body["messages"]}),
                 request_sha256=digest(body, ascii=False),
                 rendering_fingerprint_format="sorted-json-ascii-v1",
                 request_fingerprint_format="sorted-json-utf8-v1", measured_at=self.utc().isoformat(),
                 breakdown=None, route_pinned_for_chat=False, generation_authorized=False)
        d.update(self.count_changes)
        d.setdefault("receipt_sha256", digest({
            "profile": d["measurement_contract_version"], "identity": d["render_identity_sha256"],
            "contract_id": d["contract_id"], "routing_version": d["routing_version"],
            "rendering_sha256": d["rendering_sha256"], "request_sha256": d["request_sha256"],
            "prompt_tokens": d["prompt_tokens"], "context_window": d["context_window"],
            "observed_at": d["observed_at"], "measured_at": d["measured_at"],
        }))
        self.count_hook()
        if self.response_body is not None:
            return httpx.Response(self.count_status, content=self.response_body)
        return httpx.Response(self.count_status, json=d)

    def guard(self, req, send):
        self.ordered.append("GUARD")
        self.guard_hook()
        return send(self.clock() + 5)

    def chat(self, req):
        self.ordered.append("CHAT")
        self.assertEqual(req.url.path, "/v1/chat/completions")
        self.assertEqual(req.headers["x-ai-client"], self.client_key)
        self.chats.append(json.loads(req.content))
        return httpx.Response(200, json={"model": "qwen25-vl", "choices": [
            {"finish_reason": self.chat_reason, "message": {"role": "assistant", "content": PRIVATE}}],
            "usage": {"prompt_tokens": self.prompt_count, "completion_tokens": 2210,
                      "total_tokens": self.prompt_count + 2210}})

    def invoke(self, pixel=0):
        original = httpx.Client
        with patch("httpx.Client", side_effect=lambda **kw: original(
                **kw, transport=httpx.MockTransport(self.chat), trust_env=False)):
            return self.trace.wrap("vlm", self.provider.transcribe_image)(
                image_bytes=png(pixel), user_prompt=PRIVATE, log_context={"page_no": 2})

    def assert_collect_hold(self, code, requests, *, payload=None):
        with self.assertRaisesRegex(VLMBudgetHold, "^" + code + "$"):
            self.adapter.collect(payload or self.payload())
        self.assertEqual(len(self.requests), requests)
        self.assertEqual(self.chats, [])
        self.assertTrue(self.adapter.budget.closed)
        with self.assertRaisesRegex(VLMBudgetHold, "VLM_BUDGET_CLOSED"):
            self.adapter.collect(self.payload())
        self.assertEqual(len(self.requests), requests)

    def test_exact_contract_to_existing_provider(self):
        p = self.payload()
        plan = self.adapter.collect(p)
        self.assertEqual(plan.max_tokens, 12859)
        self.assertEqual(plan.request_sha256, request_fingerprint(p))
        self.assertEqual(self.invoke(), PRIVATE)
        self.assertEqual(self.ordered, ["GET", "COUNT", "GUARD", "CHAT"])
        self.assertEqual(self.chats[0], dict(p, max_tokens=12859))
        self.assertEqual(self.adapter.budget.attempts, 1)
        self.assertNotIn(PRIVATE, repr(self.events))
        self.assertNotIn(base64.b64encode(png()).decode(), repr(self.events))

    def test_metadata_hold_no_post(self):
        self.cap_changes = {"measurement_status": "HOLD", "evidence_reason": "MM_NO_UNIQUE_VERIFIED_CONTRACT"}
        self.assert_collect_hold("VLM_MM_CAPABILITY_HOLD", 1)

    def test_observed_stale_no_post(self):
        self.cap_age = 12.62
        self.assert_collect_hold("VLM_CAPABILITY_UNVERIFIED", 1)

    def test_future_observation_no_post(self):
        self.cap_changes = {"observed_at": (self.utc() + timedelta(seconds=1)).isoformat()}
        self.assert_collect_hold("VLM_CAPABILITY_UNVERIFIED", 1)

    def test_negative_age_no_post(self):
        self.cap_changes = {"observed_age_seconds": -1}
        self.assert_collect_hold("VLM_CAPABILITY_UNVERIFIED", 1)

    def test_runtime_missing_no_http(self):
        self.runtime = None
        self.assert_collect_hold("VLM_RUNTIME_GENERATION_UNVERIFIED", 0)

    def test_generation_mismatch_no_post(self):
        self.cap_changes = {"runtime_generation": "d" * 64}
        self.assert_collect_hold("VLM_RUNTIME_GENERATION_UNVERIFIED", 1)

    def test_route_drift_no_post(self):
        self.cap_changes = {"routing_version": 26}
        self.assert_collect_hold("VLM_ROUTE_DRIFT", 1)

    def test_runtime_changes_during_get_no_post(self):
        self.cap_hook = lambda: setattr(self, "runtime", replace(self.runtime, runtime_generation="d" * 64))
        self.assert_collect_hold("VLM_RUNTIME_GENERATION_UNVERIFIED", 1)

    def test_client_key_changes_during_get_no_post(self):
        self.cap_hook = lambda: os.environ.__setitem__("MODELOPS_CLIENT_KEY", "other-client")
        self.assert_collect_hold("VLM_BUDGET_SCOPE", 1)

    def test_503_no_count_retry(self):
        self.count_status = 503
        self.assert_collect_hold("VLM_MM_HTTP_FAILED", 2)

    def test_429_no_count_retry(self):
        self.count_status = 429
        self.assert_collect_hold("VLM_MM_HTTP_FAILED", 2)

    def test_timeout_no_count_retry(self):
        self.count_fail = True
        self.assert_collect_hold("VLM_MM_HTTP_FAILED", 2)

    def test_redirect_not_followed(self):
        self.cap_status = 307
        self.assert_collect_hold("VLM_MM_HTTP_FAILED", 1)

    def test_receipt_hash_mismatch(self):
        self.count_changes = {"receipt_sha256": "0" * 64}
        self.assert_collect_hold("VLM_MM_RESPONSE_INVALID", 2)

    def test_request_digest_mismatch_with_valid_receipt_hash(self):
        self.count_changes = {"request_sha256": "0" * 64}
        self.assert_collect_hold("VLM_REQUEST_DRIFT", 2)

    def test_render_digest_mismatch_with_valid_receipt_hash(self):
        self.count_changes = {"rendering_sha256": "0" * 64}
        self.assert_collect_hold("VLM_REQUEST_DRIFT", 2)

    def test_same_cid_new_generation_on_post(self):
        self.count_changes = {"runtime_generation": "d" * 64}
        self.assert_collect_hold("VLM_RUNTIME_GENERATION_UNVERIFIED", 2)

    def test_untrusted_contract_on_post(self):
        self.count_changes = {"contract_id": "different"}
        self.assert_collect_hold("VLM_MM_CAPABILITY_HOLD", 2)

    def test_generation_authority_never_accepted(self):
        self.count_changes = {"generation_authorized": True}
        self.assert_collect_hold("VLM_MM_RESPONSE_INVALID", 2)

    def test_no_text_only_or_estimated_counts(self):
        self.count_changes = {"measurement_source": "TEXT_ONLY"}
        self.assert_collect_hold("VLM_MM_RESPONSE_INVALID", 2)

    def test_duplicate_json_denied(self):
        self.response_body = b'{"status":"HOLD","status":"VERIFIED"}'
        self.assert_collect_hold("VLM_MM_RESPONSE_INVALID", 2)

    def test_excess_response_denied(self):
        self.response_body = b"x" * (64 * 1024 + 1)
        self.assert_collect_hold("VLM_MM_RESPONSE_INVALID", 2)

    def test_request_limit_no_resize_or_post(self):
        p = self.payload()
        p["messages"][1]["content"][1]["image_url"]["url"] = "data:image/png;base64," + "A" * MAX_REQUEST_BYTES
        self.assert_collect_hold("VLM_MM_REQUEST_LIMIT", 0, payload=p)

    def test_measured_at_must_be_from_this_exchange(self):
        self.count_changes = {"measured_at": (self.utc() - timedelta(seconds=0.5)).isoformat()}
        self.assert_collect_hold("VLM_CAPABILITY_UNVERIFIED", 2)

    def test_count_latency_cannot_refresh_old_observation(self):
        self.cap_age = self.count_age = 9.0
        self.count_delay = 2.0
        self.assert_collect_hold("VLM_CAPABILITY_UNVERIFIED", 2)

    def test_insufficient_output_budget_no_chat(self):
        self.prompt_count = 7000
        self.assert_collect_hold("VLM_OUTPUT_BUDGET_INSUFFICIENT", 2)

    def test_after_collect_request_changed_no_chat(self):
        self.adapter.collect(self.payload())
        with self.assertRaises(IsolatedProviderStop):
            self.invoke(pixel=1)
        self.assertEqual(self.ordered, ["GET", "COUNT"])
        self.assertTrue(self.trace.closed)

    def test_after_get_and_count_runtime_changed_before_grant(self):
        self.adapter.collect(self.payload())
        self.guard_hook = lambda: setattr(self, "runtime", replace(self.runtime, runtime_generation="d" * 64))
        with self.assertRaises(IsolatedProviderStop):
            self.invoke()
        self.assertEqual(self.ordered, ["GET", "COUNT", "GUARD"])
        self.assertTrue(self.trace.closed)

    def test_after_grant_original_receipt_expired_no_second_measurement(self):
        self.adapter.collect(self.payload())
        def expire():
            self.offset += 11
            self.runtime = replace(self.runtime, capability=replace(self.runtime.capability,
                                                                    observed_at=self.clock()))
        self.guard_hook = expire
        with self.assertRaises(IsolatedProviderStop):
            self.invoke()
        self.assertEqual(self.ordered, ["GET", "COUNT", "GUARD"])

    def test_length_latches_and_no_later_count(self):
        self.adapter.collect(self.payload())
        self.chat_reason = "length"
        with self.assertRaises(IsolatedProviderStop):
            self.invoke()
        self.assertEqual(self.trace.first["finish_reason"], "length")
        with self.assertRaisesRegex(VLMBudgetHold, "VLM_BUDGET_CLOSED"):
            self.adapter.collect(self.payload(1))
        self.assertEqual(self.ordered, ["GET", "COUNT", "GUARD", "CHAT"])

    def test_five_max_then_no_sixth_measurement(self):
        for pixel in range(5):
            self.adapter.collect(self.payload(pixel))
            self.invoke(pixel)
        with self.assertRaisesRegex(VLMBudgetHold, "VLM_CALL_LIMIT"):
            self.adapter.collect(self.payload(5))
        self.assertEqual(len(self.requests), 10)
        self.assertEqual(len(self.chats), 5)

    def test_duplicate_measurement_latches_no_more_http(self):
        self.adapter.collect(self.payload())
        self.invoke()
        with self.assertRaisesRegex(VLMBudgetHold, "VLM_DUPLICATE_REQUEST"):
            self.adapter.collect(self.payload())
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(len(self.chats), 1)

    def test_no_second_collect_without_consuming_first(self):
        self.adapter.collect(self.payload())
        with self.assertRaisesRegex(VLMBudgetHold, "VLM_BUDGET_CLOSED"):
            self.adapter.collect(self.payload(1))
        self.assertEqual(len(self.requests), 2)

    def test_non_isolated_and_non_gateway_scope_no_http(self):
        for changes in ({"app_env": "production"}, {"embedding_enabled": True},
                        {"vlm_base_url": "https://fixture.invalid"},
                        {"vlm_base_url": ORIGIN + "/unexpected/v1"}):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(VLMBudgetHold, "VLM_BUDGET_SCOPE"):
                    ModelOpsMultimodalSession(self.cfg.model_copy(update=changes),
                        client=self.http, runtime_reader=lambda: self.runtime,
                        guarded_dispatch=self.guard)
        self.assertEqual(self.requests, [])

    def test_integrated_trace_holds_all_later_phases_on_measurement_hold(self):
        self.cap_changes = {"measurement_status": "HOLD"}
        with self.assertRaises(IsolatedProviderStop):
            self.adapter.transcribe_image(self.trace, self.provider, image_bytes=png(), user_prompt=PRIVATE)
        self.assertEqual(self.trace.first["budget_reason"], "VLM_MM_CAPABILITY_HOLD")
        self.assertEqual(self.trace.first["vlm_attempts"], 0)
        with self.assertRaises(IsolatedProviderStop):
            self.trace.wrap("core", lambda **_: self.fail("CORE_AFTER_HOLD"))()
        self.assertEqual(self.ordered, ["GET"])

    def test_overlapping_collect_stops_before_post(self):
        def overlap():
            with self.assertRaisesRegex(VLMBudgetHold, "VLM_BUDGET_CLOSED"):
                self.adapter.collect(self.payload(1))
        self.cap_hook = overlap
        self.assert_collect_hold("VLM_BUDGET_CLOSED", 1)

    def test_real_child_handoff_unchanged(self):
        script_dir = str(Path(__file__).resolve().parents[2] / "scripts")
        with patch.object(sys, "path", [script_dir, *sys.path]):
            from v49e3d_isolated_gate import Child, decode, frame
            from v49e3b_call_guard import BUDGETS, TOTAL_WAIT, DIRECT_AGE
        self.assertEqual((BUDGETS["qwen25-vl"], TOTAL_WAIT, DIRECT_AGE), (5, 300, 10))
        secret = b"synthetic-frame-secret"
        events = self.ordered
        class Pipe:
            def write(pipe, line):
                pipe.last = decode(secret, line)
                events.append(pipe.last[0])
                return len(line)
            def flush(pipe):
                pass
            def readline(pipe, size):
                op, index, model, signature, *rest = pipe.last
                if op == "ASK":
                    events.append("GO")
                    return frame(secret, ["GO", index, model, signature, float(time.monotonic() + 5)])
                events.append("ACK")
                return frame(secret, ["ACK", index, model, signature])
        pipe = Pipe()
        child = Child(secret, hashlib.sha256(self.client_key.encode()).hexdigest(), pipe, pipe)
        def dispatch(req, send):
            body = json.loads(req.content)
            sig = hashlib.sha256(json.dumps([body["model"], body["messages"]], sort_keys=True,
                                             ensure_ascii=False).encode()).hexdigest()
            return child.send(req, body["model"], sig, send, budgeted=True)
        self.rebuild(dispatch)
        original = httpx.Client
        with patch("httpx.Client", side_effect=lambda **kw: original(
                **kw, transport=httpx.MockTransport(self.chat), trust_env=False)):
            self.assertEqual(self.adapter.transcribe_image(
                self.trace, self.provider, image_bytes=png(), user_prompt=PRIVATE), PRIVATE)
        self.assertEqual(self.ordered, ["GET", "COUNT", "ASK", "GO", "CHAT", "DONE", "ACK"])
        self.assertEqual(child.serial, 1)


if __name__ == "__main__":
    unittest.main()
