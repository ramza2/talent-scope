"""Shared admission regression. No subprocess launches, markers or requests."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_v49e3b_call_guard as f
import v49e3d_shared as s
import v49e3d_e2 as wrapper
import v49e3d_isolated_gate as gate
from test_v49e3d_isolated_gate import Observer, PIN

A, B = f.LLM, f.VLM


def pair(now=100, llm=1, vlm=0):
    return {a: s.g.Observation(a, f.sample(a, n=n, other_n=other, pol=f.policy(priority=None)), now)
            for a, n, other in [(A, llm, vlm), (B, vlm, llm)]}


class SharedTests(unittest.TestCase):
    def test_r2_boundary(self):
        self.assertFalse(s.assess(pair(), 100))
        self.assertFalse(s.r4.acceptable([[100, 0]]*7))
        self.assertEqual(s.assess(pair(llm=2), 100), {"TARGET_GATEWAY_BUSY", "TARGET_RUNTIME_BUSY"})

    def test_vlm_busy(self):
        self.assertIn("TARGET_RUNTIME_BUSY", s.assess(pair(vlm=1), 100))

    def test_peer_after_full(self):
        p = pair()
        p[B].sample["models"][A]["after"] = f.counts(2)
        self.assertEqual(s.assess(p, 100), {"TARGET_GATEWAY_BUSY"})

    def test_joint_age(self):
        p = pair()
        p[A].sample["models"][A]["age_seconds"] = 4
        self.assertFalse(s.assess(p, 106))
        with self.assertRaisesRegex(s.g.Hold, "STALE"):
            s.assess(p, 106.001)

    def test_policy(self):
        for value in (None, 2):
            p = pair()
            p[A].sample["policy"] = f.policy(limit=value, priority=None)
            with self.assertRaisesRegex(s.g.Hold, "CLIENT_POLICY"):
                s.assess(p, 100)

    def test_capacity_and_metrics(self):
        for field, value in (("capacity", 3), ("age_seconds", -1), ("scrape_seconds", 9)):
            p = pair()
            p[A].sample["models"][A][field] = value
            with self.assertRaises(s.g.Hold):
                s.assess(p, 100)

    def test_streak_resets(self):
        c = f.Clock()
        calls = []

        def read(deadline):
            calls.append(c.t)
            return pair(c.t, llm=2 if len(calls) == 3 else 1)

        s.window(read, f.FakeMarker(), 180, 7, c.mono, c.advance)
        self.assertEqual(len(calls), 10)

    def test_expiry(self):
        c = f.Clock()
        with self.assertRaisesRegex(s.g.Hold, "SHARED_TIMEOUT"):
            s.window(lambda _: pair(c.t, llm=2), f.FakeMarker(), 145, 1, c.mono, c.advance)
        self.assertEqual(c.t, 145)

    def test_marker_change(self):
        marker = f.FakeMarker()
        marker.block_at = 2
        with self.assertRaisesRegex(s.g.Hold, "EXECUTION_MARKER_CHANGED"):
            s.window(lambda _: pair(), marker, 150, 1, lambda: 100)

    def test_budget_carried_into_real_session(self):
        r = gate.Run(PIN)
        r.rendered = True
        ob = Observer()
        ob.preflight_seconds = 299.0
        with patch.object(r, "_pump") as pump, self.assertRaisesRegex(s.g.Hold, "INCOMPLETE"):
            r.serve(ob, io.BytesIO(), io.BytesIO(), None)
        self.assertEqual(pump.call_args.args[0].waited, 299)

    def test_exhausted(self):
        r = gate.Run(PIN)
        r.rendered = True
        ob = Observer()
        ob.preflight_seconds = 300.0
        with patch.object(r, "_pump") as pump, self.assertRaisesRegex(s.g.Hold, "WAIT_BUDGET"):
            r.serve(ob, io.BytesIO(), io.BytesIO(), None)
        pump.assert_not_called()

    def test_stages(self):
        with tempfile.TemporaryDirectory() as d, contextlib.ExitStack() as stack:
            tmp = Path(d)
            clock = f.Clock()
            def transport(*_):
                io = f.FakeIO(f.Clock())
                io.c.t = clock.t
                io.priority = None
                io.loads = [1, 0]
                return io
            io1 = transport()
            live = s.fast.make_live(s.r5, s.r4, io1, "fixture", tmp/"absent",
                                    clock=io1.c.mono, wall=io1.c.wall)
            ident, _ = live.identity(120, f.KEY, "fixture")
            pin = dict(services=ident["services"], service_instances=ident["instances"],
                       routes={a: {k:v for k,v in r.items() if k != "gpus"}
                               for a,r in ident["routes"].items()})
            (tmp/"node-pin.json").write_text(json.dumps(pin))
            (tmp/"guard.py").write_bytes(b"fixture")
            (tmp/"source.py").write_bytes(b"fixture")
            original = s.g.TargetObserver
            def observer(fast, r5, r4, io, *args, **kw):
                return original(fast, r5, r4, io, *args, **kw, clock=io.c.mono, wall=io.c.wall)
            def window(read, marker, end, count):
                def tick(deadline):
                    result = read(deadline)
                    clock.t = max(o.observed_mono for o in result.values())
                    return result
                def pause(t):
                    clock.advance(t)
                    for ob in instances:
                        ob.clock.__self__.advance(t)
                return original_window(tick, marker, end, count, clock.mono, pause)
            instances = []
            def make(*a, **kw):
                ob = observer(*a, **kw)
                instances.append(ob)
                return ob
            original_window = s.window
            for obj, name, value in [(s, "history", lambda _: None), (s.r4, "load_transport", transport),
                (s.g, "TargetObserver", make), (s, "window", window),
                (s.r5, "SOURCE_SHA", s.hashlib.sha256(b"fixture").hexdigest()),
                (s.r4, "LEGACY_BLOB", s.fast.git_blob(b"fixture")),
                (s.time, "monotonic", clock.mono)]:
                stack.enter_context(patch.object(obj, name, value))
            for stage in s.STAGES:
                result = s.transition(tmp, stage, io1.worker, io1.redis, PIN, tmp, f.KEY)
            state = result[0]
            self.assertEqual(state["identity"], ident)
            self.assertGreater(state["spent"], 30)
            self.assertTrue(all(state["last"].values()))
            clock.advance(5)
            with self.assertRaisesRegex(s.g.Hold, "RECHECK_EXPIRED"):
                s.transition(tmp, "handoff", io1.worker, io1.redis, PIN, tmp, f.KEY)

    def test_source_pin(self):
        self.assertEqual(s.hashlib.sha256(Path(s.__file__).read_bytes()).hexdigest(),
                         wrapper.SHARED_SHA)
        with self.assertRaises(ValueError):
            wrapper.integrate_shared(b"unknown")

    def test_r2_receipt_not_a_grant(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)/"e3d.r2.OhuWWkss"
            folder.mkdir()
            (folder/"fixture.log").write_text("E3DR2_FIXTURE: PASS\n"
                "E3D_DOCKER_EXEC_PIPE_PASS (LLM, VLM, 429; fake only)\n"
                + "SYNTHETIC_LOAD_CHECK PASS\n"*6)
            lines = ["EARLY_GATEWAY_MODEL_BLOCKER: "+json.dumps(dict(
                attempt=i, model=A, reason="GATEWAY_BUSY")) for i in range(1, 9)]
            lines.append("EARLY_GATEWAY_ADMISSION: HOLD")
            (folder/"early.log").write_text("\n".join(lines))
            self.assertIsNone(s.history(Path(d)))
            (folder/"early.log").write_text("\n".join(lines[1:]))
            with self.assertRaisesRegex(s.g.Hold, "R2_BLOCKERS"):
                s.history(Path(d))

    def test_shared_composition_only_by_opt_in(self):
        raw = b"""STAGE=read_only_fingerprint
$OUT/e2.XXXXXXXX
STAGE=early_gateway_guard
old_gateway
source_cmd readiness
STAGE=read_only_export
guard_run observe 310s
STAGE=final_safety
STAGE=final_r4_recheck
guard_run recheck 35s
RECHECK_FINISHED=$SECONDS
require RECHECK_PASS grep anything
require FINAL_MARKER_ABSENT marker_absent
echo 'FINAL_PRE_EXECUTION_GUARD: PASS'
""" + wrapper.ORIGINAL.encode() + b"""
require LIVE_QUALITY test 1 = 1
"""
        with patch.object(wrapper, "E2_SHA", s.hashlib.sha256(raw).hexdigest()):
            normal = wrapper.integrate(raw)
            shared = wrapper.integrate_shared(raw)
        for token in (b"old_gateway", b"guard_run observe 310s", b"guard_run recheck 35s"):
            self.assertIn(token, normal)
            self.assertNotIn(token, shared)
        for phase in s.STAGES:
            self.assertEqual(shared.count(f" shared-{phase} ".encode()), 1)
        self.assertIn(b"require FINAL_MARKER_ABSENT", shared)
        self.assertIn(b"require LIVE_QUALITY", shared)
