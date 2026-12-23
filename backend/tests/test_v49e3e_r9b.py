"""R9B focused offline regression: fixed MockTransport; no real AI."""
import base64
import copy
import json
import hashlib
import sys
import time
from pathlib import Path
import socket
import unittest
from dataclasses import replace
from unittest.mock import patch

import httpx

from app.ai.providers.errors import AIResponseValidationError, AIResponseTruncatedError
from app.ai.providers.isolated_trace import IsolatedProviderStop, IsolatedTrace
from app.ai.providers.vlm import OpenAICompatibleVLMProvider
from app.ai.providers.vlm_budget import (
    VLMRoute, VLMCapability, VLMMeasurement, VLMEvidence, VLMBudgetHold,
    VLMBudgetSession, plan_vlm_budget, plan_vlm_batch, request_fingerprint, check_vlm_completion,
)
from app.ai.prompts.vlm_transcribe_v1 import VLM_TRANSCRIBE_SYSTEM, VLM_TRANSCRIBE_USER
from app.core.config import Settings

NOW = 1000.0
CID = "a" * 64
IMAGE = b"synthetic-image-not-a-document"
PRIVATE = "synthetic-private-marker"


def request(image=IMAGE, prompt=VLM_TRANSCRIBE_USER):
    return {"model": "qwen25-vl", "temperature": 0, "messages": [
        {"role": "system", "content": VLM_TRANSCRIBE_SYSTEM},
        {"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(image).decode("ascii")}},
        ]},
    ]}


def evidence(fingerprint=None, *, context=16384, prompt=1886, now=NOW, cap=None):
    route = VLMRoute("qwen25-vl", "synthetic-deployment", "synthetic-route", 25, context, cap)
    return VLMEvidence(VLMCapability(route, now, "GATEWAY_VERIFIED", container_id=CID),
                       VLMCapability(route, now, "CURRENT_RUNTIME_VERIFIED", container_id=CID),
                       VLMMeasurement(route, fingerprint or request_fingerprint(request()),
                                      prompt, now, "EXACT_MULTIMODAL_RENDER", CID))


def response(*, prompt=1886, completion=2210, reason="stop"):
    return {"model": "qwen25-vl", "choices": [{"finish_reason": reason,
            "message": {"role": "assistant", "content": PRIVATE}}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                      "total_tokens": prompt + completion}}


class BudgetTests(unittest.TestCase):
    def assert_hold(self, ev, reason, payload=None, now=NOW):
        with self.assertRaisesRegex(VLMBudgetHold, "^" + reason + "$"):
            plan_vlm_budget(payload or request(), ev, now)

    def test_16k_budget_preserves_headroom(self):
        plan = plan_vlm_budget(request(), evidence(), NOW)
        self.assertEqual((plan.prompt_tokens, plan.safety_margin, plan.required_output,
                          plan.max_tokens), (1886, 1639, 8192, 12859))
        self.assertEqual(plan.prompt_tokens + plan.max_tokens + plan.safety_margin, 16384)

    def test_historical_4k_holds_before_generation(self):
        self.assert_hold(evidence(context=4096), "VLM_OUTPUT_BUDGET_INSUFFICIENT")

    def test_4k_small_input_is_dynamic(self):
        plan = plan_vlm_budget(request(), evidence(context=4096, prompt=1024), NOW)
        self.assertEqual(plan.max_tokens, 2662)

    def test_16k_boundary(self):
        self.assertEqual(plan_vlm_budget(request(), evidence(prompt=6553), NOW).max_tokens, 8192)
        self.assert_hold(evidence(prompt=6554), "VLM_OUTPUT_BUDGET_INSUFFICIENT")

    def test_separate_output_cap(self):
        self.assertEqual(plan_vlm_budget(request(), evidence(cap=9000), NOW).max_tokens, 9000)
        self.assert_hold(evidence(cap=8191), "VLM_OUTPUT_BUDGET_INSUFFICIENT")

    def test_no_measurement(self):
        self.assert_hold(None, "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE")

    def test_text_only_unverified(self):
        ev = evidence()
        self.assert_hold(replace(ev, measurement=replace(ev.measurement, source="TEXT_ONLY")),
                         "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE")

    def test_actual_image_and_prompt_are_bound(self):
        ev = evidence()
        self.assert_hold(ev, "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE", request(b"changed"))
        self.assert_hold(ev, "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE", request(prompt="changed"))

    def test_unrecognized_render_option(self):
        p = request()
        p["mm_processor_kwargs"] = {"max_pixels": 10}
        self.assert_hold(evidence(), "VLM_REQUEST_SHAPE", p)

    def test_only_target_alias(self):
        p = request()
        p["model"] = "qwen3-14b"
        self.assert_hold(evidence(), "VLM_REQUEST_SHAPE", p)

    def test_runtime_required(self):
        ev = evidence()
        self.assert_hold(replace(ev, runtime=None), "VLM_CAPABILITY_UNVERIFIED")

    def test_unverified_capability(self):
        ev = evidence()
        self.assert_hold(replace(ev, gateway=replace(ev.gateway, status="UNKNOWN")),
                         "VLM_CAPABILITY_UNVERIFIED")

    def test_untrusted_capability_source(self):
        ev = evidence()
        self.assert_hold(replace(ev, runtime=replace(ev.runtime, source="DESIRED_CONFIG")),
                         "VLM_CAPABILITY_UNVERIFIED")

    def test_stale_and_future_capability(self):
        ev = evidence()
        for stamp in (NOW - 10.001, NOW + .001, float("nan"), True):
            with self.subTest(stamp=stamp):
                self.assert_hold(replace(ev, gateway=replace(ev.gateway, observed_at=stamp)),
                                 "VLM_CAPABILITY_UNVERIFIED")

    def test_stale_measurement(self):
        ev = evidence()
        self.assert_hold(replace(ev, measurement=replace(ev.measurement, observed_at=NOW - 11)),
                         "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE")

    def test_route_drift_fields(self):
        ev = evidence()
        for field, value in (("deployment_id", "other"), ("route_id", "other"),
                             ("routing_version", 26), ("context_window", 4096),
                             ("max_output_tokens", 9000)):
            with self.subTest(field=field):
                rt = replace(ev.runtime, route=replace(ev.runtime.route, **{field: value}))
                self.assert_hold(replace(ev, runtime=rt), "VLM_ROUTE_DRIFT")

    def test_model_and_route_invalid(self):
        ev = evidence()
        for field, value in (("model", "qwen3-14b"), ("context_window", True),
                             ("route_id", ""), ("routing_version", True)):
            with self.subTest(field=field):
                self.assert_hold(replace(ev, gateway=replace(
                    ev.gateway, route=replace(ev.gateway.route, **{field: value}))),
                    "VLM_CAPABILITY_UNVERIFIED")

    def test_invalid_count(self):
        ev = evidence()
        for count in (True, 0, -1, "1886", 1.0):
            with self.subTest(count=count):
                self.assert_hold(replace(ev, measurement=replace(ev.measurement, prompt_tokens=count)),
                                 "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE")

    def test_exact_breakdown(self):
        ev = evidence()
        same = replace(ev, measurement=replace(ev.measurement, breakdown=(200, 1600, 86)))
        self.assertEqual(plan_vlm_budget(request(), same, NOW).prompt_tokens, 1886)
        self.assert_hold(replace(ev, measurement=replace(ev.measurement, breakdown=(200, 1600, 85))),
                         "VLM_TOKEN_BREAKDOWN")

    def test_runtime_generation_required(self):
        ev = evidence()
        self.assert_hold(replace(ev, runtime=replace(ev.runtime, container_id=None)),
                         "VLM_RUNTIME_GENERATION_UNVERIFIED")
        self.assert_hold(replace(ev, measurement=replace(ev.measurement, container_id="b" * 64)),
                         "VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE")

    def test_batch_six_calls_rejected_before_generation(self):
        payloads = tuple(request(IMAGE + bytes([i])) for i in range(6))
        receipts = tuple(evidence(request_fingerprint(p)) for p in payloads)
        with self.assertRaisesRegex(VLMBudgetHold, "VLM_BATCH_CALL_LIMIT"):
            plan_vlm_batch(payloads, receipts, NOW)
        result = plan_vlm_batch(payloads[:5], receipts[:5], NOW)
        self.assertEqual(len(result), 5)
        with self.assertRaisesRegex(VLMBudgetHold, "VLM_BATCH_CALL_LIMIT"):
            plan_vlm_batch(payloads[:5], receipts[:5], NOW, already_attempted=1)

    def test_batch_duplicate_and_route_drift(self):
        p = request()
        ev = evidence()
        with self.assertRaisesRegex(VLMBudgetHold, "VLM_DUPLICATE_REQUEST"):
            plan_vlm_batch((p, p), (ev, ev), NOW)
        other = request(IMAGE + b"other")
        with self.assertRaisesRegex(VLMBudgetHold, "VLM_ROUTE_DRIFT"):
            plan_vlm_batch((p, other), (ev, evidence(request_fingerprint(other), context=8192)),
                           NOW)

    def test_complete_response_at_max(self):
        plan = plan_vlm_budget(request(), evidence(), NOW)
        check_vlm_completion(response(completion=plan.max_tokens), plan)

    def test_length_never_complete(self):
        plan = plan_vlm_budget(request(), evidence(), NOW)
        with self.assertRaises(AIResponseTruncatedError):
            check_vlm_completion(response(reason="length"), plan)

    def test_response_invalid_shape_model_content(self):
        plan = plan_vlm_budget(request(), evidence(), NOW)
        cases = []
        for key, value in (("model", "other"), ("choices", []),
                           ("choices", [response()["choices"][0]] * 2)):
            x = response()
            x[key] = value
            cases.append(x)
        for key, value in (("role", "user"), ("content", " "), ("content", []),
                           ("refusal", PRIVATE), ("tool_calls", [{}]), ("function_call", {})):
            x = response()
            x["choices"][0]["message"][key] = value
            if key == "function_call":
                x["choices"][0]["message"][key] = {"name": "x"}
            cases.append(x)
        for x in cases:
            with self.subTest(case=cases.index(x)):
                with self.assertRaises(AIResponseValidationError):
                    check_vlm_completion(x, plan)

    def test_response_usage_invalid(self):
        plan = plan_vlm_budget(request(), evidence(), NOW)
        for x in (response(prompt=1887), response(completion=plan.max_tokens + 1),
                  response(completion=0), response(reason="content_filter")):
            with self.assertRaises(AIResponseValidationError):
                check_vlm_completion(x, plan)
        x = response()
        x["usage"]["total_tokens"] = True
        with self.assertRaises(AIResponseValidationError):
            check_vlm_completion(x, plan)


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.context = 16384
        self.measurement_prompt = 1886
        self.calls = []
        self.events = []
        self.ordered = []
        self.data = response()
        self.status = 200
        self.receipt = lambda fingerprint: evidence(fingerprint, context=self.context,
            prompt=self.measurement_prompt, now=self.now)
        self.guard = lambda req, send: send(self.now + 5)
        self.cfg = Settings(_env_file=None, app_env="test", embedding_enabled=False,
                            vlm_model="qwen25-vl", vlm_base_url="https://modelops-gateway.openlink.kr",
                            vlm_api_key="", ai_request_timeout_seconds=1)
        self.provider = OpenAICompatibleVLMProvider(self.cfg)
        original_client = httpx.Client

        def mock_transport(req):
            self.ordered.append("SEND")
            self.calls.append(json.loads(req.content))
            self.assertEqual(req.url.path, "/v1/chat/completions")
            return httpx.Response(self.status, json=self.data)

        self.patchers = [
            patch("httpx.Client", side_effect=lambda **kw: original_client(
                **kw, transport=httpx.MockTransport(mock_transport))),
            patch.object(socket.socket, "connect", side_effect=AssertionError("NETWORK_FORBIDDEN")),
            patch("socket.create_connection", side_effect=AssertionError("NETWORK_FORBIDDEN")),
            patch.dict("os.environ", {"MODELOPS_API_KEY": "", "MODELOPS_CLIENT_KEY": ""}),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.start()

    def start(self, *, reader=True, guard=True):
        def read(fingerprint):
            self.ordered.append("READ")
            return self.receipt(fingerprint)

        def dispatch(req, checked_send):
            self.ordered.append("GUARD")
            return self.guard(req, checked_send)

        self.session = VLMBudgetSession(receipt_reader=read if reader else None,
            guarded_dispatch=dispatch if guard else None, clock=lambda: self.now)
        self.trace = IsolatedTrace(lambda tag, row: self.events.append((tag, row)),
                                  vlm_budget=self.session)

    def invoke(self, image=IMAGE, prompt=None, page=2):
        return self.trace.wrap("vlm", self.provider.transcribe_image)(
            image_bytes=image, user_prompt=prompt, log_context={"page_no": page, "document_id": PRIVATE})

    def hold(self, code=None, sent=0):
        with self.assertRaises(IsolatedProviderStop):
            self.invoke()
        self.assertEqual(len(self.calls), sent)
        self.assertTrue(self.trace.closed)
        if code:
            self.assertEqual(self.trace.first["budget_reason"], code)
        first = copy.deepcopy(self.trace.first)
        with self.assertRaises(IsolatedProviderStop):
            self.trace.wrap("core", lambda **_: self.fail("LATER_CALL"))()
        self.assertEqual(first, self.trace.first)

    def test_provider_exact_payload_guard_order_and_trace(self):
        self.assertEqual(self.invoke(), PRIVATE)
        self.assertEqual(self.ordered, ["READ", "GUARD", "READ", "SEND"])
        sent = self.calls[0]
        self.assertEqual(sent, dict(request(), max_tokens=12859))
        self.assertEqual(self.events[-1][1]["planned_max_completion_tokens"], 12859)
        self.assertEqual(self.events[-1][1]["planned_prompt_tokens"], 1886)
        self.assertEqual(self.events[-1][1]["planned_context_window"], 16384)
        self.assertNotIn(PRIVATE, repr(self.events))
        self.assertNotIn(base64.b64encode(IMAGE).decode(), repr(self.events))

    def test_custom_band_prompt_preserved(self):
        self.invoke(prompt="synthetic band")
        self.assertEqual(self.calls[0], dict(request(prompt="synthetic band"), max_tokens=12859))

    def test_five_generation_cap_including_bands(self):
        for i in range(5):
            self.invoke(image=IMAGE + bytes([i]), prompt="synthetic band", page=2)
        self.hold("VLM_CALL_LIMIT", sent=5)
        self.assertEqual(self.session.attempts, 5)

    def test_duplicate_request_no_second_send(self):
        self.invoke()
        self.hold("VLM_DUPLICATE_REQUEST", sent=1)

    def test_no_reader_no_send(self):
        self.start(reader=False)
        self.hold("VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE")

    def test_no_guard_no_send(self):
        self.start(guard=False)
        self.hold("VLM_GUARDED_DISPATCH_UNAVAILABLE")

    def test_unknown_exact_input_no_send(self):
        self.receipt = lambda _: None
        self.hold("VLM_MULTIMODAL_EVIDENCE_UNAVAILABLE")

    def test_budget_shortage_no_split_or_downscale(self):
        self.context = 4096
        self.hold("VLM_OUTPUT_BUDGET_INSUFFICIENT")

    def test_drift_after_guard(self):
        def guard(req, send):
            self.measurement_prompt += 1
            return send(self.now + 5)
        self.guard = guard
        self.hold("VLM_REQUEST_OR_BUDGET_DRIFT")

    def test_route_drift_after_guard(self):
        def guard(req, send):
            self.context = 8192
            return send(self.now + 5)
        self.guard = guard
        self.hold("VLM_REQUEST_OR_BUDGET_DRIFT")

    def test_runtime_restart_after_guard(self):
        def changed(fingerprint):
            ev = evidence(fingerprint, now=self.now)
            return VLMEvidence(replace(ev.gateway, container_id="b" * 64),
                               replace(ev.runtime, container_id="b" * 64),
                               replace(ev.measurement, container_id="b" * 64))
        def guard(req, send):
            self.receipt = changed
            return send(self.now + 5)
        self.guard = guard
        self.hold("VLM_REQUEST_OR_BUDGET_DRIFT")

    def test_stale_after_guard(self):
        self.receipt = lambda fingerprint: evidence(fingerprint, now=NOW)
        def guard(req, send):
            self.now += 11
            return send(self.now + 5)
        self.guard = guard
        self.hold("VLM_CAPABILITY_UNVERIFIED")

    def test_mutated_request_after_guard(self):
        def guard(req, send):
            req.headers["x-changed"] = "x"
            return send(self.now + 5)
        self.guard = guard
        self.hold("VLM_REQUEST_DRIFT")

    def test_grant_expires_during_local_budget_recheck(self):
        reads = 0
        def receipt(fingerprint):
            nonlocal reads
            reads += 1
            if reads == 2:
                self.now += 6
            return evidence(fingerprint, now=self.now)
        self.receipt = receipt
        self.hold("VLM_GRANT_EXPIRED")

    def test_guard_cannot_extend_original_window(self):
        self.guard = lambda req, send: send(self.now + 46)
        self.hold("VLM_GRANT_EXPIRED")

    def test_guard_does_not_invoke_callback(self):
        self.guard = lambda req, send: httpx.Response(200, json=response())
        self.hold("VLM_GUARD_HANDOFF_UNVERIFIED")

    def test_guard_double_callback_latches_even_if_swallowed(self):
        def guard(req, send):
            first = send(self.now + 5)
            try:
                send(self.now + 5)
            except VLMBudgetHold:
                pass
            return first
        self.guard = guard
        self.hold("VLM_GUARD_HANDOFF_UNVERIFIED", sent=1)

    def test_guard_replaces_response(self):
        def guard(req, send):
            send(self.now + 5)
            return httpx.Response(200, json=response())
        self.guard = guard
        self.hold("VLM_GUARD_HANDOFF_UNVERIFIED", sent=1)

    def test_guard_failure_no_retry(self):
        def guard(req, send):
            raise RuntimeError(PRIVATE)
        self.guard = guard
        self.hold("VLM_GUARDED_DISPATCH_FAILED")
        self.assertNotIn(PRIVATE, repr(self.trace.first))

    def test_route_drift_between_pages(self):
        self.invoke()
        self.context = 8192
        self.hold("VLM_ROUTE_DRIFT", sent=1)

    def test_length_first_failure(self):
        self.data = response(reason="length")
        self.hold(sent=1)
        self.assertEqual(self.trace.first["error_type"], "AIResponseTruncatedError")
        self.assertEqual(self.trace.first["finish_reason"], "length")

    def test_prompt_drift_first_failure(self):
        self.data = response(prompt=1887)
        self.hold(sent=1)
        self.assertEqual(self.trace.first["error_type"], "AIResponseValidationError")

    def test_empty_before_core(self):
        self.data["choices"][0]["message"]["content"] = " "
        self.hold(sent=1)

    def test_http_429_no_replay(self):
        self.status = 429
        self.hold(sent=1)
        self.assertEqual(self.trace.first["error_type"], "AIProviderError")

    def test_production_scope_rejected(self):
        self.provider.settings = self.cfg.model_copy(update={"app_env": "production"})
        self.hold("VLM_BUDGET_SCOPE")

    def test_embedding_enabled_scope_rejected(self):
        self.provider.settings = self.cfg.model_copy(update={"embedding_enabled": True})
        self.hold("VLM_BUDGET_SCOPE")

    def test_non_gateway_scope_rejected(self):
        self.provider.settings = self.cfg.model_copy(update={"vlm_base_url": "https://fixture.invalid"})
        self.hold("VLM_BUDGET_SCOPE")

    def child_dispatch(self, *, expiry=False, mutate_after_grant=False):
        # Exercise the real, unmodified PR189 E3D child handoff, using only
        # synthetic HMAC frames and MockTransport. No host agent/marker.
        script_dir = str(Path(__file__).resolve().parents[2] / "scripts")
        with patch.object(sys, "path", [script_dir, *sys.path]):
            from v49e3d_isolated_gate import Child, decode, frame
            import v49e3b_call_guard as existing
        self.assertEqual(existing.BUDGETS["qwen25-vl"], 5)
        self.assertEqual(existing.TOTAL_WAIT, 300)
        self.assertEqual(existing.DIRECT_AGE, 10)
        self.now = time.monotonic()
        secret = b"synthetic-frame-secret"
        key = "synthetic-client"
        server = self

        class Pipe:
            last = None

            def write(self, line):
                self.last = decode(secret, line)
                server.ordered.append(self.last[0])
                return len(line)

            def flush(self):
                pass

            def readline(self, size):
                op, index, model, signature, *rest = self.last
                if op == "ASK":
                    server.ordered.append("GO")
                    if mutate_after_grant:
                        server.now += 11
                    return frame(secret, ["GO", index, model, signature,
                                 float(time.monotonic() + (-1 if expiry else 5))])
                server.ordered.append("ACK")
                return frame(secret, ["ACK", index, model, signature])

        pipe = Pipe()
        child = Child(secret, hashlib.sha256(key.encode()).hexdigest(), pipe, pipe)
        def dispatch(req, checked_send):
            payload = json.loads(req.content)
            signature = hashlib.sha256(json.dumps(
                [payload["model"], payload["messages"]], sort_keys=True,
                ensure_ascii=False).encode()).hexdigest()
            return child.send(req, payload["model"], signature, checked_send, budgeted=True)

        client_env = patch.dict("os.environ", {"MODELOPS_CLIENT_KEY": key})
        client_env.start()
        self.addCleanup(client_env.stop)
        self.guard = dispatch
        return child

    def test_real_child_grant_then_budget_recheck_then_mock_send(self):
        child = self.child_dispatch()
        self.invoke()
        self.assertEqual(self.ordered, ["READ", "GUARD", "ASK", "GO", "READ", "SEND", "DONE", "ACK"])
        self.assertEqual(child.serial, 1)

    def test_real_child_expired_grant_blocks(self):
        child = self.child_dispatch(expiry=True)
        self.hold("VLM_GUARDED_DISPATCH_FAILED")
        self.assertTrue(child.failed)

    def test_real_child_budget_stale_after_grant_blocks(self):
        child = self.child_dispatch(mutate_after_grant=True)
        before = self.now
        self.receipt = lambda fingerprint: evidence(fingerprint, now=before)
        self.hold("VLM_GRANT_EXPIRED")
        self.assertTrue(child.failed)

    def test_legacy_provider_shape_unchanged(self):
        self.assertEqual(self.provider.transcribe_image(image_bytes=IMAGE), PRIVATE)
        self.assertEqual(self.calls, [request()])
        self.assertEqual(self.ordered, ["SEND"])

    def test_legacy_isolated_trace_unchanged(self):
        self.trace = IsolatedTrace(lambda tag, row: self.events.append((tag, row)))
        self.assertEqual(self.invoke(), PRIVATE)
        self.assertEqual(self.calls, [request()])
        self.assertEqual(self.ordered, ["SEND"])


if __name__ == "__main__":
    unittest.main()
