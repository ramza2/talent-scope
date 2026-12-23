"""Offline R6 regression. R5-R1 aggregate token counts only; no source/AI body."""
import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID

import httpx

from app.ai.providers.isolated_trace import IsolatedProviderStop, IsolatedTrace
from app.ai.providers.llm import OpenAICompatibleLLMProvider
from app.ai.providers.vlm import OpenAICompatibleVLMProvider
from app.core.config import Settings
from app.modules.analysis.source_builder import (
    AnalysisSourceBuilder, DocumentSnapshot, PageSnapshot,
)
from app.modules.analysis.token_budget import (
    IsolatedCorePlanError, compute_prompt_chat_budget,
    isolated_core_completion_tokens, plan_isolated_core_r6,
    recheck_isolated_core_completion,
)

# R5-R1 aggregates only. The context window used in this test is a synthetic
# fixture consistent with the observed reserves, not a new runtime setting.
CORE_USAGE = ((3220, 806), (3228, 1990), (3963, 895),
              (3931, 733), (3641, 1775), (3715, 2048))
VLM_USAGE = ((1886, 2210), (1886, 1673), (1886, 586), (1886, 419), (1886, 54))
HEAD = "[DOCUMENT D1]\ncontent:\n[PAGE 1]\n"
ROWS = ("row-1\n", "row-2\n", "row-3\n", "row-4")


def budget(n, *, window=8192, route="route-1", ratio=.25, safety=.08):
    count = SimpleNamespace(context_window=window, prompt_tokens=n,
                            deployment_id="deployment-1", route_id=route, routing_version=1)
    return compute_prompt_chat_budget(count, output_reserve_ratio=ratio,
                                      safety_margin_ratio=safety, enable_thinking=False)


class PlanTests(unittest.TestCase):
    def test_r51_failed_leaf_has_verified_headroom(self):
        b = budget(3715)
        self.assertEqual(b.max_completion_tokens, 2048)
        self.assertEqual(b.safety_margin_tokens, 655)
        self.assertEqual(isolated_core_completion_tokens(b), 3715)
        self.assertLessEqual(3715 + 3715 + 655, b.context_window)

    def test_r51_all_core_counts_fit_or_split(self):
        for n, out in CORE_USAGE:
            with self.subTest(n=n):
                b = budget(n)
                selected = isolated_core_completion_tokens(b)
                if n in (3963, 3931):
                    self.assertIsNone(selected)
                else:
                    self.assertGreater(selected, out)
                    self.assertGreaterEqual(selected, b.output_reserve_tokens)
                    self.assertLessEqual(n + selected + b.safety_margin_tokens, b.context_window)

    def test_ratio_floor_preserved_including_higher_configured_ratio(self):
        for ratio in (.25, .4375):
            b = budget(1200, ratio=ratio)
            self.assertEqual(isolated_core_completion_tokens(b), b.output_reserve_tokens)

    def test_exact_boundary(self):
        self.assertEqual(isolated_core_completion_tokens(budget(3768)), 3768)
        self.assertIsNone(isolated_core_completion_tokens(budget(3769)))

    def test_smaller_context_not_hardcoded(self):
        b = budget(1800, window=4096)
        self.assertEqual(isolated_core_completion_tokens(b), 1800)
        self.assertIsNone(isolated_core_completion_tokens(budget(1900, window=4096)))

    def test_fitting_source_no_speculative_split(self):
        text = HEAD + "".join(ROWS)
        result = plan_isolated_core_r6(text, budget(3715),
                    measure=Mock(side_effect=AssertionError), max_calls=16, max_depth=3)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].blocks, text)
        self.assertEqual(result[0].completion_tokens, 3715)

    def test_repeated_safe_row_split_before_chat(self):
        text = HEAD + "".join(ROWS)
        def measure(part):
            return budget(4000 if part.count("row-") > 1 else 3220)
        plan = plan_isolated_core_r6(text, budget(7200), measure=measure,
                                     max_calls=4, max_depth=2)
        self.assertEqual([x.depth for x in plan], [2, 2, 2, 2])
        self.assertEqual([x.blocks.removeprefix(HEAD) for x in plan], list(ROWS))
        self.assertTrue(all(x.completion_tokens == 3220 for x in plan))

    def test_document_then_page_source_order(self):
        blocks = HEAD + "page-one\n[PAGE 2]\npage-two\n\n[DOCUMENT D2]\ncontent:\n[PAGE 7]\npage-seven"
        def measure(part):
            return budget(4000 if part.count("[PAGE ") > 1 else 3000)
        plan = plan_isolated_core_r6(blocks, budget(7200), measure=measure,
                                     max_calls=3, max_depth=3)
        self.assertEqual(len(plan), 3)
        self.assertTrue(all(v in x.blocks for v, x in zip(("page-one", "page-two", "page-seven"), plan)))
        self.assertTrue(plan[-1].blocks.startswith("[DOCUMENT D2]"))

    def test_insufficient_slot_holds_entire_plan(self):
        with self.assertRaisesRegex(IsolatedCorePlanError, "CALLS_EXHAUSTED"):
            plan_isolated_core_r6(HEAD + "".join(ROWS), budget(7200),
                measure=lambda part: budget(4000 if part.count("row-") > 1 else 3220),
                max_calls=3, max_depth=3)

    def test_depth_limit(self):
        with self.assertRaisesRegex(IsolatedCorePlanError, "DEPTH_EXHAUSTED"):
            plan_isolated_core_r6(HEAD + "".join(ROWS), budget(7200),
                measure=lambda _: budget(4000), max_calls=16, max_depth=1)

    def test_unsplittable_row_holds_even_when_original_ratio_fits(self):
        with self.assertRaisesRegex(IsolatedCorePlanError, "NO_SAFE_BOUNDARY"):
            plan_isolated_core_r6(HEAD + "one dense row", budget(3963),
                measure=Mock(side_effect=AssertionError), max_calls=16, max_depth=3)

    def test_failed_measurement_not_retried(self):
        count = Mock(side_effect=TimeoutError)
        with self.assertRaises(TimeoutError):
            plan_isolated_core_r6(HEAD + "".join(ROWS), budget(7200),
                measure=count, max_calls=16, max_depth=3)
        count.assert_called_once()

    def test_plan_route_drift_holds(self):
        with self.assertRaisesRegex(IsolatedCorePlanError, "DRIFT"):
            plan_isolated_core_r6(HEAD + "".join(ROWS), budget(7200),
                measure=lambda _: budget(3000, route="new"), max_calls=16, max_depth=3)

    def test_prechat_exact_recount_required(self):
        b = budget(3715)
        self.assertEqual(recheck_isolated_core_completion(b, budget(3715)), 3715)
        for fresh in (budget(3716), budget(3715, route="new"),
                      budget(3715, window=9000), budget(3715, safety=.09),
                      budget(3715, ratio=.30), replace(b, enable_thinking=True)):
            with self.subTest(fresh=fresh), self.assertRaisesRegex(IsolatedCorePlanError, "DRIFT"):
                recheck_isolated_core_completion(b, fresh)

    def test_prechat_unsafe_even_with_identical_snapshot(self):
        b = budget(3963)
        with self.assertRaisesRegex(IsolatedCorePlanError, "OUTPUT_UNVERIFIED"):
            recheck_isolated_core_completion(b, b)


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Settings(_env_file=None, llm_model="fixture", vlm_model="fixture",
            llm_api_key="", vlm_api_key="", llm_base_url="https://fixture.invalid",
            vlm_base_url="https://fixture.invalid", ai_request_timeout_seconds=1,
            analysis_ai_request_timeout_seconds=1, analysis_llm_enable_thinking=False,
            analysis_max_vlm_pages=5, analysis_vlm_table_banding_enabled=False)
        self.llm = OpenAICompatibleLLMProvider(self.cfg)
        self.vlm = OpenAICompatibleVLMProvider(self.cfg)
        self.events = []
        self.trace = IsolatedTrace(lambda tag, row: self.events.append((tag, row)))
        # All HTTP transport is patched before any provider call.
        client = patch("app.ai.providers.openai_compat.httpx.Client")
        self.post = client.start().return_value.__enter__.return_value.post
        self.addCleanup(client.stop)

    def response(self, prompt=1886, completion=2210, reason="stop", content="PRIVATE", **extra):
        data = {"model": "PRIVATE", "choices": [
            {"finish_reason": reason, "message": {"content": content}}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                      "total_tokens": prompt + completion}}
        data.update(extra)
        self.post.return_value = httpx.Response(200, json=data)

    def vision(self, page=2):
        return self.trace.wrap("vlm", self.vlm.transcribe_image)(
            image_bytes=b"PRIVATE", log_context={"page_no": page})

    def core(self, n=3715, limit=3715, idx=5):
        return self.trace.wrap("core", self.llm.complete_json)(
            system_prompt="PRIVATE", user_prompt="PRIVATE", max_completion_tokens=limit,
            log_context={"chunk_index": idx, "prompt_tokens": n,
                         "max_completion_tokens": limit, "safety_margin": 655})

    def test_r51_vlm_first_truncation_prevents_any_later_http(self):
        self.response(*VLM_USAGE[0], reason="length")
        with self.assertRaises(IsolatedProviderStop):
            self.vision()
        with self.assertRaises(IsolatedProviderStop):
            self.vision(3)
        with self.assertRaises(IsolatedProviderStop):
            self.core()
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.trace.first["planned_page_no"], 2)
        self.assertEqual(self.trace.first["error_type"], "AIResponseTruncatedError")
        self.assertEqual(self.trace.first["total_tokens"], 4096)
        self.assertEqual([x for x, _ in self.events], ["ISOLATED_CALL_BEGIN", "ISOLATED_FIRST_FAILURE"])
        self.assertNotIn("PRIVATE", json.dumps(self.events))

    def test_length_even_if_content_missing(self):
        self.response(reason="length", content=None)
        with self.assertRaises(IsolatedProviderStop):
            self.vision()
        self.assertEqual(self.trace.first["error_type"], "AIResponseTruncatedError")

    def test_synthetic_five_complete_vlm_receipts(self):
        for page, (n, out) in enumerate(VLM_USAGE, 2):
            self.response(n, out, reason="stop")
            self.assertEqual(self.vision(page), "PRIVATE")
        self.assertEqual(self.post.call_count, 5)
        self.assertIsNone(self.trace.first)

    def test_new_core_limit_passed_to_http(self):
        self.response(3715, 2048, reason="stop", content='{"ok": true}')
        self.assertEqual(self.core(), {"ok": True})
        self.assertEqual(self.post.call_args.kwargs["json"]["max_completion_tokens"], 3715)
        self.assertEqual(self.events[-1][1]["planned_max_completion_tokens"], 3715)

    def test_new_budget_does_not_override_actual_length(self):
        self.response(3715, 2048, reason="length", content='{"ok": true}')
        with self.assertRaises(IsolatedProviderStop):
            self.core()
        self.assertEqual(self.trace.first["error_type"], "AIResponseTruncatedError")
        with self.assertRaises(IsolatedProviderStop):
            self.core()
        self.assertEqual(self.post.call_count, 1)

    def test_unknown_finish_reason(self):
        self.response(reason=None)
        with self.assertRaises(IsolatedProviderStop):
            self.vision()
        self.assertEqual(self.trace.first["finish_reason"], "unknown")

    def test_content_filter_not_complete(self):
        self.response(reason="content_filter")
        with self.assertRaises(IsolatedProviderStop):
            self.vision()
        self.assertEqual(self.trace.first["error_type"], "AIResponseValidationError")

    def test_inconsistent_usage(self):
        self.response(usage={"prompt_tokens": 1886, "completion_tokens": 2210, "total_tokens": 1})
        with self.assertRaises(IsolatedProviderStop):
            self.vision()
        self.assertEqual(self.trace.first["error_type"], "AIResponseValidationError")

    def test_missing_usage(self):
        self.response(usage=None)
        with self.assertRaises(IsolatedProviderStop):
            self.vision()
        self.assertIsNone(self.trace.first["prompt_tokens"])

    def test_prompt_recount_mismatch(self):
        self.response(3716, 200, content="{}")
        with self.assertRaises(IsolatedProviderStop):
            self.core()
        self.assertEqual(self.trace.first["error_type"], "AIResponseValidationError")

    def test_completion_above_requested_cap(self):
        self.response(3715, 3716, content="{}")
        with self.assertRaises(IsolatedProviderStop):
            self.core()
        self.assertEqual(self.trace.first["error_type"], "AIResponseValidationError")

    def test_empty_vlm(self):
        self.response(content="  ")
        with self.assertRaises(IsolatedProviderStop):
            self.vision()
        self.assertEqual(self.trace.first["error_type"], "AIResponseValidationError")

    def test_malformed_root_not_salvaged(self):
        self.response(3715, 700, content='{"root": {"nested": "PRIVATE"}')
        with self.assertRaises(IsolatedProviderStop):
            self.core()
        self.assertEqual(self.trace.first["error_type"], "AIResponseValidationError")

    def test_duplicate_json_member_not_silently_discarded(self):
        self.response(3715, 700, content='{"x": 1, "x": 2}')
        with self.assertRaises(IsolatedProviderStop):
            self.core()

    def test_valid_fenced_root(self):
        self.response(3715, 700, content='```json\n{"x": 1}\n```')
        self.assertEqual(self.core(), {"x": 1})

    def test_non_isolated_vlm_legacy_contract_unchanged(self):
        self.response(reason="length", content="PRIVATE")
        self.assertEqual(self.vlm.transcribe_image(image_bytes=b"fixture"), "PRIVATE")
        self.assertEqual(self.events, [])

    def test_source_builder_terminates_without_partial_bundle(self):
        # First image page succeeds; next page truncates. No raw source is
        # persisted or returned, and a third document cannot trigger Chat.
        self.response(1886, 100, content="synthetic row")
        ok = self.post.return_value
        self.response(1886, 2210, reason="length")
        self.post.side_effect = [ok, self.post.return_value]
        wrapper = SimpleNamespace(transcribe_image=self.trace.wrap("vlm", self.vlm.transcribe_image))
        builder = AnalysisSourceBuilder(Mock(), settings=self.cfg, vlm=wrapper)
        builder._download = Mock(return_value=b"synthetic image")
        doc = DocumentSnapshot(
            id=UUID(int=1), original_filename="synthetic.png", extension="png",
            mime_type="image/png", storage_key="fixture", preview_storage_key=None,
            document_type_code="DOC-PROFILE", document_type_name=None, version_no=1,
            person_id=UUID(int=2), pages=[PageSnapshot(i, None, None) for i in (1, 2, 3)])
        with self.assertRaises(IsolatedProviderStop):
            builder.build([doc])
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(self.trace.first["planned_page_no"], 2)

    def test_table_band_stop_without_required_rows_holds_no_fallback(self):
        self.response(content="one unstructured cell")
        wrapper = SimpleNamespace(transcribe_image=self.trace.wrap("vlm", self.vlm.transcribe_image))
        builder = AnalysisSourceBuilder(Mock(), settings=self.cfg, vlm=wrapper,
                                        isolated_trace=self.trace)
        page = Mock()
        page.get_pixmap.return_value.tobytes.return_value = b"fixture"
        bands = [SimpleNamespace(clip=None, first_row=1, last_row=2),
                 SimpleNamespace(clip=None, first_row=3, last_row=4)]
        with patch("app.modules.analysis.source_builder.detect_table_row_bands", return_value=bands):
            with self.assertRaisesRegex(IsolatedProviderStop, "VLM_STRUCTURE_UNVERIFIED"):
                builder._try_transcribe_table_bands(page, log_context={"page_no": 2}, remaining_calls=2)
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.events[-1][0], "ISOLATED_VLM_QUALITY_HOLD")
        self.assertIsNone(self.trace.first)
        with self.assertRaises(IsolatedProviderStop):
            self.vision()
        self.assertEqual(self.post.call_count, 1)

    def test_table_band_fallback_cannot_swallow_terminal_stop(self):
        self.response(reason="length")
        wrapper = SimpleNamespace(transcribe_image=self.trace.wrap("vlm", self.vlm.transcribe_image))
        builder = AnalysisSourceBuilder(Mock(), settings=self.cfg, vlm=wrapper)
        page = Mock()
        page.get_pixmap.return_value.tobytes.return_value = b"fixture"
        bands = [SimpleNamespace(clip=None, first_row=1, last_row=2),
                 SimpleNamespace(clip=None, first_row=3, last_row=4)]
        with patch("app.modules.analysis.source_builder.detect_table_row_bands", return_value=bands):
            with self.assertRaises(IsolatedProviderStop):
                builder._try_transcribe_table_bands(page, log_context={"page_no": 2}, remaining_calls=2)
        self.assertEqual(self.post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
