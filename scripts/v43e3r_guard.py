#!/usr/bin/env python3
"""Read-only, bounded admission observation for the V43-E3R replay."""
import datetime as dt
import json
import re
import subprocess
import sys
import time
import uuid
from collections import deque

ALIAS = "qwen3-14b"
MAX_WAIT = 300
INTERVAL = 5
WINDOW = 7
MAX_AGE = 60
MODEL_DIR = "/home/openlink/ai-modelops"


class Blocked(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def uid(value):
    require(type(value) is str, "IDENTITY_UNVERIFIED")
    try:
        require(str(uuid.UUID(value)) == value, "IDENTITY_UNVERIFIED")
    except ValueError:
        raise Blocked("IDENTITY_UNVERIFIED") from None
    return value


def zero(value):
    return type(value) is int and value == 0


def ready(body):
    require(body["status"] == "READY" and body["database_connected"] is True
            and body["using_last_known_good_routes"] is False, "GATEWAY_NOT_READY")


def route_identity(body):
    require(body["alias"] == ALIAS and body["enabled"] is True
            and body["traffic_state"] == "SERVING" and body["api_type"] == "CHAT"
            and body["runtime_status"] == "RUNNING"
            and body["health_status"] == "HEALTHY", "ROUTE_NOT_READY")
    deployment = uid(body["active_deployment_id"])
    require(body["observed_deployment_id"] == deployment, "ROUTE_IDENTITY_UNVERIFIED")
    version = body["applied_routing_version"]
    require(type(version) is int and version >= 0, "ROUTE_VERSION_UNVERIFIED")
    require(all(zero(body[k]) for k in (
        "inflight_requests", "unbound_requests", "global_unbound_requests",
        "observed_deployment_inflight_requests")), "GATEWAY_BUSY")
    return deployment, version


def metrics(body, deployment, container, started, now):
    items = body["items"]
    require(type(items) is list and len(items) == 1, "METRICS_UNVERIFIED")
    m = items[0]
    require(m["deployment_id"] == deployment and m["availability"] == "AVAILABLE"
            and m["runtime_status"] == "RUNNING" and m["retired_at"] is None
            and m["source"] == "VLLM_PROMETHEUS"
            and m["runtime_instance"]["container_id"] == container
            and m["runtime_instance"]["started_at"] == started, "METRICS_UNVERIFIED")
    sampled = dt.datetime.fromisoformat(m["sampled_at"].replace("Z", "+00:00"))
    require(sampled.tzinfo is not None, "METRICS_TIME_UNVERIFIED")
    require(0 <= (now - sampled).total_seconds() <= MAX_AGE, "METRICS_STALE")
    require(zero(m["num_requests_running"]) and zero(m["num_requests_waiting"]),
            "RUNTIME_BUSY")
    kv = m["kv_cache_usage_ratio"]
    require(type(kv) in (int, float) and 0 <= kv <= 0.70, "KV_CACHE_BUSY_OR_UNVERIFIED")


def gpu_values(raw, targets):
    seen = {}
    for line in raw.splitlines():
        fields = [p.strip() for p in line.split(",")]
        require(len(fields) == 2, "GPU_STATUS_UNVERIFIED")
        name, value = fields
        if name not in targets:
            continue
        require(name not in seen and re.fullmatch(r"[0-9]{1,3}", value)
                and 0 <= int(value) <= 100, "GPU_STATUS_UNVERIFIED")
        seen[name] = int(value)
    require(set(seen) == set(targets) and bool(seen), "GPU_MAPPING_UNVERIFIED")
    return tuple(seen[name] for name in targets)


def acceptable(window):
    return len(window) == WINDOW and all(
        sum(values) <= 30 * WINDOW and sum(v >= 90 for v in values) <= 1
        for values in zip(*window)
    )


def observe(sample, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + MAX_WAIT
    window = deque(maxlen=WINDOW)
    identity = None
    reason = "OBSERVATION_INCOMPLETE"
    while clock() < deadline:
        try:
            key, values = sample(deadline)
            require(clock() < deadline, "GUARD_TIMEOUT")
            if identity is None:
                identity = key
            require(key == identity, "DEPLOYMENT_CHANGED")
            window.append(values)
            if acceptable(window):
                return
            reason = "GPU_WINDOW_BUSY"
        except Blocked as exc:
            if str(exc) == "DEPLOYMENT_CHANGED":
                raise
            reason = str(exc)
            window.clear()
        except (KeyError, TypeError, ValueError, AttributeError, OSError,
                subprocess.SubprocessError):
            reason = "STATUS_UNVERIFIED"
            window.clear()
        remaining = deadline - clock()
        if remaining <= 0:
            break
        sleep(min(INTERVAL, remaining))
    raise Blocked("GUARD_TIMEOUT_" + reason)


class Live:
    def __init__(self, redis, worker, runner):
        require(all(re.fullmatch(r"[0-9a-f]{12,64}", s) for s in (redis, worker)),
                "CONTAINER_ID_UNVERIFIED")
        self.redis, self.worker, self.runner = redis, worker, runner
        self.pinned = None

    def cmd(self, deadline, *args, stdin=None):
        remaining = deadline - time.monotonic()
        require(remaining > 0, "GUARD_TIMEOUT")
        return subprocess.run(args, input=stdin, text=True, capture_output=True,
                              check=True, timeout=min(8, remaining)).stdout

    def service(self, deadline, name):
        raw = self.cmd(deadline, "docker", "ps", "--no-trunc", "--quiet",
                       "--filter", "label=com.docker.compose.service=" + name,
                       "--filter", "label=com.docker.compose.project=compose")
        ids = raw.split()
        require(len(ids) == 1 and re.fullmatch(r"[0-9a-f]{64}", ids[0]),
                "MODELOPS_SERVICE_UNVERIFIED")
        label = self.cmd(deadline, "docker", "inspect", "--format",
                         '{{index .Config.Labels "com.docker.compose.project.working_dir"}}',
                         ids[0]).strip()
        require(label in (MODEL_DIR, MODEL_DIR + "/deploy/compose"),
                "MODELOPS_PROJECT_UNVERIFIED")
        return ids[0]

    def get(self, deadline, container, port, path):
        # Fixed local read-only GET. No redirects, credentials or external URLs.
        code = (
            "import sys,urllib.request,json;"
            "no_redirect=type('NoRedirect',(urllib.request.HTTPRedirectHandler,),"
            "{'redirect_request':lambda *a,**kw:None});"
            "op=urllib.request.build_opener(urllib.request.ProxyHandler({}),no_redirect());"
            "r=op.open('http://127.0.0.1:'+sys.argv[1]+sys.argv[2],timeout=4);"
            "assert r.geturl()=='http://127.0.0.1:'+sys.argv[1]+sys.argv[2];"
            "data=r.read(1048577);assert len(data)<=1048576;"
            "print(json.dumps(json.loads(data)))"
        )
        return json.loads(self.cmd(deadline, "docker", "exec", container,
                                   "python", "-c", code, str(port), path))

    def sample(self, deadline):
        gateway = self.service(deadline, "gateway")
        backend = self.service(deadline, "backend")
        g = lambda path: self.get(deadline, gateway, 8080, path)
        b = lambda path: self.get(deadline, backend, 8000, path)
        route_path = "/internal/v1/routes/" + ALIAS + "/runtime"
        health = g("/ready")
        ready(health)
        runtime = g("/internal/v1/runtime")
        ready(runtime)
        route = g(route_path)
        deployment, version = route_identity(route)
        require(type(health["routing_version"]) is int
                and health["routing_version"] == version
                and runtime["applied_routing_version"] == version, "ROUTE_VERSION_CHANGED")
        d = b("/api/v1/deployments/" + deployment)
        require(d["id"] == deployment and d["deployment_type"] == "MANAGED"
                and d["runtime_status"] == "RUNNING" and d["health_status"] == "HEALTHY"
                and d["retired_at"] is None
                and d["upstream_base_url"] == route["upstream_base_url"],
                "DEPLOYMENT_UNVERIFIED")
        container = d["container_id"]
        require(type(container) is str and re.fullmatch(r"[0-9a-f]{12,64}", container),
                "RUNTIME_INSTANCE_UNVERIFIED")
        actual = self.cmd(deadline, "docker", "inspect", "--format",
                          "{{.Id}} {{.State.Running}} {{.State.StartedAt}}", container).split()
        require(len(actual) == 3 and actual[0].startswith(container)
                and actual[1] == "true", "RUNTIME_INSTANCE_UNVERIFIED")
        assignments = d["gpu_assignments"]
        require(type(assignments) is list and bool(assignments), "GPU_MAPPING_UNVERIFIED")
        targets = []
        for assignment in assignments:
            gpu_id = uid(assignment["gpu_device_id"])
            gpu = b("/api/v1/gpus/" + gpu_id)
            require(gpu["id"] == gpu_id and gpu["node_id"] == d["node_id"]
                    and type(gpu["gpu_uuid"]) is str
                    and re.fullmatch(r"GPU-[0-9a-fA-F-]{36}", gpu["gpu_uuid"]),
                    "GPU_MAPPING_UNVERIFIED")
            targets.append(gpu["gpu_uuid"])
        require(len(set(targets)) == len(targets), "GPU_MAPPING_UNVERIFIED")
        targets = tuple(sorted(targets))
        key = (gateway, backend, deployment, version, actual[0], actual[2], targets)
        if self.pinned is None:
            self.pinned = key
        require(key == self.pinned, "DEPLOYMENT_CHANGED")
        for q in ("document", "analysis", "index"):
            count = self.cmd(deadline, "docker", "exec", self.redis,
                             "redis-cli", "LLEN", q).strip()
            require(count == "0", "REDIS_QUEUE_BUSY_OR_UNVERIFIED")
        # Reuse the existing read-only active-analysis and settings guard.
        with open(self.runner, encoding="utf-8") as f:
            result = self.cmd(deadline, "docker", "exec", "-i", self.worker,
                              "python", "-", "readiness", stdin=f.read())
        require(result.strip() == "ACTIVE_ANALYSIS_GUARD: PASS", "ACTIVE_ANALYSIS_UNVERIFIED")
        body = b("/api/v1/observability/runtime/latest?deployment_id=" + deployment)
        metrics(body, deployment, actual[0], actual[2], dt.datetime.now(dt.timezone.utc))
        values = gpu_values(self.cmd(deadline, "nvidia-smi", "--query-gpu=uuid,utilization.gpu",
                                     "--format=csv,noheader,nounits"), targets)
        require(route_identity(g(route_path)) == (deployment, version), "DEPLOYMENT_CHANGED")
        require(self.cmd(deadline, "docker", "inspect", "--format",
                         "{{.Id}} {{.State.Running}} {{.State.StartedAt}}",
                         container).split() == actual, "DEPLOYMENT_CHANGED")
        require(self.service(deadline, "gateway") == gateway
                and self.service(deadline, "backend") == backend, "DEPLOYMENT_CHANGED")
        return key, values


def main():
    try:
        require(len(sys.argv) == 4, "GUARD_ARGUMENTS")
        observe(Live(*sys.argv[1:]).sample)
    except Blocked as exc:
        print("RUNNER_BLOCKER: " + str(exc))
        return 1
    print("GPU_GUARD: PASS (7 consecutive samples; target GPU only)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
