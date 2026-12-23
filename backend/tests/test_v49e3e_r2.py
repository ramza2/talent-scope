"""Synthetic only. The R1 ordering is historical; length is an injected hypothesis."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx

from app.ai.providers.errors import AIResponseTruncatedError
from app.ai.providers.isolated_trace import (
    IsolatedProviderStop, IsolatedTrace, capture_completion,
)
from app.ai.providers.llm import OpenAICompatibleLLMProvider
from app.ai.providers.vlm import OpenAICompatibleVLMProvider
from app.modules.analysis.token_budget import (
    compute_prompt_chat_budget, isolated_core_risk, plan_isolated_core,
)


def budget(n):
    count = SimpleNamespace(context_window=1000, prompt_tokens=n,
                            deployment_id=None, route_id=None, routing_version=None)
    return compute_prompt_chat_budget(count, output_reserve_ratio=.25,
                                      safety_margin_ratio=.1, enable_thinking=False)


HEAD = "[DOCUMENT D1]\ncontent:\n"
PAGE = HEAD + "[PAGE 1]\n"
PAIR = PAGE + "row1\n[PAGE 2]\nrow2"


class BudgetTests(unittest.TestCase):
    def plan(self, text=PAIR, tokens=500, measure=lambda _: budget(170), cap=4, depth=3):
        return plan_isolated_core(text, budget(tokens), measure=measure,
                                  max_calls=cap, max_depth=depth)

    def test_boundary_and_original_reserve(self):
        self.assertFalse(isolated_core_risk(budget(250)))
        self.assertTrue(isolated_core_risk(budget(251)))
        self.assertTrue(budget(650).fits)
        self.assertFalse(budget(651).fits)
        self.assertEqual(budget(650).max_completion_tokens, 250)
        self.assertEqual(budget(650).safety_margin_tokens, 100)

    def test_normal_single(self):
        self.assertEqual(self.plan(tokens=200, measure=Mock(side_effect=AssertionError)),
                         [(PAIR, 0)])

    def test_presplit_before_chat_both_sides_of_fit(self):
        for n in (500, 760):
            self.assertEqual(self.plan(tokens=n), [
                (PAGE + "row1\n", 1), (HEAD + "[PAGE 2]\nrow2", 1),
            ])

    def test_intact_lines_and_depth(self):
        original = PAGE + "one\ntwo\nthree\nfour"
        result = self.plan(original, measure=lambda _: budget(400))
        self.assertEqual(len(result), 2)
        self.assertEqual(PAGE + "".join(x.removeprefix(PAGE) for x, _ in result), original)
        self.assertEqual(self.plan(PAGE + "one"), [(PAGE + "one", 0)])

    def test_limits_never_drop_rows(self):
        self.assertEqual(self.plan(cap=1), [(PAIR, 0)])
        for kw in (dict(cap=1), dict(depth=0), dict(measure=lambda _: budget(850))):
            with self.assertRaises(ValueError):
                self.plan(tokens=850, **kw)

    def test_count_failure_propagates(self):
        with self.assertRaises(TimeoutError):
            self.plan(measure=Mock(side_effect=TimeoutError))


class ProviderTests(unittest.TestCase):
    def setUp(self):
        settings = SimpleNamespace(llm_model="model", vlm_model="model",
            llm_api_key="", vlm_api_key="", llm_base_url="https://fixture.invalid",
            vlm_base_url="https://fixture.invalid", ai_request_timeout_seconds=1,
            analysis_ai_request_timeout_seconds=1, analysis_llm_enable_thinking=False)
        self.llm = OpenAICompatibleLLMProvider(settings)
        self.vlm = OpenAICompatibleVLMProvider(settings)
        self.rows = []
        self.trace = IsolatedTrace(lambda tag, row: self.rows.append((tag, row)))
        client = patch("app.ai.providers.openai_compat.httpx.Client")
        self.post = client.start().return_value.__enter__.return_value.post
        self.addCleanup(client.stop)
        self.response()

    def response(self, reason="stop", content="{}"):
        self.post.return_value = httpx.Response(200, json={
            "model": "PRIVATE", "choices": [{"finish_reason": reason,
                                              "message": {"content": content}}],
            "usage": {"prompt_tokens": 70, "completion_tokens": 30, "total_tokens": 100},
        })

    def chat(self, index=0):
        return self.trace.wrap("core", self.llm.complete_json)(
            system_prompt="PRIVATE", user_prompt="PRIVATE", max_completion_tokens=30,
            log_context={"phase": "core", "chunk_index": index,
                         "split_depth": 1, "document_id": "PRIVATE"})

    def test_e3e_history_then_injected_length(self):
        order = ("V1 V2 V3 V4 V5 C1 C2 C3 T1 C4 T2 C5 T3 C6 T4 C7 C8 T5 L1 "
                 "C9 T6 C10 C11 T7 L2 C12 T8 C13 C14 T9 L3").split()
        for code in order:
            if code.startswith("V"):
                self.trace.wrap("vlm", self.vlm.transcribe_image)(
                    image_bytes=b"PRIVATE", log_context={"page_no": int(code[1:])})
            elif code[0] in "CT":
                with self.trace.call("capabilities" if code[0] == "C" else "token_count", {}):
                    pass
            elif code == "L3":
                self.response("length", '{"PRIVATE":')
                with self.assertRaises(IsolatedProviderStop):
                    self.chat(2)
            else:
                self.chat(int(code[1:]) - 1)
        with self.assertRaises(IsolatedProviderStop):
            self.chat(3)
        first = self.trace.first
        self.assertEqual(first["sequence"], len(order))
        self.assertEqual(first["error_type"], "AIResponseTruncatedError")
        self.assertEqual(first["phase"], "core")
        self.assertEqual(first["planned_chunk_index"], 2)
        self.assertEqual(first["finish_reason"], "length")
        self.assertEqual(first["total_tokens"], 100)
        self.assertEqual(self.post.call_count, 8)
        self.assertEqual([k for k, _ in self.rows].count("ISOLATED_FIRST_FAILURE"), 1)
        self.assertNotIn("PRIVATE", json.dumps(self.rows))

    def test_json_failure_is_distinct(self):
        self.response(content="PRIVATE")
        with self.assertRaises(IsolatedProviderStop):
            self.chat()
        self.assertEqual(self.trace.first["error_type"], "AIResponseValidationError")
        self.assertEqual(self.trace.first["finish_reason"], "stop")
        self.assertNotIn("PRIVATE", json.dumps(self.rows))

    def test_http_failure_no_replay(self):
        self.post.return_value = httpx.Response(429)
        for _ in range(2):
            with self.assertRaises(IsolatedProviderStop):
                self.chat()
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.trace.first["error_type"], "AIProviderError")

    def test_no_content_or_untrusted_metadata(self):
        with self.assertRaises(IsolatedProviderStop):
            with self.trace.call("projects", {"chunk_index": "PRIVATE"}):
                capture_completion(dict(finish_reason="PRIVATE", completion_tokens=True,
                                        total_tokens=-1, prompt_tokens="PRIVATE"))
        capture_completion(dict(finish_reason="length"))
        row = self.rows[-1][1]
        self.assertEqual(self.rows[-1][0], "ISOLATED_FIRST_FAILURE")
        self.assertEqual(row["error_type"], "AIResponseValidationError")
        self.assertEqual(row["finish_reason"], "unknown")
        self.assertIsNone(row["completion_tokens"])
        self.assertIsNone(row["total_tokens"])
        self.assertNotIn("PRIVATE", json.dumps(self.rows))

    def test_default_error_type_unchanged(self):
        self.response("length")
        with self.assertRaises(AIResponseTruncatedError):
            self.llm.complete_json(system_prompt="test", user_prompt="test")
        self.assertEqual(self.rows, [])
