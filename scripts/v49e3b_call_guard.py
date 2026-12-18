"""V49 E3B: host-side per-call admission candidate, independent of R4.

No AI HTTP transport, reservation, marker creation or live runner entry point.
The CLI is read-only; the checked synchronous dispatch boundary is exercised
with fake transports only until a separately approved E3D integration.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time
import threading
from collections import Counter

# Pinned to PR #184 and its dependencies; do not modify their semantics.
FAST_BLOB = "53741b63c05ff76fb21f5cdd01bbd91ddff0eb6f"
R5_BLOB = "861f4f29cb6f7825f9442f0dc263d43300d47749"
R4_BLOB = "fb2d155aa3cffe0439916d472c29b018dd2bec40"
CAPACITY = {"qwen3-14b": 2, "qwen25-vl": 1}
ALIASES = tuple(CAPACITY)
COUNTERS = ("inflight_requests", "observed_deployment_inflight_requests",
            "unbound_requests", "global_unbound_requests")
BUDGETS = {"qwen3-14b": 32, "qwen25-vl": 5}
DIRECT_AGE, DIRECT_TIMEOUT = 10, 8
CALL_WAIT, TOTAL_WAIT, RUN_LIMIT, INTERVAL = 45, 300, 1800, 5
POLICY_FIELDS = ("limit", "max_input_tokens", "max_output_tokens", "priority")
WAITABLE = frozenset(("TARGET_GATEWAY_BUSY", "TARGET_RUNTIME_BUSY",
    "TARGET_WAITING_BUSY", "KV_CACHE_BUSY", "UNBOUND_BUSY", "CLIENT_BUSY"))
HEX64 = re.compile(r"[0-9a-f]{64}")
CLIENT_KEY = re.compile(r"[A-Za-z0-9._-]{1,120}")


class Hold(RuntimeError):
    pass


def require(ok, code):
    if not ok:
        raise Hold(code)


def int_ge(v, low=0):
    return type(v) is int and v >= low


def number(v, low, high):
    return type(v) in (int, float) and math.isfinite(v) and low <= v <= high


def safe_reason(exc):
    # No exception text from subprocess, HTTP response, caller or payload.
    if isinstance(exc, Hold):
        return str(exc) if re.fullmatch(r"[A-Z0-9_]+", str(exc)) else "GUARD_ERROR"
    if type(exc).__module__ in ("pinned_r4", "pinned_r5", "pinned_v43_guard",
            "v49e1r4_guard", "v49e1r5_shadow") and type(exc).__name__ in ("Hold", "Blocked"):
        return str(exc) if re.fullmatch(r"[A-Z0-9_]+", str(exc)) else "GUARD_ERROR"
    return "OBSERVATION_ERROR"


def policy_fields(p):
    require(isinstance(p, dict) and all(k in p for k in (*POLICY_FIELDS, "state", "inflight")),
            "CLIENT_POLICY_UNVERIFIED")
    limit, current = p["limit"], p["inflight"]
    require(int_ge(current) and (limit is None or int_ge(limit, 1)) and
        all(p[k] is None or int_ge(p[k], 1) for k in ("max_input_tokens", "max_output_tokens"))
        and (p["priority"] is None or type(p["priority"]) is int), "CLIENT_POLICY_UNVERIFIED")
    expected = "UNENFORCED" if limit is None else ("CLIENT_BUSY" if current else "READY")
    require(p["state"] == expected, "CLIENT_POLICY_UNVERIFIED")
    return tuple(p[k] for k in POLICY_FIELDS)


def counts(value):
    require(isinstance(value, dict) and all(int_ge(value.get(k)) for k in COUNTERS),
            "COUNTERS_UNVERIFIED")
    return {k: value[k] for k in COUNTERS}


@dataclass(frozen=True)
class Decision:
    load_ready: bool
    ready: bool
    blockers: tuple[str, ...]


def evaluate(sample, alias):
    """Also usable on retained normalized R5 samples (diagnostic ONLY).

    Does not accept a missing explicit capacity, stale/partial data, or an
    unenforced client as a free slot. Non-target *load* is deliberately ignored,
    not malformed counters or global unbound traffic. GPU values must be
    available/mapped by the observer, never a percent-utilization load gate.
    """
    require(alias in CAPACITY, "MODEL_UNVERIFIED")
    require(isinstance(sample, dict) and isinstance(sample.get("models"), dict),
            "SAMPLE_UNVERIFIED")
    models = sample["models"]
    require(alias in models and set(models) == set(ALIASES), "MODEL_EVIDENCE_UNVERIFIED")
    target = models[alias]
    require(isinstance(target, dict) and type(target.get("capacity")) is int
            and target["capacity"] == CAPACITY[alias], "CAPACITY_UNVERIFIED")
    require(number(target.get("age_seconds"), 0, DIRECT_AGE), "DIRECT_STALE_OR_TIMEOUT")
    require(number(target.get("scrape_seconds"), 0, DIRECT_TIMEOUT), "DIRECT_TIMEOUT")
    values = target.get("values")
    require(isinstance(values, (tuple, list)) and len(values) == 3, "GAUGES_UNVERIFIED")
    r, w, kv = values
    require(int_ge(r) and int_ge(w) and number(kv, 0, 1), "GAUGES_UNVERIFIED")
    gpu = sample.get("gpu")
    require(isinstance(gpu, (list, tuple)) and gpu and
            all(int_ge(v) and v <= 100 for v in gpu), "GPU_UNVERIFIED")
    cap = CAPACITY[alias] - 1
    blockers = set()
    for a, m in models.items():
        require(isinstance(m, dict), "MODEL_EVIDENCE_UNVERIFIED")
        for phase in ("before", "after"):
            c = counts(m.get(phase))
            if c["unbound_requests"] or c["global_unbound_requests"]:
                blockers.add("UNBOUND_BUSY")
            if a == alias and (c["inflight_requests"] > cap or
                               c["observed_deployment_inflight_requests"] > cap):
                blockers.add("TARGET_GATEWAY_BUSY")
    if r > cap:
        blockers.add("TARGET_RUNTIME_BUSY")
    if w != 0:
        blockers.add("TARGET_WAITING_BUSY")
    if kv > .70:
        blockers.add("KV_CACHE_BUSY")
    load_ready = not blockers
    try:
        p = sample.get("policy")
        policy_fields(p)
        if p["state"] == "UNENFORCED":
            blockers.add("CLIENT_UNENFORCED")
        elif p["state"] == "CLIENT_BUSY":
            blockers.add("CLIENT_BUSY")
    except Hold:
        blockers.add("CLIENT_POLICY_UNVERIFIED")
    return Decision(load_ready, not blockers, tuple(sorted(blockers)))


class MarkerBinding:
    """Read-only run marker check. Never writes or resets the marker.

    E3C CLI only uses absent mode. A future approved host-side broker must
    create the existing durable marker itself and supply its exact SHA256.
    """
    def __init__(self, path, expected_sha256=None):
        self.path = Path(path)
        self.expected = expected_sha256
        require(expected_sha256 is None or
                (type(expected_sha256) is str and HEX64.fullmatch(expected_sha256)),
                "MARKER_HASH_UNVERIFIED")

    def check(self):
        if self.expected is None:
            require(not os.path.lexists(self.path), "EXECUTION_ALREADY_CONSUMED")
            return
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as f:
                before = os.fstat(f.fileno())
                require(stat.S_ISREG(before.st_mode) and before.st_uid == os.getuid()
                        and before.st_mode & 0o077 == 0
                        and before.st_nlink == 1 and 0 < before.st_size <= 4096,
                        "EXECUTION_MARKER_UNVERIFIED")
                data = f.read(4097)
                after = os.fstat(f.fileno())
                same = lambda a, b: (a.st_dev, a.st_ino, a.st_size, a.st_mtime_ns,
                    a.st_ctime_ns, a.st_mode, a.st_nlink, a.st_uid) == (
                    b.st_dev, b.st_ino, b.st_size, b.st_mtime_ns, b.st_ctime_ns,
                    b.st_mode, b.st_nlink, b.st_uid)
                require(same(before, after) and same(after, self.path.lstat())
                        and len(data) == before.st_size
                        and hashlib.sha256(data).hexdigest() == self.expected,
                        "EXECUTION_MARKER_CHANGED")
        except OSError:
            raise Hold("EXECUTION_MARKER_UNVERIFIED") from None


@dataclass
class Observation:
    alias: str
    sample: dict
    observed_mono: float
    valid_until: float | None = None


class TargetObserver:
    """Composition over the pinned Fast R5 identity/batch/direct transport.

    Full pre/post identities still include both routes. Only the target model
    is scraped; never run a second direct lookup for the other model.
    """
    def __init__(self, fast, r5, r4, io, source, marker, *,
                 clock=time.monotonic, wall=time.time, expected_identity=None):
        self.fast = fast.make_live(r5, r4, io, source, marker.path,
                                  emit=lambda _: None, clock=clock, wall=wall)
        self.r5, self.r4, self.io, self.marker = r5, r4, io, marker
        self.clock, self.wall = clock, wall
        self.expected_identity_bound = expected_identity is not None
        self.identity_pin = deepcopy(expected_identity)
        self.policy_pin = None

    def observe(self, alias, deadline):
        require(alias in CAPACITY, "MODEL_UNVERIFIED")
        b = self.fast
        b.timings = {}
        self.marker.check()
        with b.stage("client_identity", deadline):
            key = json.loads(self.io.cmd(deadline, "docker", "exec", self.io.worker,
                "python", "-B", "-c", self.r5.CLIENT_READER))
            require(type(key) is str and CLIENT_KEY.fullmatch(key) and key not in (".", ".."),
                    "CLIENT_KEY_UNVERIFIED")
            if not b.client_pinned:
                b.client_key, b.client_pinned = key, True
            require(key == b.client_key, "CLIENT_CHANGED")
        identity, pre_policy = b.identity(deadline, key, "before")
        if self.identity_pin is None:
            self.identity_pin = deepcopy(identity)
        require(identity == self.identity_pin, "DEPLOYMENT_CHANGED")
        require(not set(identity["routes"][ALIASES[0]]["gpus"]) &
                set(identity["routes"][ALIASES[1]]["gpus"]), "GPU_ASSIGNMENT_OVERLAP")
        before, pre_priority = deepcopy(b.route_counts), b.priority_trust.copy()
        with b.stage("readiness", deadline):
            b.readiness(deadline)
        with b.stage("direct_target", deadline):
            sampled, values, capacity = b.scrape(deadline, identity["services"],
                alias, identity["routes"][alias])
            b.last[alias] = sampled
            scrape_seconds = b.timings["direct_"+alias]
            require(type(capacity) is int and capacity == CAPACITY[alias],
                    "CAPACITY_UNVERIFIED")
        with b.stage("gpu", deadline):
            targets = set(identity["routes"][alias]["gpus"])
            seen = {}
            for line in self.io.cmd(deadline, "nvidia-smi",
                    "--query-gpu=uuid,utilization.gpu",
                    "--format=csv,noheader,nounits").splitlines():
                gpu, value = map(str.strip, line.split(","))
                if gpu in targets:
                    require(gpu not in seen and re.fullmatch(r"[0-9]{1,3}", value)
                            and int(value) <= 100, "GPU_UNVERIFIED")
                    seen[gpu] = int(value)
            require(targets and set(seen) == targets, "GPU_MAPPING_UNVERIFIED")
        after, post_policy = b.identity(deadline, key, "after")
        require(after == identity, "DEPLOYMENT_CHANGED")
        after_counts = deepcopy(b.route_counts)
        # Allow a verified client busy->idle transition to be observed but
        # never use it as an immediate free slot; both phases must be idle.
        try:
            p1, p2 = policy_fields(pre_policy), policy_fields(post_policy)
            require(p1 == p2, "CLIENT_POLICY_CHANGED")
            if self.policy_pin is None:
                self.policy_pin = p1
            require(p1 == self.policy_pin, "CLIENT_POLICY_CHANGED")
            pol = dict(post_policy)
            pol["inflight"] = max(pre_policy["inflight"], post_policy["inflight"])
            if pol["limit"] is not None:
                pol["state"] = "CLIENT_BUSY" if pol["inflight"] else "READY"
            if pol["priority"] not in (None, 0):
                require(pre_priority[alias] and b.priority_trust[alias],
                        "PRIORITY_SCHEDULER_UNVERIFIED")
        except Hold as exc:
            # Changed policies are terminal, not a new baseline.
            if str(exc) == "CLIENT_POLICY_CHANGED":
                raise
            pol = {"state": "UNVERIFIED"}
        self.marker.check()
        end, mono = self.wall(), self.clock()
        require(mono < deadline, "OBSERVATION_TIMEOUT")
        require(number(end-sampled, 0, DIRECT_AGE), "DIRECT_STALE_OR_TIMEOUT")
        models = {a: {"before": before[a], "after": after_counts[a]} for a in ALIASES}
        models[alias].update(values=list(values), capacity=capacity,
            age_seconds=end-sampled, scrape_seconds=scrape_seconds)
        return Observation(alias, {"models": models, "gpu": [seen[g] for g in sorted(seen)],
            "policy": pol}, mono)


class PerCallSession:
    """One run-scoped bounded pre-dispatch wait; never retries a dispatch.

    The injected send_once callback is deliberately not an HTTP implementation.
    E3D must bind it to the existing E2 HttpGate and its validated exact request,
    preserve all non-inference budgets/isolation/one-time outer checks, and
    enforce the remaining run timeout on any blocking transport.
    """
    def __init__(self, observer, *, clock=time.monotonic, sleep=time.sleep, emit=print):
        self.observer, self.clock, self.sleep, self.emit = observer, clock, sleep, emit
        self.started = clock()
        self.waited = 0.0
        self.sent = Counter()
        self.seen = set()
        self.latched = False
        self.dispatch_lock = threading.Lock()

    def _log(self, event, **data):
        # Only fixed labels, bounded attempt counters and elapsed seconds.
        self.emit(event + ": " + json.dumps(data, sort_keys=True))

    def _fresh(self, ob, alias, deadline):
        now = self.clock()
        require(ob.alias == alias and number(now-ob.observed_mono, 0, DIRECT_AGE)
                and now < deadline, "DIRECT_STALE_OR_TIMEOUT")
        age = ob.sample["models"][alias]["age_seconds"]
        require(number(age + now-ob.observed_mono, 0, DIRECT_AGE), "DIRECT_STALE_OR_TIMEOUT")

    def wait_for(self, alias):
        """Read-only assessment; no proof/reservation. No automatic AI retry."""
        require(not self.latched, "SESSION_LATCHED")
        require(alias in CAPACITY, "MODEL_UNVERIFIED")
        start = self.clock()
        deadline = min(start + CALL_WAIT, start + max(0, TOTAL_WAIT-self.waited),
                       self.started + RUN_LIMIT)
        attempts = 0
        accepted = None
        try:
            require(start < deadline, "WAIT_BUDGET_EXHAUSTED")
            while self.clock() < deadline:
                attempts += 1
                ob = self.observer.observe(alias, deadline)
                decision = evaluate(ob.sample, alias)
                self._fresh(ob, alias, deadline)
                target = ob.sample["models"][alias]
                pol = ob.sample["policy"]
                try:
                    policy_fields(pol)
                    policy_summary = {k: pol[k] for k in ("state", "limit", "inflight")}
                except Hold:
                    policy_summary = {"state": "UNVERIFIED"}
                self._log("E3B_OBSERVATION", model=alias, attempt=attempts,
                    load_ready=decision.load_ready, ready=decision.ready,
                    blockers=list(decision.blockers),
                    before=counts(target["before"]), after=counts(target["after"]),
                    values=target["values"], capacity=target["capacity"],
                    age_seconds=round(target["age_seconds"], 3),
                    scrape_seconds=round(target["scrape_seconds"], 3),
                    gpu=list(ob.sample["gpu"]), client_policy=policy_summary)
                if decision.ready:
                    self.observer.marker.check()
                    self._fresh(ob, alias, deadline)
                    accepted = ob
                    break
                terminal = set(decision.blockers) - WAITABLE
                if terminal:
                    raise Hold(sorted(terminal)[0])
                remaining = deadline-self.clock()
                if remaining > 0:
                    self.sleep(min(INTERVAL, remaining))
            require(accepted is not None, "CALL_WAIT_EXHAUSTED")
        except Exception as exc:
            self.latched = True
            raise Hold(safe_reason(exc)) from None
        finally:
            try:
                elapsed = max(0, self.clock()-start)
                self._log("E3B_WAIT", model=alias, attempts=attempts,
                    seconds=round(elapsed, 3),
                    cumulative_seconds=round(self.waited+elapsed, 3))
            except Exception:
                self.latched = True
                raise Hold("EVIDENCE_WRITE_FAILED") from None
            finally:
                self.waited += max(0, self.clock()-start)
        # Logging itself must not make an otherwise valid decision stale.
        try:
            self._fresh(accepted, alias, deadline)
            require(self.waited <= TOTAL_WAIT, "WAIT_BUDGET_EXHAUSTED")
            return replace(accepted, valid_until=deadline)
        except Exception as exc:
            self.latched = True
            raise Hold(safe_reason(exc)) from None

    def dispatch_once(self, alias, request_digest, send_once):
        """Mock-tested synchronous handoff, not enabled by any repository CLI.

        Caller binds request_digest to canonical [model, messages] (not max
        tokens), and callback to the SAME existing validated HTTP request.
        No reservation is implied. Any HTTP failure/exception latches the run,
        including a 429 after a competing request enters the gateway.
        """
        require(not self.latched, "SESSION_LATCHED")
        if not self.dispatch_lock.acquire(blocking=False):
            self.latched = True
            raise Hold("CONCURRENT_DISPATCH_FORBIDDEN")
        try:
            require(self.observer.marker.expected is not None and
                    self.observer.expected_identity_bound is True,
                    "LIVE_BINDING_REQUIRED")
            self.observer.marker.check()
            require(alias in CAPACITY and type(request_digest) is str
                    and HEX64.fullmatch(request_digest), "REQUEST_BINDING_UNVERIFIED")
            require(request_digest not in self.seen, "DUPLICATE_CHAT_FORBIDDEN")
            require(self.sent[alias] < BUDGETS[alias], "HTTP_BUDGET")
            ob = self.wait_for(alias)
            self.seen.add(request_digest)
            # Recheck after logging/accounting; no intervening blocking work.
            self.observer.marker.check()
            self._fresh(ob, alias, ob.valid_until)
            require(not self.latched, "SESSION_LATCHED")
            self.sent[alias] += 1
            result = send_once(alias, request_digest)
            require(type(result.status_code) is int and 200 <= result.status_code < 300,
                    "HTTP_STATUS_HOLD")
            require(self.clock() < self.started+RUN_LIMIT, "RUN_DEADLINE_EXCEEDED")
            require(not self.latched, "SESSION_LATCHED")
            return result
        except Exception as exc:
            self.latched = True
            raise Hold(safe_reason(exc) if isinstance(exc, Hold) else "DISPATCH_ERROR") from None
        finally:
            self.dispatch_lock.release()


def main():
    parser = argparse.ArgumentParser(description="Single-model read-only E3B assessment; NO AI/marker/proof.")
    parser.add_argument("--model", required=True, choices=ALIASES)
    for name in ("fast", "r5", "r4", "legacy", "source", "redis", "worker", "marker", "agent-origin"):
        parser.add_argument("--"+name, required=True)
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    try:
        # Verify the loader itself against PR #184 before importing it.
        path = Path(args.fast)
        data = path.read_bytes()
        require(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()
                == FAST_BLOB, "FAST_BLOB_MISMATCH")
        import importlib.util
        spec = importlib.util.spec_from_file_location("pinned_fast", path)
        fast = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fast)
        r5 = fast.load_pinned(args.r5, R5_BLOB, "pinned_r5")
        r4 = fast.load_pinned(args.r4, R4_BLOB, "pinned_r4")
        require(args.agent_origin == r5.ORIGIN, "AGENT_ORIGIN_UNVERIFIED")
        require(Path(args.marker) == Path.home()/".local/share/talentscope-v49/e1-execution-consumed",
                "MARKER_PATH_UNVERIFIED")
        marker = MarkerBinding(args.marker)
        marker.check()
        require(all(HEX64.fullmatch(c) for c in (args.worker, args.redis))
                and args.worker != args.redis, "WORKER_REDIS_ID_UNVERIFIED")
        source = Path(args.source).read_bytes()
        require(hashlib.sha256(source).hexdigest() == r5.SOURCE_SHA, "READINESS_PROBE_MISMATCH")
        require((r4.DIRECT_TIMEOUT, r4.DIRECT_AGE, r4.MAX_WAIT) ==
                (DIRECT_TIMEOUT, DIRECT_AGE, TOTAL_WAIT), "R4_POLICY_CHANGED")
        io = r4.load_transport(args.legacy, args.redis, args.worker, args.source)
        observer = TargetObserver(fast, r5, r4, io, source.decode(), marker)
        PerCallSession(observer).wait_for(args.model)
        marker.check()
        print("E3B_READONLY_TARGET: PASS (observation only)")
        return 0
    except Exception as exc:
        print("E3B_READONLY_TARGET: HOLD "+safe_reason(exc))
        return 1
    finally:
        print("E3B_NO_EXECUTION_PROOF_OR_PERMISSION")


if __name__ == "__main__":
    sys.exit(main())
