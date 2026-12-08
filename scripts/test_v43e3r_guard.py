"""Synthetic admission checks; no Docker, GPU, DB or AI calls."""
import datetime as dt
import unittest
from unittest.mock import Mock

import v43e3r_guard as g


class GuardTest(unittest.TestCase):
    def test_spike_allowed(self):
        self.assertTrue(g.acceptable([(100,), (0,), (0,), (0,), (0,), (0,), (0,)]))

    def test_two_spikes_and_average(self):
        self.assertFalse(g.acceptable([(90,), (90,), (0,), (0,), (0,), (0,), (0,)]))
        self.assertFalse(g.acceptable([(31,)] * 7))

    def test_each_gpu_independent(self):
        self.assertFalse(g.acceptable([(0, 31)] * 7))

    def test_target_gpu_only(self):
        self.assertEqual(g.gpu_values("GPU-a, 0\nGPU-b, 100", ("GPU-a",)), (0,))
        for raw in ("GPU-b, 0", "GPU-a, N/A", "GPU-a, 0\nGPU-a, 0"):
            with self.assertRaises(g.Blocked):
                g.gpu_values(raw, ("GPU-a",))

    def test_time_window(self):
        now = [0]
        def sleep(n):
            now[0] += n
        sample = Mock(return_value=("id", (0,)))
        g.observe(sample, clock=lambda: now[0], sleep=sleep)
        self.assertEqual(sample.call_count, 7)
        self.assertEqual(now[0], 30)

    def test_bounded_busy(self):
        now = [0]
        def sleep(n):
            now[0] += n
        sample = Mock(side_effect=g.Blocked("GATEWAY_BUSY"))
        with self.assertRaisesRegex(g.Blocked, "GUARD_TIMEOUT"):
            g.observe(sample, clock=lambda: now[0], sleep=sleep)
        self.assertEqual(now[0], 300)
        self.assertEqual(sample.call_count, 60)

    def test_identity_change(self):
        now = [0]
        def sleep(n):
            now[0] += n
        with self.assertRaisesRegex(g.Blocked, "DEPLOYMENT_CHANGED"):
            g.observe(Mock(side_effect=[("a", (0,)), ("b", (0,))]),
                      clock=lambda: now[0], sleep=sleep)

    def test_busy_resets_window(self):
        now = [0]
        def sleep(n):
            now[0] += n
        sample = Mock(side_effect=[("id", (0,))]*6 + [g.Blocked("GATEWAY_BUSY")]
                      + [("id", (0,))]*7)
        g.observe(sample, clock=lambda: now[0], sleep=sleep)
        self.assertEqual(sample.call_count, 14)

    def test_strict_zero(self):
        self.assertTrue(g.zero(0))
        for value in (False, None, "0", 0.0, 1):
            self.assertFalse(g.zero(value))

    def test_metrics_freshness(self):
        now = dt.datetime(2026, 12, 8, tzinfo=dt.timezone.utc)
        m = dict(deployment_id="id", availability="AVAILABLE", runtime_status="RUNNING",
                 retired_at=None, source="VLLM_PROMETHEUS",
                 runtime_instance={"container_id": "c", "started_at": "start"}, sampled_at=now.isoformat(),
                 num_requests_running=0, num_requests_waiting=0, kv_cache_usage_ratio=0.7)
        g.metrics({"items": [m]}, "id", "c", "start", now)
        for patch in (dict(sampled_at=(now-dt.timedelta(seconds=61)).isoformat()),
                      dict(num_requests_waiting=1), dict(kv_cache_usage_ratio=0.71),
                      dict(runtime_instance={"container_id": "other", "started_at": "start"}),
                      dict(runtime_instance={"container_id": "c", "started_at": "old"}),
                      dict(availability="UNAVAILABLE"), dict(num_requests_running=None)):
            with self.assertRaises(g.Blocked):
                g.metrics({"items": [dict(m, **patch)]}, "id", "c", "start", now)


if __name__ == "__main__":
    unittest.main()
