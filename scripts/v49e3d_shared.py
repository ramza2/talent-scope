"""Explicit shared preflight. No inference, approval writer or R4 fallback."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import time

import v49e1r4_guard as r4
import v49e1r5_shadow as r5
import v49e1r5_fast as fast
import v49e3b_call_guard as g
from v49e3b_call_guard import require

LIMIT = (1, None, None, None)
STAGES = ("early", "observe", "recheck", "handoff")


def history(out):
    folder = out / "e3d.r2.OhuWWkss"

    def lines(name):
        p = folder / name
        require(p.resolve() == p and p.is_file() and p.stat().st_uid == os.getuid()
                and p.stat().st_size < 65536, "R2_FILE")
        return p.read_text().splitlines()

    fixture = lines("fixture.log")
    early = lines("early.log")
    require("E3DR2_FIXTURE: PASS" in fixture and
            "E3D_DOCKER_EXEC_PIPE_PASS (LLM, VLM, 429; fake only)" in fixture and
            sum(x.startswith("SYNTHETIC_LOAD_CHECK ") for x in fixture) == 6
            and early[-1].startswith("EARLY_GATEWAY_ADMISSION: HOLD")
            and not any("EARLY_GATEWAY_ADMISSION: PASS" in line for line in early),
            "R2_HISTORY")
    blocked = [json.loads(x.split(": ", 1)[1]) for x in early
               if x.startswith("EARLY_GATEWAY_MODEL_BLOCKER: ")]
    require(blocked == [dict(attempt=i, model=g.ALIASES[0], reason="GATEWAY_BUSY")
                        for i in range(1, 9)], "R2_BLOCKERS")


def validate_identity(identity, pin, worker, redis):
    require(identity["services"] == pin["services"]
            and identity["instances"] == pin["service_instances"]
            and identity["talentscope_worker"] == worker != redis
            and identity["talentscope_redis"] == redis
            and set(identity["routes"]) == set(pin["routes"]) == set(g.ALIASES),
            "DEPLOYMENT_CHANGED")
    for alias, route in identity["routes"].items():
        old = pin["routes"][alias]
        require(route["gpus"] and set(route) == set(old) | {"gpus"}
                and all(route[k] == v for k, v in old.items()), "ROUTE_CHANGED")
    a, b = g.ALIASES
    require(set(identity["routes"][a]["gpus"]).isdisjoint(identity["routes"][b]["gpus"]),
            "GPU_OVERLAP")


def assess(pair, now):
    busy = set()
    for alias in g.ALIASES:
        ob = pair[alias]
        m = ob.sample["models"][alias]
        delta = now - ob.observed_mono
        require(ob.alias == alias and 0 <= delta <= g.DIRECT_AGE and
                0 <= m["age_seconds"] + delta <= g.DIRECT_AGE, "DIRECT_STALE_OR_TIMEOUT")
        require(g.policy_fields(ob.sample["policy"]) == LIMIT, "CLIENT_POLICY_CHANGED")
        decision = g.evaluate(ob.sample, alias)
        fatal = set(decision.blockers) - g.WAITABLE
        if fatal:
            raise g.Hold(sorted(fatal)[0])
        busy.update(decision.blockers)
        # Both concurrent observers see both route counters. A late full
        # counter on the peer's read must also invalidate this pair.
        for name, route in ob.sample["models"].items():
            if any(route[phase][k] >= g.CAPACITY[name] for phase in ("before", "after")
                   for k in ("inflight_requests", "observed_deployment_inflight_requests")):
                busy.add("TARGET_GATEWAY_BUSY")
    return busy


def window(read, marker, deadline, count, clock=time.monotonic, sleep=time.sleep):
    streak = 0
    while clock() < deadline:
        marker.check()
        pair = read(deadline)
        busy = assess(pair, clock())
        streak = 0 if busy else streak + 1
        print("SHARED_WINDOW", json.dumps(dict(streak=streak, blockers=sorted(busy),
            models={a: dict(o.sample["models"][a], gpu=o.sample["gpu"],
                            client=o.sample["policy"]["inflight"]) for a, o in pair.items()})),
            flush=True)
        marker.check()
        require(clock() < deadline, "SHARED_TIMEOUT")
        if streak == count:
            require(not assess(pair, clock()), "SHARED_BUSY")
            return pair
        sleep(min(g.INTERVAL, max(0, deadline-clock())))
    raise g.Hold("SHARED_TIMEOUT")


def transition(tmp, mode, worker, redis, key_hash, out, expected_key=None):
    """Private E2 tmpfs carries only run-local identity, timestamps and budget."""
    history(out)
    index = STAGES.index(mode)
    start = time.monotonic()
    previous = None
    spent = 0.0
    if index:
        path = tmp / ("shared-" + STAGES[index-1] + ".json")
        require(path.resolve() == path and path.is_file() and path.stat().st_uid == os.getuid()
                and path.stat().st_mode & 0o077 == 0 and path.stat().st_size < 65536, "SHARED_STATE")
        previous = json.loads(path.read_bytes())
        spent = previous["spent"]
        require(previous["phase"] == STAGES[index-1] and previous["key"] == key_hash
                and 0 < spent < g.TOTAL_WAIT and previous["end"] <= start, "SHARED_CHAIN")
    source = (tmp / "source.py").read_bytes()
    require(fast.git_blob((tmp / "guard.py").read_bytes()) == r4.LEGACY_BLOB
            and hashlib.sha256(source).hexdigest() == r5.SOURCE_SHA, "SOURCE_CHANGED")
    pin = json.loads((tmp / "node-pin.json").read_bytes())

    def transport():
        return r4.load_transport(tmp / "guard.py", redis, worker, tmp / "source.py")

    if mode == "handoff":
        validate_identity(previous["identity"], pin, worker, redis)
        require(time.monotonic()-previous["end"] < 5, "RECHECK_EXPIRED")
        return previous, source.decode(), transport()

    marker = g.MarkerBinding(out / "e1-execution-consumed")
    marker.check()
    end = start + min(g.TOTAL_WAIT-spent, dict(early=45, observe=300, recheck=30)[mode])
    if mode == "recheck":
        end = min(end, previous["end"] + r4.STORED_AGE)
    require(start < end, "SHARED_EXPIRED")
    observers = {}
    for alias in g.ALIASES:
        io = transport()
        key = json.loads(io.cmd(end, "docker", "exec", worker, "python", "-B", "-c", r5.CLIENT_READER))
        require(g.CLIENT_KEY.fullmatch(key) and key not in (".", "..")
                and hashlib.sha256(key.encode()).hexdigest() == key_hash
                and (mode == "early" or key == expected_key), "CLIENT_CHANGED")
        ob = g.TargetObserver(fast, r5, r4, io, source.decode(), marker,
                              expected_identity=previous["identity"] if previous else None)
        ob.fast.client_key, ob.fast.client_pinned = key, True
        ob.policy_pin = LIMIT
        if previous:
            ob.fast.last.update(previous["last"])
        observers[alias] = ob

    with ThreadPoolExecutor(max_workers=2) as pool:
        def read(deadline):
            jobs = {a: pool.submit(o.observe, a, deadline) for a, o in observers.items()}
            pair = {a: job.result() for a, job in jobs.items()}
            identity = observers[g.ALIASES[0]].identity_pin
            validate_identity(identity, pin, worker, redis)
            require(all(o.identity_pin == identity for o in observers.values()), "DEPLOYMENT_CHANGED")
            return pair

        pair = window(read, marker, end, r4.WINDOW if mode == "observe" else 1)
    marker.check()
    now = time.monotonic()
    require(now < end and not assess(pair, now), "SHARED_EXPIRED")
    state = dict(phase=mode, identity=observers[g.ALIASES[0]].identity_pin,
                 last={a: o.fast.last[a] for a, o in observers.items()},
                 key=key_hash, spent=spent+(now-start), end=now)
    fd = os.open(tmp / ("shared-"+mode+".json"), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(state, f, allow_nan=False)
    require(time.monotonic() < end and not assess(pair, time.monotonic()), "SHARED_EXPIRED")
    print("SHARED_PASS", mode, "cumulative_seconds", round(state["spent"], 3), flush=True)
