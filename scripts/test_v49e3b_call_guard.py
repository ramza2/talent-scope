"""Offline E3B regression with fake clock, Docker/GETs and dispatch only."""
from copy import deepcopy
import datetime as dt
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from uuid import UUID

import v49e1r4_guard as r4
import v49e1r5_shadow as r5
import v49e1r5_fast as fast
import v49e3b_call_guard as e3

LLM, VLM = e3.ALIASES
KEY = "fixture-client"
SID = {s: str(i+1)*64 for i, s in enumerate(fast.SERVICES)}
DEPS = [str(UUID(int=11)), str(UUID(int=12))]
CONTS = ["a"*64, "b"*64]
NODE = str(UUID(int=13))
GIDS = [str(UUID(int=14)), str(UUID(int=15))]
GPUS = ["GPU-"+str(UUID(int=16)), "GPU-"+str(UUID(int=17))]
START = "2026-12-16T01:00:00Z"


def policy(limit=1, current=0, priority=0):
    return dict(state="UNENFORCED" if limit is None else ("CLIENT_BUSY" if current else "READY"),
                limit=limit, inflight=current, priority=priority,
                max_input_tokens=None, max_output_tokens=None)


def counts(n=0, unbound=0, global_unbound=0):
    return dict(inflight_requests=n, observed_deployment_inflight_requests=n,
                unbound_requests=unbound, global_unbound_requests=global_unbound)


def sample(alias=LLM, n=None, other_n=0, running=None, waiting=0, kv=.70,
           pol=None, gpu=100, age=1, scrape=3):
    n = (1 if alias == LLM else 0) if n is None else n
    models = {a: dict(before=counts(other_n), after=counts(other_n)) for a in e3.ALIASES}
    models[alias] = dict(before=counts(n), after=counts(n), capacity=e3.CAPACITY[alias],
        values=[n if running is None else running, waiting, kv], age_seconds=age,
        scrape_seconds=scrape)
    return dict(models=models, policy=policy() if pol is None else pol, gpu=[gpu])


class Clock:
    def __init__(self): self.t = 100.0
    def mono(self): return self.t
    def wall(self): return 1800000000 + self.t
    def advance(self, n): self.t += n
    def stamp(self, offset=0):
        return dt.datetime.fromtimestamp(self.wall()+offset, dt.UTC).isoformat()


class FakeMarker:
    path = Path("fixture-not-production-marker")
    expected = "a"*64
    def __init__(self): self.checks = 0; self.block_at = None
    def check(self):
        self.checks += 1
        if self.block_at is not None and self.checks >= self.block_at:
            raise e3.Hold("EXECUTION_MARKER_CHANGED")


class FakeObserver:
    expected_identity_bound = True
    def __init__(self, c, samples):
        self.c, self.samples = c, samples
        self.calls, self.marker = [], FakeMarker()
        self.cost = 1
    def observe(self, alias, deadline):
        self.calls.append((alias, deadline))
        self.c.advance(self.cost)
        s = self.samples[min(len(self.calls)-1, len(self.samples)-1)]
        if isinstance(s, Exception): raise s
        if callable(s): s = s(alias)
        return e3.Observation(alias, deepcopy(s), self.c.mono())


class FakeIO:
    """Only normalized R5 fixture commands; any other command fails."""
    worker, redis = "c"*64, "d"*64
    def __init__(self, c):
        self.c = c
        self.calls = []
        self.phase = 0
        self.key = KEY
        self.loads = [1, 4]  # non-selected load is intentionally busy
        self.after_load = None
        self.gauge = [(1, 0, .4), (0, 0, .1)]
        self.cap = [2, 1]
        self.limit = 1
        self.count = 0
        self.after_count = None
        self.after_limit = None
        self.auth = "OFF"
        self.priority = 0
        self.trusted = True
        self.policy_stale = False
        self.after_started = None
        self.after_delay = 0
        self.replay = False
        self.old_stamp = None
        self.direct_fail = None
        self.readiness_bad = False
        self.missing_gpu = False
        self.overlap_gpu = False
        self.scrapes = []
    def get(self, *args):
        raise AssertionError("sequential GET fallback forbidden")
    def gateway(self):
        self.phase += 1
        after = self.phase % 2 == 0
        h = dict(status="READY", database_connected=True, using_last_known_good_routes=False)
        out = {"/ready": dict(h, routing_version=25),
               "/internal/v1/runtime": dict(h, applied_routing_version=25)}
        for i, a in enumerate(e3.ALIASES):
            n = (self.after_load if after and self.after_load is not None else self.loads)[i]
            out["/internal/v1/routes/"+a+"/runtime"] = dict(alias=a, enabled=True,
                traffic_state="SERVING", api_type="CHAT", runtime_status="RUNNING",
                health_status="HEALTHY", active_deployment_id=DEPS[i],
                observed_deployment_id=DEPS[i], applied_routing_version=25,
                upstream_base_url="http://runtime"+str(i), priority_scheduler_trusted=self.trusted,
                **counts(n))
        limit = self.after_limit if after and self.after_limit is not None else self.limit
        current = self.after_count if after and self.after_count is not None else self.count
        stamp = self.c.stamp(-61 if self.policy_stale else 0)
        out.update({"/internal/v1/auth/stats": {"mode": self.auth},
            "/internal/v1/policies/runtime": dict(status="READY", database_connected=True,
                using_last_known_good=False, loaded_at=stamp),
            "/internal/v1/policies/"+KEY+"/concurrency": dict(client_key=KEY,
                scope="PROCESS_LOCAL", policy_snapshot_loaded=True, using_last_known_good=False,
                loaded_at=stamp, max_concurrent_requests=limit, inflight_requests=current,
                enforcing=limit is not None),
            "/internal/v1/policies/"+KEY: dict(client_key=KEY, loaded_at=stamp,
                policy=dict(max_concurrent_requests=limit, max_input_tokens=None,
                            max_output_tokens=None, priority=self.priority))})
        return out
    def backend(self):
        out = {"/api/v1/nodes/"+NODE: dict(id=NODE, agent_base_url=r5.ORIGIN)}
        for i, dep in enumerate(DEPS):
            out["/api/v1/deployments/"+dep] = dict(id=dep, deployment_type="MANAGED",
                runtime_status="RUNNING", health_status="HEALTHY", retired_at=None,
                upstream_base_url="http://runtime"+str(i), node_id=NODE, container_id=CONTS[i],
                gpu_assignments=[{"gpu_device_id": GIDS[0 if self.overlap_gpu else i]}])
            out["/api/v1/gpus/"+GIDS[i]] = dict(id=GIDS[i], node_id=NODE, gpu_uuid=GPUS[i])
        return out
    def cmd(self, deadline, *a, stdin=None):
        self.calls.append(a)
        if stdin and 'out["capacity"]' in stdin:
            i = DEPS.index(a[-1])
            self.scrapes.append(i)
            ts = self.old_stamp if self.replay else self.c.stamp(.1)
            self.old_stamp = ts
            self.c.advance(2)
            if self.direct_fail == "timeout": raise subprocess.TimeoutExpired("fake", 8)
            if self.direct_fail: return json.dumps({"error_code": self.direct_fail})
            r, w, kv = self.gauge[i]
            return json.dumps(dict(deployment_id=DEPS[i], sampled_at=ts,
                runtime_status="RUNNING", source="VLLM_PROMETHEUS", availability="AVAILABLE",
                num_requests_running=r, num_requests_waiting=w, kv_cache_usage_ratio=kv,
                error_code=None, missing_metrics=[], runtime_instance=dict(
                    container_id=CONTS[i], started_at=START),
                capacity=dict(observed=True, max_num_seqs=self.cap[i])))
        self.c.advance(.2)
        if a[:2] == ("docker", "ps"):
            return "\n".join(c+" "+s for s, c in SID.items())
        if a[:2] == ("docker", "inspect"):
            labelled = "working_dir" in a[3]
            rows = []
            for c in a[4:]:
                if labelled:
                    service = next(s for s, v in SID.items() if v == c)
                    rows.append(c+" true "+START+" "+fast.MODEL_DIRS[1]+" "+service+" compose")
                else:
                    rows.append(c+" true "+(self.after_started if self.phase%2==0
                                and self.after_started else START))
            return "\n".join(rows)
        if stdin == fast.BATCH_READER:
            if a[-2] == "gateway":
                data = self.gateway()
                if self.phase % 2 == 0: self.c.advance(self.after_delay)
                return json.dumps(data)
            if a[-2] == "backend": return json.dumps(self.backend())
        if a[:2] == ("nvidia-smi", "--query-gpu=uuid,utilization.gpu"):
            return ("" if self.missing_gpu else GPUS[0]+", 100\n")+GPUS[1]+", 100\n"
        if a[-3:-1] == ("redis-cli", "LLEN"): return "0"
        if a[-1] == "readiness":
            return "NO" if self.readiness_bad else "ACTIVE_ANALYSIS_GUARD: PASS"
        if a[-1] == r5.CLIENT_READER: return json.dumps(self.key)
        raise AssertionError("unexpected command")


class PolicyTests(unittest.TestCase):
    def test_exact_dependencies(self):
        p = Path(__file__).parent
        for fn, digest in (("v49e1r4_guard.py", e3.R4_BLOB),
                ("v49e1r5_shadow.py", e3.R5_BLOB), ("v49e1r5_fast.py", e3.FAST_BLOB)):
            self.assertEqual(fast.git_blob((p/fn).read_bytes()), digest)
    def test_llm_concurrent_and_gpu_saturated(self):
        self.assertTrue(e3.evaluate(sample(LLM, other_n=3), LLM).ready)
    def test_vlm_independent_of_llm(self):
        self.assertTrue(e3.evaluate(sample(VLM, other_n=3), VLM).ready)
    def test_vlm_busy(self):
        d = e3.evaluate(sample(VLM, n=1), VLM)
        self.assertEqual(set(d.blockers), {"TARGET_GATEWAY_BUSY", "TARGET_RUNTIME_BUSY"})
    def test_llm_full(self):
        self.assertFalse(e3.evaluate(sample(n=2), LLM).ready)
    def test_llm_post_busy(self):
        s = sample(); s["models"][LLM]["after"] = counts(2)
        self.assertEqual(e3.evaluate(s, LLM).blockers, ("TARGET_GATEWAY_BUSY",))
    def test_global_unbound_other(self):
        s = sample(); s["models"][VLM]["after"] = counts(0, global_unbound=1)
        self.assertIn("UNBOUND_BUSY", e3.evaluate(s, LLM).blockers)
    def test_queue_and_kv(self):
        d = e3.evaluate(sample(waiting=1, kv=.7001), LLM)
        self.assertEqual(set(d.blockers), {"TARGET_WAITING_BUSY", "KV_CACHE_BUSY"})
    def test_unenforced_is_not_free(self):
        d = e3.evaluate(sample(pol=policy(None)), LLM)
        self.assertTrue(d.load_ready); self.assertFalse(d.ready)
        self.assertEqual(d.blockers, ("CLIENT_UNENFORCED",))
    def test_unverified_policy_is_not_free(self):
        d = e3.evaluate(sample(pol={"state": "UNVERIFIED"}), LLM)
        self.assertEqual(d.blockers, ("CLIENT_POLICY_UNVERIFIED",))
    def test_client_busy(self):
        self.assertIn("CLIENT_BUSY", e3.evaluate(sample(pol=policy(2, 1)), LLM).blockers)
    def test_malformed_inputs(self):
        for field, value in (("capacity", None), ("capacity", 3), ("capacity", True),
                ("age_seconds", 10.001), ("age_seconds", float("nan")),
                ("age_seconds", -1), ("scrape_seconds", 8.001),
                ("values", [True, 0, .1]), ("values", [1, 0, float("inf")])):
            with self.subTest(field=field, value=value):
                s = sample(); s["models"][LLM][field] = value
                with self.assertRaises(e3.Hold): e3.evaluate(s, LLM)
    def test_bad_other_counters(self):
        s = sample(); s["models"][VLM]["before"]["inflight_requests"] = True
        with self.assertRaisesRegex(e3.Hold, "COUNTERS_UNVERIFIED"): e3.evaluate(s, LLM)
    def test_missing_gpu(self):
        with self.assertRaisesRegex(e3.Hold, "GPU_UNVERIFIED"): e3.evaluate(sample() | {"gpu":[]}, LLM)
    def test_bad_policy_fields(self):
        for key, val in (("limit", True), ("inflight", -1), ("max_input_tokens", 0), ("state", "READY")):
            p = policy(None) if key == "state" else policy(); p[key] = val
            self.assertIn("CLIENT_POLICY_UNVERIFIED", e3.evaluate(sample(pol=p), LLM).blockers)


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.c = Clock(); self.io = FakeIO(self.c); self.marker = FakeMarker()
        self.ob = e3.TargetObserver(fast,r5,r4,self.io,"fixture-source",self.marker,
            clock=self.c.mono,wall=self.c.wall)
    def read(self, alias=LLM):
        return self.ob.observe(alias, self.c.mono()+45)
    def test_real_fast_identity_selected_direct_only(self):
        data = self.read().sample
        self.assertTrue(e3.evaluate(data, LLM).ready)
        self.assertEqual(self.io.scrapes,[0])
        self.assertEqual([a[-2] for a in self.io.calls if a[-2] in ("gateway","backend","stored")],
                         ["gateway","backend","gateway","backend"])
        self.assertIsNone(self.ob.fast.phase); self.assertIsNone(self.ob.fast.instances)
        self.assertEqual(data["gpu"],[100])
    def test_target_switch_ignores_other_busy(self):
        self.assertTrue(e3.evaluate(self.read().sample, LLM).ready)
        self.io.loads = [4,0]
        self.assertTrue(e3.evaluate(self.read(VLM).sample,VLM).ready)
        self.assertEqual(self.io.scrapes,[0,1])
    def test_actual_policy_missing(self):
        self.io.limit = None
        d=e3.evaluate(self.read().sample,LLM)
        self.assertTrue(d.load_ready); self.assertFalse(d.ready)
        self.assertEqual(d.blockers,("CLIENT_UNENFORCED",))
    def test_client_busy_transition_blocks(self):
        self.io.after_count = 1
        self.assertIn("CLIENT_BUSY",e3.evaluate(self.read().sample,LLM).blockers)
    def test_post_policy_change_terminal(self):
        self.io.after_limit=2
        with self.assertRaisesRegex(e3.Hold,"CLIENT_POLICY_CHANGED"): self.read()
    def test_between_call_policy_change_terminal(self):
        self.read(); self.io.limit=2
        with self.assertRaisesRegex(e3.Hold,"CLIENT_POLICY_CHANGED"): self.read()
    def test_priority_stale_auth_fail_closed(self):
        for key,val in (("priority",1),("policy_stale",True),("auth","ON")):
            with self.subTest(key=key):
                self.setUp(); setattr(self.io,key,val)
                self.io.trusted=False
                self.assertFalse(e3.evaluate(self.read().sample,LLM).ready)
    def test_after_busy(self):
        self.io.after_load=[2,4]
        self.assertIn("TARGET_GATEWAY_BUSY",e3.evaluate(self.read().sample,LLM).blockers)
    def test_identity_change(self):
        self.io.after_started="2026-12-16T02:00:00Z"
        with self.assertRaisesRegex(e3.Hold,"DEPLOYMENT_CHANGED"): self.read()
    def test_freshness_and_direct_errors(self):
        for attr,val,code in (("after_delay",12,"DIRECT_STALE_OR_TIMEOUT"),
                ("direct_fail","timeout","DIRECT_TIMEOUT"),
                ("direct_fail","AGENT_READ_FAILED","DIRECT_LOOKUP_FAILED"),
                ("cap",[3,1],"CAPACITY_UNVERIFIED"),("missing_gpu",True,"GPU_MAPPING_UNVERIFIED"),
                ("overlap_gpu",True,"GPU_ASSIGNMENT_OVERLAP"),
                ("readiness_bad",True,"ACTIVE_ANALYSIS_UNVERIFIED")):
            with self.subTest(attr=attr):
                self.setUp(); setattr(self.io,attr,val)
                with self.assertRaisesRegex((e3.Hold,r5.Hold,r4.Blocked),code): self.read()
    def test_replayed_scrape(self):
        self.read(); self.io.replay=True
        with self.assertRaisesRegex(r4.Blocked,"DIRECT_STALE_OR_REPLAYED"): self.read()
    def test_key_drift(self):
        self.read(); self.io.key="changed"
        with self.assertRaisesRegex(e3.Hold,"CLIENT_CHANGED"): self.read()
    def test_marker_drift(self):
        self.marker.block_at=2
        with self.assertRaisesRegex(e3.Hold,"EXECUTION_MARKER_CHANGED"): self.read()


class SessionTests(unittest.TestCase):
    def start(self, samples, emit=lambda _:None):
        self.c=Clock(); self.ob=FakeObserver(self.c,samples); self.sent=[]
        self.s=e3.PerCallSession(self.ob,clock=self.c.mono,sleep=self.c.advance,emit=emit)
        return self.s
    def send(self, a, digest):
        self.sent.append((a,digest)); return SimpleNamespace(status_code=200)
    def test_busy_wait_then_single_dispatch(self):
        s=self.start([sample(n=2),sample()])
        s.dispatch_once(LLM,"a"*64,self.send)
        self.assertEqual(len(self.ob.calls),2)
        self.assertEqual(len(self.sent),1); self.assertEqual(s.waited,7)
    def test_only_target_on_each_dispatch(self):
        s=self.start([lambda a:sample(a)])
        s.dispatch_once(LLM,"a"*64,self.send); s.dispatch_once(VLM,"b"*64,self.send)
        self.assertEqual([x[0] for x in self.ob.calls],[LLM,VLM])
    def test_busy_timeout_no_dispatch_and_latch(self):
        s=self.start([sample(n=2)])
        with self.assertRaisesRegex(e3.Hold,"CALL_WAIT_EXHAUSTED"): s.dispatch_once(LLM,"a"*64,self.send)
        self.assertEqual(s.waited,45); self.assertFalse(self.sent)
        with self.assertRaisesRegex(e3.Hold,"SESSION_LATCHED"): s.dispatch_once(LLM,"b"*64,self.send)
    def test_unenforced_is_terminal_no_wait(self):
        s=self.start([sample(pol=policy(None))])
        with self.assertRaisesRegex(e3.Hold,"CLIENT_UNENFORCED"):s.dispatch_once(LLM,"a"*64,self.send)
        self.assertEqual(len(self.ob.calls),1);self.assertFalse(self.sent)
    def test_bad_observation_latches_and_sanitizes(self):
        logs=[];s=self.start([RuntimeError("secret body")],emit=logs.append)
        with self.assertRaisesRegex(e3.Hold,"OBSERVATION_ERROR"):s.dispatch_once(LLM,"a"*64,self.send)
        self.assertNotIn("secret body"," ".join(logs));self.assertFalse(self.sent)
    def test_cumulative_budget(self):
        # Six successful waits use 6*43=258s, seventh is capped at 42s.
        s=self.start([sample(n=2)]*7+[sample()]);self.ob.cost=1
        for i in range(6):
            self.ob.calls.clear()
            s.dispatch_once(LLM,f"{i:064x}",self.send)
        self.assertEqual(s.waited,258)
        self.ob.calls.clear()
        with self.assertRaisesRegex(e3.Hold,"CALL_WAIT_EXHAUSTED|DIRECT_STALE_OR_TIMEOUT"):
            s.dispatch_once(LLM,"f"*64,self.send)
        self.assertEqual(s.waited,300);self.assertEqual(len(self.sent),6)
    def test_diagnostic_no_binding_or_payload(self):
        logs=[];s=self.start([sample()],emit=logs.append)
        s.dispatch_once(LLM,"a"*64,self.send)
        report=json.loads(logs[0].split(": ",1)[1])
        self.assertEqual(report["capacity"],2)
        self.assertEqual(report["gpu"],[100])
        self.assertEqual(report["client_policy"]["state"],"READY")
        self.assertNotIn("a"*64," ".join(logs))
    def test_evidence_sink_failure_no_dispatch(self):
        def fail(_): raise OSError("sensitive output path")
        s=self.start([sample()],emit=fail)
        with self.assertRaisesRegex(e3.Hold,"EVIDENCE_WRITE_FAILED"):
            s.dispatch_once(LLM,"a"*64,self.send)
        self.assertTrue(s.latched); self.assertFalse(self.sent)
    def test_global_deadline(self):
        s=self.start([sample()]);self.c.advance(e3.RUN_LIMIT)
        with self.assertRaisesRegex(e3.Hold,"WAIT_BUDGET_EXHAUSTED"):s.dispatch_once(LLM,"a"*64,self.send)
    def test_freshness_after_log(self):
        s=self.start([sample(age=9)],emit=lambda _: self.c.advance(2))
        with self.assertRaisesRegex(e3.Hold,"DIRECT_STALE_OR_TIMEOUT"):s.dispatch_once(LLM,"a"*64,self.send)
        self.assertFalse(self.sent)
    def test_duplicate_latches(self):
        s=self.start([sample()]);s.dispatch_once(LLM,"a"*64,self.send)
        with self.assertRaisesRegex(e3.Hold,"DUPLICATE_CHAT_FORBIDDEN"):s.dispatch_once(LLM,"a"*64,self.send)
        self.assertEqual(len(self.sent),1)
    def test_vlm_budget(self):
        s=self.start([sample(VLM)])
        for i in range(5):s.dispatch_once(VLM,f"{i:064x}",self.send)
        with self.assertRaisesRegex(e3.Hold,"HTTP_BUDGET"):s.dispatch_once(VLM,"f"*64,self.send)
        self.assertEqual(len(self.sent),5)
    def test_429_500_never_retry(self):
        for status in (429,500,302,503):
            with self.subTest(status=status):
                s=self.start([sample()])
                def dispatch(a,d): self.sent.append((a,d));return SimpleNamespace(status_code=status)
                with self.assertRaisesRegex(e3.Hold,"HTTP_STATUS_HOLD"):s.dispatch_once(LLM,"a"*64,dispatch)
                with self.assertRaisesRegex(e3.Hold,"SESSION_LATCHED"):s.dispatch_once(LLM,"b"*64,dispatch)
                self.assertEqual(len(self.sent),1)
    def test_transport_exception_never_retry(self):
        s=self.start([sample()])
        def dispatch(a,d):
            self.sent.append((a,d));raise TimeoutError("secret URL")
        with self.assertRaisesRegex(e3.Hold,"DISPATCH_ERROR"):s.dispatch_once(LLM,"a"*64,dispatch)
        with self.assertRaisesRegex(e3.Hold,"SESSION_LATCHED"):s.dispatch_once(LLM,"b"*64,self.send)
        self.assertEqual(len(self.sent),1)
    def test_live_binding_required(self):
        for absent in (True,False):
            s=self.start([sample()])
            if absent: self.ob.marker.expected=None
            else: self.ob.expected_identity_bound=False
            with self.assertRaisesRegex(e3.Hold,"LIVE_BINDING_REQUIRED"):s.dispatch_once(LLM,"a"*64,self.send)
            self.assertFalse(self.sent)
    def test_marker_changed_after_ready(self):
        s=self.start([sample()]);self.ob.marker.block_at=3
        with self.assertRaisesRegex(e3.Hold,"EXECUTION_MARKER_CHANGED"):s.dispatch_once(LLM,"a"*64,self.send)
        self.assertFalse(self.sent)
    def test_concurrent_dispatch_forbidden(self):
        s=self.start([sample()]); entered=threading.Event(); release=threading.Event();errors=[]
        def send(a,d):
            self.sent.append((a,d));entered.set();release.wait(2);return SimpleNamespace(status_code=200)
        def run():
            try:s.dispatch_once(LLM,"a"*64,send)
            except e3.Hold as exc:errors.append(str(exc))
        t=threading.Thread(target=run)
        t.start()
        try:
            self.assertTrue(entered.wait(2))
            with self.assertRaisesRegex(e3.Hold,"CONCURRENT_DISPATCH_FORBIDDEN"):
                s.dispatch_once(LLM,"b"*64,self.send)
        finally:
            release.set();t.join(2)
        self.assertFalse(t.is_alive());self.assertEqual(errors,["SESSION_LATCHED"])
        self.assertEqual(len(self.sent),1)


class MarkerTests(unittest.TestCase):
    def test_absent_regular_private_digest_and_change(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"fixture-not-production-marker"
            e3.MarkerBinding(p).check()
            p.write_bytes(b"fixture")
            p.chmod(0o600)
            with self.assertRaisesRegex(e3.Hold,"EXECUTION_ALREADY_CONSUMED"):e3.MarkerBinding(p).check()
            binding=e3.MarkerBinding(p,hashlib.sha256(b"fixture").hexdigest())
            binding.check();p.write_bytes(b"changed")
            with self.assertRaisesRegex(e3.Hold,"EXECUTION_MARKER_CHANGED"):binding.check()
    def test_symlink_and_unsafe_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"fixture";p.write_bytes(b"x")
            link=Path(d)/"link";link.symlink_to(p)
            digest=hashlib.sha256(b"x").hexdigest()
            with self.assertRaisesRegex(e3.Hold,"EXECUTION_MARKER_UNVERIFIED"):
                e3.MarkerBinding(link,digest).check()
            p.chmod(0o644)
            with self.assertRaisesRegex(e3.Hold,"EXECUTION_MARKER_UNVERIFIED"):
                e3.MarkerBinding(p,digest).check()


if __name__ == "__main__":
    unittest.main()
