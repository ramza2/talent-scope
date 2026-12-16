"""V49-only, observation-only admission; never starts AI or consumes approval.

R3 supplies its exact pinned v43 transport and source readiness probe. Only the
admission decision is replaced. See integration notes in the module CLI help.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time
from urllib.parse import urlsplit
from uuid import UUID

ALIASES = ("qwen3-14b", "qwen25-vl")
COUNTERS = ("inflight_requests", "unbound_requests", "global_unbound_requests",
            "observed_deployment_inflight_requests")
WINDOW, INTERVAL, MAX_WAIT = 7, 5, 300
DIRECT_AGE, DIRECT_TIMEOUT, STORED_AGE = 10, 8, 60
LEGACY_BLOB = "cef46a1f0a2f28332c3da3f0f3d0c6039225d323"
R3_SOURCE_SHA256 = "dc35d3f1517b86b5186afe7072fd0dd0ce26143d7444b06dc81c6518cfbe75d7"
FIELDS = ("num_requests_running", "num_requests_waiting", "kv_cache_usage_ratio")


class Blocked(RuntimeError):
    pass


def require(ok, code):
    if not ok:
        raise Blocked(code)


def uid(value):
    require(type(value) is str and str(UUID(value)) == value, "IDENTITY_UNVERIFIED")
    return value


def origin(value):
    u = urlsplit(value)
    require(type(value) is str and u.scheme in ("http", "https") and u.hostname
            and u.port and u.username is None and u.password is None and not u.query
            and "@" not in u.netloc and "%" not in u.netloc
            and not u.fragment and u.path in ("", "/")
            and not any(ord(c) <= 32 or ord(c) == 127 or c == chr(92) for c in value),
            "AGENT_ORIGIN_UNVERIFIED")
    return value.rstrip("/")


def stamp(value):
    t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(t.tzinfo is not None, "METRICS_TIME_UNVERIFIED")
    return t.timestamp()


def gauges(m):
    r, w, kv = (m[k] for k in FIELDS)
    require(type(r) is int and r >= 0 and type(w) is int and w >= 0
            and type(kv) in (int, float) and math.isfinite(kv) and 0 <= kv <= 1,
            "METRICS_GAUGES_UNVERIFIED")
    return r, w, kv


def metrics_identity(m, deployment, container, started):
    require(m["deployment_id"] == deployment and m["runtime_status"] == "RUNNING"
            and m["source"] == "VLLM_PROMETHEUS" and m["availability"] == "AVAILABLE"
            and not m.get("error_code") and not m.get("missing_metrics")
            and m["runtime_instance"]["container_id"] == container
            and m["runtime_instance"]["started_at"] == started, "METRICS_UNVERIFIED")


def direct(m, identity, begin, end, previous):
    require(end >= begin and end - begin <= DIRECT_TIMEOUT, "DIRECT_TIMEOUT")
    require(m.get("error_code") != "DOCKER_ERROR", "DOCKER_ERROR")
    require(m.get("availability") != "PARTIAL", "DIRECT_PARTIAL")
    require(m.get("availability") != "UNAVAILABLE", "DIRECT_UNAVAILABLE")
    metrics_identity(m, identity["deployment"], identity["container"], identity["started"])
    sampled = stamp(m["sampled_at"])
    require(begin <= sampled <= end and end - sampled <= DIRECT_AGE
            and sampled > previous, "DIRECT_STALE_OR_REPLAYED")
    return sampled, gauges(m)


def compare_stored(body, identity, sampled, live):
    """Diagnostic only: never used to authorize or veto direct gauges."""
    try:
        require(len(body["items"]) == 1, "STORED_UNVERIFIED")
        m = body["items"][0]
        metrics_identity(m, identity["deployment"], identity["container"], identity["started"])
        require(m["retired_at"] is None, "STORED_UNVERIFIED")
        age = sampled - stamp(m["sampled_at"])
        old = gauges(m)
        return {"state": "COMPARABLE" if 0 <= age <= STORED_AGE else "TIME_SKEW_OR_STALE",
                "age_seconds": round(age, 3), "stored": list(old), "direct": list(live),
                "different": [k for k, a, b in zip(FIELDS, old, live) if a != b]}
    except Exception:
        return {"state": "STORED_UNVERIFIED"}


# Runs only inside the verified existing ModelOps Worker. The credential never
# leaves that process; only allowlisted normalized fields cross docker exec.
AGENT_READER = '''import json,sys,urllib.request,urllib.error
from urllib.parse import urlsplit
from uuid import UUID
from app.core.config import get_settings
try:
    base,dep=sys.argv[1:]
    u=urlsplit(base)
    if not (u.scheme in ("http","https") and u.hostname and u.port and u.username is None and u.password is None and not u.path and not u.query and not u.fragment and str(UUID(dep))==dep): raise ValueError()
    url=base+"/internal/v1/deployments/"+dep+"/runtime-metrics"
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs): return None
    op=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    headers={"Accept":"application/json","Cache-Control":"no-cache"}
    token=get_settings().node_agent_token
    if token: headers["Authorization"]="Bearer "+token
    with op.open(urllib.request.Request(url,headers=headers,method="GET"),timeout=6) as r:
        if r.status!=200 or r.geturl()!=url: raise ValueError()
        data=r.read(1048577)
    if len(data)>1048576: raise ValueError()
    m=json.loads(data)
    keys=("deployment_id","sampled_at","runtime_status","source","availability",
          "num_requests_running","num_requests_waiting","kv_cache_usage_ratio",
          "error_code","missing_metrics")
    out={k:m.get(k) for k in keys}
    i=m.get("runtime_instance")
    out["runtime_instance"]={k:i.get(k) for k in ("container_id","started_at")} if isinstance(i,dict) else None
    print(json.dumps(out))
except urllib.error.HTTPError as e:
    code="AGENT_HTTP_ERROR"
    try:
        body=json.loads(e.read(65536))
        if body.get("error",{}).get("code")=="DOCKER_ERROR": code="DOCKER_ERROR"
    except Exception: pass
    print(json.dumps({"error_code":code}))
except Exception:
    print(json.dumps({"error_code":"AGENT_READ_FAILED"}))
'''


class Live:
    """Uses the pinned V43 command/service/GET transport, not its DB metrics gate."""
    def __init__(self, io, agent_origin, source, marker, emit=print,
                 clock=time.monotonic, wall=time.time):
        self.io, self.agent_origin = io, origin(agent_origin)
        self.source, self.marker, self.emit = source, Path(marker), emit
        self.clock, self.wall = clock, wall
        self.pinned = None
        self.last = {a: 0 for a in ALIASES}

    def marker_absent(self):
        require(not os.path.lexists(self.marker), "EXECUTION_ALREADY_CONSUMED")

    def get(self, deadline, container, port, path):
        return self.io.get(deadline, container, port, path)

    def instance(self, deadline, container):
        v = self.io.cmd(deadline, "docker", "inspect", "--format",
                        "{{.Id}} {{.State.Running}} {{.State.StartedAt}}", container).split()
        require(len(v) == 3 and re.fullmatch(r"[0-9a-f]{64}", v[0])
                and v[0].startswith(container) and v[1] == "true" and stamp(v[2]) > 0,
                "RUNTIME_INSTANCE_UNVERIFIED")
        return [v[0], v[2]]

    def services(self, deadline):
        return {s: self.io.service(deadline, s) for s in ("gateway", "backend", "worker")}

    def route(self, deadline, services, alias):
        g = lambda p: self.get(deadline, services["gateway"], 8080, p)
        health, runtime = g("/ready"), g("/internal/v1/runtime")
        for b in (health, runtime):
            require(b["status"] == "READY" and b["database_connected"] is True
                    and b["using_last_known_good_routes"] is False, "GATEWAY_NOT_READY")
        r = g("/internal/v1/routes/" + alias + "/runtime")
        require(r["alias"] == alias and r["enabled"] is True and r["traffic_state"] == "SERVING"
                and r["api_type"] == "CHAT" and r["runtime_status"] == "RUNNING"
                and r["health_status"] == "HEALTHY", "ROUTE_NOT_READY")
        dep = uid(r["active_deployment_id"])
        ver = r["applied_routing_version"]
        require(r["observed_deployment_id"] == dep and type(ver) is int and ver >= 0
                and type(health["routing_version"]) is int and health["routing_version"] == ver
                and type(runtime["applied_routing_version"]) is int
                and runtime["applied_routing_version"] == ver, "ROUTE_VERSION_UNVERIFIED")
        counts = {k: r.get(k) if type(r.get(k)) is int and r[k] >= 0 else None for k in COUNTERS}
        self.emit("GATEWAY_COUNTERS: " + json.dumps({"model": alias, "counts": counts}, sort_keys=True))
        require(all(v == 0 and type(v) is int for v in counts.values()), "GATEWAY_BUSY")
        return dep, ver, r["upstream_base_url"]

    def resolve(self, deadline, services, alias):
        dep, ver, upstream = self.route(deadline, services, alias)
        b = lambda p: self.get(deadline, services["backend"], 8000, p)
        d = b("/api/v1/deployments/" + dep)
        require(d["id"] == dep and d["deployment_type"] == "MANAGED" and d["runtime_status"] == "RUNNING"
                and d["health_status"] == "HEALTHY" and d["retired_at"] is None
                and d["upstream_base_url"] == upstream, "DEPLOYMENT_UNVERIFIED")
        node = uid(d["node_id"])
        n = b("/api/v1/nodes/" + node)
        require(n["id"] == node and origin(n["agent_base_url"]) == self.agent_origin, "AGENT_ORIGIN_CHANGED")
        c = d["container_id"]
        require(type(c) is str and re.fullmatch(r"[0-9a-f]{12,64}", c), "RUNTIME_INSTANCE_UNVERIFIED")
        container, started = self.instance(deadline, c)
        gpus = []
        for assignment in d["gpu_assignments"]:
            gid = uid(assignment["gpu_device_id"])
            gpu = b("/api/v1/gpus/" + gid)
            require(gpu["id"] == gid and gpu["node_id"] == node
                    and re.fullmatch(r"GPU-[0-9a-fA-F-]{36}", gpu["gpu_uuid"]), "GPU_MAPPING_UNVERIFIED")
            gpus.append(gpu["gpu_uuid"])
        require(gpus and len(gpus) == len(set(gpus)), "GPU_MAPPING_UNVERIFIED")
        return dict(deployment=dep, version=ver, upstream=upstream, node=node,
                    origin=self.agent_origin, container=container, started=started, gpus=sorted(gpus))

    def readiness(self, deadline):
        for q in ("document", "analysis", "index"):
            require(self.io.cmd(deadline, "docker", "exec", self.io.redis, "redis-cli", "LLEN", q).strip() == "0",
                    "REDIS_QUEUE_BUSY_OR_UNVERIFIED")
        result = self.io.cmd(deadline, "docker", "exec", "-i", self.io.worker, "python", "-", "readiness", stdin=self.source)
        require(result.strip() == "ACTIVE_ANALYSIS_GUARD: PASS", "ACTIVE_ANALYSIS_UNVERIFIED")

    def sample(self, deadline):
        self.marker_absent()
        services = self.services(deadline)
        worker_instance = self.instance(deadline, services["worker"])
        ids = {a: self.resolve(deadline, services, a) for a in ALIASES}
        require(len({x["version"] for x in ids.values()}) == 1, "DEPLOYMENT_CHANGED")
        key = {"services": services, "agent_worker": worker_instance, "routes": ids,
               "talentscope_worker": self.io.worker, "talentscope_redis": self.io.redis}
        if self.pinned is None:
            self.pinned = key
        require(key == self.pinned, "DEPLOYMENT_CHANGED")
        self.readiness(deadline)
        # Best-effort stored comparisons before the fresh samples; never fallback.
        stored = {}
        for a, i in ids.items():
            try:
                stored[a] = self.get(min(deadline, self.clock()+2), services["backend"], 8000,
                    "/api/v1/observability/runtime/latest?deployment_id="+i["deployment"])
            except Exception:
                stored[a] = None
        for a, i in ids.items():
            begin = self.wall()
            raw = self.io.cmd(min(deadline, self.clock()+DIRECT_TIMEOUT), "docker", "exec", "-i",
                services["worker"], "python", "-B", "-", self.agent_origin, i["deployment"], stdin=AGENT_READER)
            end = self.wall()
            m = json.loads(raw)
            require(m.get("error_code") not in ("AGENT_HTTP_ERROR", "AGENT_READ_FAILED"), "DIRECT_LOOKUP_FAILED")
            sampled, values = direct(m, i, begin, end, self.last[a])
            self.last[a] = sampled
            self.emit("DIRECT_METRICS: " + json.dumps({"model": a, "values": values,
                       "stored_comparison": compare_stored(stored[a], i, sampled, values)}, sort_keys=True))
            require(values[:2] == (0, 0), "RUNTIME_BUSY")
            require(values[2] <= .70, "KV_CACHE_BUSY_OR_UNVERIFIED")
        raw = self.io.cmd(deadline, "nvidia-smi", "--query-gpu=uuid,utilization.gpu", "--format=csv,noheader,nounits")
        targets = sorted({g for i in ids.values() for g in i["gpus"]})
        seen = {}
        for line in raw.splitlines():
            g, v = map(str.strip, line.split(","))
            if g in targets:
                require(g not in seen and re.fullmatch(r"[0-9]{1,3}", v) and 0 <= int(v) <= 100, "GPU_STATUS_UNVERIFIED")
                seen[g] = int(v)
        require(sorted(seen) == targets, "GPU_MAPPING_UNVERIFIED")
        require(self.services(deadline) == services and self.instance(deadline, services["worker"]) == worker_instance,
                "DEPLOYMENT_CHANGED")
        require({a: self.resolve(deadline, services, a) for a in ALIASES} == ids, "DEPLOYMENT_CHANGED")
        self.marker_absent()
        require(self.clock() < deadline and all(0 <= self.wall()-self.last[a] <= DIRECT_AGE for a in ALIASES),
                "DIRECT_STALE_OR_TIMEOUT")
        values = [seen[g] for g in targets]
        self.emit("DIRECT_GPU_SAMPLE: " + json.dumps(values))
        return values


def acceptable(window):
    return len(window) == WINDOW and all(len(v) == len(window[0]) and v and
        all(type(x) is int and 0 <= x <= 100 for x in v) for v in window) and all(
        sum(col) <= 30*WINDOW and sum(v >= 90 for v in col) <= 1 for col in zip(*window))


def observe(live, sleep=time.sleep):
    deadline = live.clock()+MAX_WAIT
    window = []
    while live.clock() < deadline:
        try:
            window.append(live.sample(deadline))
            window = window[-WINDOW:]
            live.emit("DIRECT_WINDOW_COUNT: " + str(len(window)))
            if acceptable(window):
                return {"identity": live.pinned, "last": live.last, "window": window, "finished": live.wall()}
        except Exception as exc:
            if isinstance(exc, Blocked) and str(exc) in ("DEPLOYMENT_CHANGED", "EXECUTION_ALREADY_CONSUMED", "AGENT_ORIGIN_CHANGED"):
                raise
            live.emit("DIRECT_SAMPLE_BLOCKER: " + reason(exc))
            window.clear()
        remaining = deadline-live.clock()
        if remaining > 0:
            sleep(min(INTERVAL, remaining))
    raise Blocked("GUARD_TIMEOUT")


def recheck(live, proof):
    live.marker_absent()
    require(0 <= live.wall()-proof["finished"] < STORED_AGE and acceptable(proof["window"]), "ADMISSION_PROOF_EXPIRED")
    require(isinstance(proof["identity"], dict) and set(proof["last"]) == set(ALIASES)
            and all(type(v) in (int, float) and math.isfinite(v) and 0 < v <= proof["finished"]
                    for v in proof["last"].values()), "PROOF_UNVERIFIED")
    live.pinned, live.last = proof["identity"], dict(proof["last"])
    v = live.sample(live.clock()+30)
    require(acceptable(proof["window"][1:]+[v]), "GPU_WINDOW_BUSY")
    require(0 <= live.wall()-proof["finished"] < STORED_AGE, "ADMISSION_PROOF_EXPIRED")
    live.marker_absent()


def reason(exc):
    return str(exc) if isinstance(exc, Blocked) and re.fullmatch(r"[A-Z0-9_]+", str(exc)) else type(exc).__name__


def load_transport(path, redis, worker, source):
    data = Path(path).read_bytes()
    require(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest() == LEGACY_BLOB, "LEGACY_BLOB_MISMATCH")
    spec = importlib.util.spec_from_file_location("pinned_v43_guard", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    require((mod.MAX_WAIT, mod.INTERVAL, mod.WINDOW, mod.MAX_AGE) == (MAX_WAIT, INTERVAL, WINDOW, STORED_AGE), "LEGACY_POLICY_MISMATCH")
    return mod.Live(redis, worker, source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("observe", "recheck"))
    for name in ("legacy", "redis", "worker", "source", "marker", "agent-origin", "proof"):
        parser.add_argument("--"+name, required=True)
    a = parser.parse_args()
    try:
        require(Path(a.marker) == Path.home()/".local/share/talentscope-v49/e1-execution-consumed", "MARKER_PATH_UNVERIFIED")
        source = Path(a.source).read_bytes()
        require(hashlib.sha256(source).hexdigest() == R3_SOURCE_SHA256, "READINESS_PROBE_MISMATCH")
        parent = Path(a.proof).parent
        ps = parent.stat()
        require(parent.is_absolute() and parent.resolve() == parent and parent.is_dir()
                and ps.st_uid == os.getuid() and ps.st_mode & 0o077 == 0, "PROOF_DIRECTORY_UNVERIFIED")
        live = Live(load_transport(a.legacy, a.redis, a.worker, a.source), a.agent_origin, source.decode(), a.marker)
        live.marker_absent()
        if a.mode == "observe":
            proof = observe(live)
            fd = os.open(a.proof, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(proof, f)
            print("DIRECT_DUAL_ADMISSION: PASS (observation only; no reservation)")
        else:
            fd = os.open(a.proof, os.O_RDONLY|os.O_NOFOLLOW)
            with os.fdopen(fd) as f:
                s = os.fstat(f.fileno())
                require(stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid() and s.st_mode & 0o077 == 0 and s.st_size <= 65536, "PROOF_UNVERIFIED")
                recheck(live, json.load(f))
            print("DIRECT_FINAL_RECHECK: PASS (no approval consumed)")
        return 0
    except Exception as exc:
        print("DIRECT_ADMISSION_BLOCKER:", reason(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
