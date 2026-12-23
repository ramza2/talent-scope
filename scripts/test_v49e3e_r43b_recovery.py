"""Offline recovery regression. No real Docker, network, marker or AI calls."""
from copy import deepcopy
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error
import urllib.request

import test_v49e3b_call_guard as f
import test_v49e3d_shared as fixtures
import v49e1r4_guard as r4
import v49e1r5_shadow as r5
import v49e1r5_fast as fast
import v49e3b_call_guard as g
import v49e3e_r43b_recovery as rec

A, B = g.ALIASES
DETAIL = dict(schema="RUNTIME_DOCKER_READ_V1", phase="BEFORE", operation="LIST",
              kind="READ_TIMEOUT", exception_type="ReadTimeout", recoverable=True)
FAULT = dict(error_code="DOCKER_ERROR", docker_read_fault=DETAIL)


def timeout(alias=A):
    return rec.PairReadTimeout({alias: rec.ReadTimeoutCandidate("BEFORE", "LIST")})


class ReaderTests(unittest.TestCase):
    def run_reader(self, status=502, details=DETAIL, *, url=None, raw=None):
        target = r5.ORIGIN + "/internal/v1/deployments/" + f.DEPS[0] + "/runtime-metrics"
        body = raw if raw is not None else json.dumps({"error": {
            "code": "DOCKER_ERROR", "message": "SECRET", "details": details}}).encode()
        opener = Mock()
        opener.open.side_effect = urllib.error.HTTPError(
            url or target, status, "SECRET", {}, io.BytesIO(body))
        cfg = SimpleNamespace(get_settings=lambda: SimpleNamespace(node_agent_token="SECRET"))
        modules = {"app": SimpleNamespace(), "app.core": SimpleNamespace(),
                   "app.core.config": cfg}
        out = io.StringIO()
        with patch.dict(sys.modules, modules), patch.object(sys, "argv", ["-", r5.ORIGIN, f.DEPS[0]]), \
             patch("socket.getaddrinfo", return_value=[(0, 0, 0, "", ("172.17.0.1", 8100))]), \
             patch.object(urllib.request, "build_opener", return_value=opener), redirect_stdout(out):
            exec(compile(r5.reader(rec.ReadOnlyR4(r4)), "<synthetic_reader>", "exec"), {})
        self.assertNotIn("SECRET", out.getvalue())
        req = opener.open.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.full_url, target)
        return json.loads(out.getvalue())

    def test_exact_502(self):
        self.assertEqual(self.run_reader(), FAULT)

    def test_after_version(self):
        details = dict(DETAIL, phase="AFTER", operation="VERSION")
        self.assertEqual(self.run_reader(details=details)["docker_read_fault"], details)

    def test_legacy(self):
        self.assertEqual(self.run_reader(details={}), {"error_code": "DOCKER_ERROR"})

    def test_unclassified_and_unknown_fields(self):
        for d in [dict(DETAIL, kind="UNCLASSIFIED"), dict(DETAIL, recoverable=False),
                  dict(DETAIL, recoverable=1), dict(DETAIL, operation="NORMALIZE"),
                  dict(DETAIL, extra="SECRET"), dict(DETAIL, schema="UNKNOWN"),
                  dict(DETAIL, exception_type="TimeoutError"), dict(DETAIL, phase="UNKNOWN")]:
            with self.subTest(d=d):
                self.assertEqual(self.run_reader(details=d), {"error_code": "DOCKER_ERROR"})

    def test_wrong_status_or_origin(self):
        for kw in [{"status": 503}, {"url": "http://other.test/metrics"}]:
            self.assertEqual(self.run_reader(**kw), {"error_code": "DOCKER_ERROR"})

    def test_malformed_overlarge_or_duplicate(self):
        for raw in [b"{", b"x"*65537, b'{"error":{"code":"DOCKER_ERROR","code":"DOCKER_ERROR"}}']:
            self.assertEqual(self.run_reader(raw=raw), {"error_code": "AGENT_HTTP_ERROR"})

    def test_200_payload_cannot_smuggle_fault(self):
        target = r5.ORIGIN + "/internal/v1/deployments/" + f.DEPS[0] + "/runtime-metrics"
        response = Mock(status=200)
        response.geturl.return_value = target
        response.read.return_value = json.dumps(FAULT).encode()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        cfg = SimpleNamespace(get_settings=lambda: SimpleNamespace(node_agent_token="SECRET"))
        out = io.StringIO()
        with patch.dict(sys.modules, {"app": SimpleNamespace(), "app.core": SimpleNamespace(),
                                      "app.core.config": cfg}), \
             patch.object(sys, "argv", ["-", r5.ORIGIN, f.DEPS[0]]), \
             patch("socket.getaddrinfo", return_value=[(0, 0, 0, "", ("172.17.0.1", 8100))]), \
             patch.object(urllib.request, "build_opener", return_value=Mock(open=Mock(return_value=response))), \
             redirect_stdout(out):
            exec(compile(r5.reader(rec.ReadOnlyR4(r4)), "<synthetic_reader>", "exec"), {})
        self.assertNotIn("docker_read_fault", json.loads(out.getvalue()))

    def test_direct_gate_preserves_timeout_and_original(self):
        view = rec.ReadOnlyR4(r4)
        with self.assertRaises(rec.ReadTimeoutCandidate):
            view.direct(FAULT, {}, 0, 1, 0)
        with self.assertRaisesRegex(r4.Blocked, "DIRECT_TIMEOUT"):
            view.direct(FAULT, {}, 0, 9, 0)
        with self.assertRaisesRegex(r4.Blocked, "DOCKER_ERROR"):
            r4.direct(FAULT, {}, 0, 1, 0)
        with self.assertRaisesRegex(r4.Blocked, "DOCKER_ERROR"):
            view.direct(dict(FAULT, extra=True), {}, 0, 1, 0)


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.c = f.Clock()
        self.marker = f.FakeMarker()
        self.io = f.FakeIO(self.c)
        self.io.loads = [1, 0]
        self.io.priority = None
        base = g.TargetObserver(fast, r5, r4, self.io, "fixture-source", self.marker,
                                clock=self.c.mono, wall=self.c.wall)
        early = base.observe(A, self.c.t+45)
        base.observe(B, self.c.t+45)
        self.identity = deepcopy(base.identity_pin)
        self.last = base.fast.last.copy()
        self.ob = rec.RecoveryObserver(fast, r5, r4, self.io, "fixture-source", self.marker,
                      expected_identity=self.identity, expected_key=f.KEY,
                      key_hash=sha256(f.KEY.encode()).hexdigest(), last=self.last,
                      clock=self.c.mono, wall=self.c.wall)
        self.pin = dict(services=self.identity["services"], service_instances=self.identity["instances"],
                        routes={a: {k: v for k,v in route.items() if k != "gpus"}
                                for a, route in self.identity["routes"].items()})
        self.assertTrue(g.evaluate(early.sample, A).ready)

    def inject(self, fault=FAULT, after=None):
        orig = self.io.cmd
        def command(end, *args, stdin=None):
            if stdin and 'out["capacity"]' in stdin:
                self.io.scrapes.append(f.DEPS.index(args[-1]))
                self.c.advance(2)
                if after: after()
                return json.dumps(fault)
            return orig(end, *args, stdin=stdin)
        return patch.object(self.io, "cmd", side_effect=command)

    def test_verified_fault_requires_post_identity_and_no_retry(self):
        n = len(self.io.scrapes)
        with self.inject(), self.assertRaises(rec.ReadTimeoutCandidate):
            self.ob.observe(A, self.c.t+45)
        self.assertEqual(self.io.scrapes[n:], [0])
        self.assertEqual(self.ob.fast.last, self.last)
        self.assertTrue(g.evaluate(self.ob.observe(A, self.c.t+45).sample, A).ready)

    def test_legacy_no_recovery(self):
        with self.inject({"error_code": "DOCKER_ERROR"}), self.assertRaises(r4.Blocked):
            self.ob.observe(A, self.c.t+45)

    def test_identity_drift_wins(self):
        with self.inject(after=lambda: setattr(self.io, "after_started", "2026-12-16T02:00:00Z")), \
             self.assertRaisesRegex(g.Hold, "DEPLOYMENT_CHANGED"):
            self.ob.observe(A, self.c.t+45)

    def test_policy_drift_wins(self):
        with self.inject(after=lambda: setattr(self.io, "after_limit", 2)), \
             self.assertRaisesRegex(g.Hold, "CLIENT_POLICY_CHANGED"):
            self.ob.observe(A, self.c.t+45)

    def test_client_key_drift_wins(self):
        with self.inject(after=lambda: setattr(self.io, "key", "another")), \
             self.assertRaisesRegex(g.Hold, "CLIENT_CHANGED"):
            self.ob.observe(A, self.c.t+45)

    def test_client_busy_wins(self):
        self.io.count = 1
        with self.inject(), self.assertRaisesRegex(g.Hold, "CLIENT_POLICY_CHANGED"):
            self.ob.observe(A, self.c.t+45)

    def test_marker_wins(self):
        self.marker.block_at = self.marker.checks+2
        with self.inject(), self.assertRaisesRegex(g.Hold, "EXECUTION_MARKER_CHANGED"):
            self.ob.observe(A, self.c.t+45)

    def test_replayed_stamp_still_blocked_after_fault(self):
        with self.inject(), self.assertRaises(rec.ReadTimeoutCandidate):
            self.ob.observe(A, self.c.t+45)
        self.io.replay=True
        with self.assertRaisesRegex(r4.Blocked, "DIRECT_STALE_OR_REPLAYED"):
            self.ob.observe(A, self.c.t+45)

    def test_integrated_run_final_fault_then_fresh(self):
        # Both observers execute the existing Fast/R5 fixture transport,
        # not just the abstract state machine. A fake R4 marker checks only.
        self.marker.path = Path("e3e-r4-execution-consumed")
        self.marker.expected = None
        other_io = f.FakeIO(self.c)
        other_io.loads = [1, 0]
        other_io.priority = None
        other = rec.RecoveryObserver(fast, r5, r4, other_io, "fixture-source", self.marker,
                 expected_identity=self.identity, expected_key=f.KEY,
                 key_hash=sha256(f.KEY.encode()).hexdigest(), last=self.last,
                 clock=self.c.mono, wall=self.c.wall)
        original = self.io.cmd
        failed = []

        def command(end, *args, stdin=None):
            if stdin and 'out["capacity"]' in stdin and not failed:
                failed.append(True)
                self.c.advance(2)
                return json.dumps(FAULT)
            return original(end, *args, stdin=stdin)

        safety = Mock()
        with patch.object(r5, "SOURCE_SHA", sha256(b"fixture-source").hexdigest()), \
             patch.object(self.io, "cmd", side_effect=command):
            pair, state = rec.run_final({A: self.ob, B: other}, self.pin, self.io.worker,
                self.io.redis, self.marker, safety, early_spent=8, stage_start=self.c.t,
                clock=self.c.mono, sleep=self.c.advance, emit=lambda _: None)
        self.assertEqual(state["recoveries"], 1)
        self.assertEqual(state["round"], 2)
        self.assertEqual(len(other_io.scrapes), 9)
        self.assertGreater(state["last"][A], self.last[A])
        self.assertGreater(state["last"][B], self.last[B])
        self.assertGreaterEqual(state["precall_remaining"], 60)
        rec.verify_candidate_fresh(pair, state, self.marker, clock=self.c.mono)
        safety.assert_called_once()

    def test_pair_both_faults_one_candidate(self):
        err = rec.ReadTimeoutCandidate("BEFORE", "LIST")
        self.check_pair(err, err, rec.PairReadTimeout)

    def test_fatal_peer_not_hidden(self):
        self.check_pair(rec.ReadTimeoutCandidate("AFTER", "VERSION"),
                        r4.Blocked("DOCKER_ERROR"), r4.Blocked)

    def test_stale_peer_not_hidden(self):
        ob = fixtures.pair(self.c.t)[B]
        ob.observed_mono -= 11
        self.check_pair(rec.ReadTimeoutCandidate("BEFORE", "LIST"), ob, g.Hold, "STALE")

    def test_invalid_capacity_peer_not_hidden(self):
        ob = fixtures.pair(self.c.t)[B]
        ob.sample["models"][B]["capacity"] = 2
        self.check_pair(rec.ReadTimeoutCandidate("BEFORE", "LIST"), ob, g.Hold, "CAPACITY")

    def test_policy_peer_not_hidden(self):
        ob = fixtures.pair(self.c.t)[B]
        ob.sample["policy"] = f.policy(limit=2, priority=None)
        self.check_pair(rec.ReadTimeoutCandidate("BEFORE", "LIST"), ob, g.Hold, "CLIENT_POLICY")

    def check_pair(self, first, second, error, code=None):
        objects = {}
        for alias, result in zip(g.ALIASES, (first, second)):
            o = Mock(identity_pin=self.identity)
            if isinstance(result, Exception):
                o.observe.side_effect = result
            else:
                o.observe.return_value = result
            objects[alias] = o
        with self.assertRaises(error) as cm:
            rec.read_pair(objects, self.pin, self.io.worker, self.io.redis,
                          self.c.t+45, clock=self.c.mono)
        if code:
            self.assertIn(code, str(cm.exception))
        for o in objects.values():
            o.observe.assert_called_once()


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.c = f.Clock()
        self.marker = f.FakeMarker()
        self.safety = Mock()
        self.calls = []
        self.logs = []
        self.events = {}
        self.cost = 1

    def read(self, deadline):
        self.calls.append(deadline)
        self.c.advance(self.cost)
        event = self.events.get(len(self.calls))
        if isinstance(event, Exception):
            raise event
        return fixtures.pair(self.c.t, llm=2 if event=="busy" else 1)

    def run_window(self, early=8, start=None):
        return rec.final_window(self.read, self.marker, self.safety, early_spent=early,
                  stage_start=self.c.t if start is None else start,
                  clock=self.c.mono, sleep=self.c.advance, emit=self.logs.append)

    def test_normal_7_and_final(self):
        _, s = self.run_window()
        self.assertEqual(len(self.calls), 8)
        self.assertEqual(s["recoveries"], 0)
        self.assertEqual(s["spent"], 46)
        self.assertEqual(s["precall_remaining"], 254)
        self.safety.assert_called_once()

    def test_seventh_fault_requires_seven_fresh(self):
        self.events[7] = timeout()
        _, s = self.run_window()
        self.assertEqual(len(self.calls), 15)
        self.assertEqual(s["recoveries"], 1)
        self.assertEqual(s["round"], 2)
        self.safety.assert_called_once()
        self.assertEqual(sum("R43B_METRICS_REFRESH" in l for l in self.logs), 1)
        self.assertIn('"streak": 0', next(l for l in self.logs if "METRICS_REFRESH" in l))

    def test_final_fault_requires_seven_and_safety_again(self):
        self.events[8] = timeout(B)
        _, s = self.run_window()
        self.assertEqual(len(self.calls), 16)
        self.assertEqual(s["round"], 2)
        self.assertEqual(self.safety.call_count, 2)

    def test_busy_final_refresh_independent_of_fault(self):
        self.events[8] = "busy"
        self.events[9] = timeout()
        _, state = self.run_window()
        self.assertEqual(len(self.calls), 17)
        self.assertEqual(state["round"], 3)
        self.assertEqual(state["recoveries"], 1)
        self.assertEqual(self.safety.call_count, 2)

    def test_second_fault_holds(self):
        self.events.update({2: timeout(), 5: timeout(B)})
        with self.assertRaisesRegex(g.Hold, "RECOVERY_EXHAUSTED"):
            self.run_window()
        self.assertEqual(len(self.calls), 5)
        self.safety.assert_not_called()

    def test_unclassified_immediate_hold(self):
        self.events[7] = r4.Blocked("DOCKER_ERROR")
        with self.assertRaisesRegex(r4.Blocked, "DOCKER_ERROR"):
            self.run_window()
        self.assertEqual(len(self.calls), 7)
        self.safety.assert_not_called()

    def test_no_recovery_for_safety_failure(self):
        self.safety.side_effect = timeout()
        with self.assertRaises(rec.PairReadTimeout):
            self.run_window()
        self.assertEqual(len(self.calls), 7)
        self.assertFalse(any("REFRESH" in l for l in self.logs))

    def test_no_budget_extension_by_timeout(self):
        self.cost = 20
        self.events[2] = timeout()
        with self.assertRaises(g.Hold):
            self.run_window(early=179)
        self.assertTrue(all(d <= 161 for d in self.calls))

    def test_reserve_includes_setup(self):
        with self.assertRaises(g.Hold):
            self.run_window(early=179, start=self.c.t-50)
        self.assertTrue(all(d <= 111 for d in self.calls))

    def test_expired_recheck_not_recoverable(self):
        def safety(round_id, expiry):
            self.c.advance(expiry-self.c.t-0.5)
        self.safety.side_effect = safety
        self.events[8] = timeout()
        with self.assertRaisesRegex(g.Hold, "OBSERVATION_TIMEOUT"):
            self.run_window()
        self.assertEqual(len(self.calls), 8)

    def test_marker_change_after_fault(self):
        self.events[1] = timeout()
        self.marker.block_at = 2
        with self.assertRaisesRegex(g.Hold, "EXECUTION_MARKER_CHANGED"):
            self.run_window()
        self.assertEqual(len(self.calls), 1)

    def test_fresh_handoff(self):
        pair, state = self.run_window()
        rec.verify_candidate_fresh(pair, state, self.marker, clock=self.c.mono)
        self.c.advance(5)
        with self.assertRaisesRegex(g.Hold, "SHARED_EXPIRED"):
            rec.verify_candidate_fresh(pair, state, self.marker, clock=self.c.mono)

    def test_invalid_early_budget(self):
        for early in (0, 180, 301, float("nan"), True):
            with self.assertRaises(g.Hold):
                self.run_window(early=early)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
