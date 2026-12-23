"""Opt-in R4-R3B FINAL observation only. No AI, marker writer or CLI.

The R4-R2 host wrapper must bind its existing verified early receipt, source,
identity, marker and pinned final-safety callback before invoking this module.
Old guards (including early and pre-dispatch) remain unchanged.
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import time

import v49e3b_call_guard as g
import v49e3d_shared as shared

RECOVERY_LIMIT = 1
EARLY_CEILING = 180
FINAL_CEILING = 240
PRECALL_RESERVE = 60
RECHECK_LIMIT = 30
LIMIT = shared.LIMIT

# Do not change the original pinned R4/R5 blob. Replace only its exact
# HTTP-error receiver in this explicit opt-in view. Never forward raw bodies.
OLD_HTTP = '''except urllib.error.HTTPError as e:
    code="AGENT_HTTP_ERROR"
    try:
        body=json.loads(e.read(65536))
        if body.get("error",{}).get("code")=="DOCKER_ERROR": code="DOCKER_ERROR"
    except Exception: pass
    print(json.dumps({"error_code":code}))
'''
NEW_HTTP = '''except urllib.error.HTTPError as e:
    out={"error_code":"AGENT_HTTP_ERROR"}
    try:
        raw=e.read(65537)
        if len(raw)>65536: raise ValueError()
        def unique(items):
            obj={}
            for k,v in items:
                if k in obj: raise ValueError()
                obj[k]=v
            return obj
        err=json.loads(raw,object_pairs_hook=unique).get("error",{})
        if err.get("code")=="DOCKER_ERROR":
            out={"error_code":"DOCKER_ERROR"}
            d=err.get("details")
            if (e.code==502 and e.geturl()==url and isinstance(d,dict)
                and set(d)=={"schema","phase","operation","kind","exception_type","recoverable"}
                and d["schema"]=="RUNTIME_DOCKER_READ_V1"
                and d["phase"] in ("BEFORE","AFTER")
                and d["operation"] in ("VERSION","LIST")
                and d["kind"]=="READ_TIMEOUT" and d["exception_type"]=="ReadTimeout"
                and d["recoverable"] is True):
                out["docker_read_fault"]=d
    except Exception: pass
    print(json.dumps(out,sort_keys=True))
'''


def classified(d):
    return (isinstance(d, dict)
            and set(d) == {"schema", "phase", "operation", "kind", "exception_type", "recoverable"}
            and d["schema"] == "RUNTIME_DOCKER_READ_V1"
            and d["phase"] in ("BEFORE", "AFTER")
            and d["operation"] in ("VERSION", "LIST")
            and d["kind"] == "READ_TIMEOUT"
            and d["exception_type"] == "ReadTimeout" and d["recoverable"] is True)


class ReadTimeoutCandidate(g.Hold):
    """Only the exact 502 contract, not an accepted observation."""

    def __init__(self, phase, operation):
        super().__init__("METRICS_DOCKER_READ_TIMEOUT")
        g.require(phase in ("BEFORE", "AFTER") and operation in ("VERSION", "LIST"),
                  "DOCKER_ERROR")
        self.phase, self.operation = phase, operation


class PairReadTimeout(g.Hold):
    def __init__(self, faults):
        super().__init__("METRICS_DOCKER_READ_TIMEOUT")
        # Fixed aliases and enums only, never an exception message.
        g.require(faults and set(faults) <= set(g.ALIASES) and
                  all(type(v) is ReadTimeoutCandidate for v in faults.values()), "DOCKER_ERROR")
        self.faults = {a: {"phase": v.phase, "operation": v.operation}
                       for a, v in faults.items()}


class ReadOnlyR4:
    def __init__(self, r4):
        self.r4 = r4
        g.require(r4.AGENT_READER.count(OLD_HTTP) == 1, "READER_CONTRACT_CHANGED")
        self.AGENT_READER = r4.AGENT_READER.replace(OLD_HTTP, NEW_HTTP)

    def __getattr__(self, name):
        return getattr(self.r4, name)

    def direct(self, m, identity, begin, end, previous):
        # Original validation order (including timing) is mandatory.
        try:
            return self.r4.direct(m, identity, begin, end, previous)
        except self.r4.Blocked as exc:
            if (str(exc) == "DOCKER_ERROR" and set(m) == {"error_code", "docker_read_fault"}
                    and classified(m["docker_read_fault"])):
                d = m["docker_read_fault"]
                raise ReadTimeoutCandidate(d["phase"], d["operation"]) from None
            raise


class RecoveryObserver(g.TargetObserver):
    """Existing Fast/R5 read transport with the opt-in, strict 502 receiver.

    Each instance is used by one alias only. An error is not a sample; a
    second independent identity/readiness check is required even to classify
    an interrupted sample as a recovery candidate.
    """

    def __init__(self, fast, r5, r4, io, source, marker, *, expected_identity,
                 expected_key, key_hash, last, clock=time.monotonic, wall=time.time):
        g.require(isinstance(expected_identity, dict) and expected_identity and
                  type(expected_key) is str and g.CLIENT_KEY.fullmatch(expected_key)
                  and expected_key not in (".", "..")
                  and hashlib.sha256(expected_key.encode()).hexdigest() == key_hash,
                  "SHARED_CHAIN")
        g.require(isinstance(last, dict) and set(last) == set(g.ALIASES)
                  and all(g.number(v, 0, 1e12) and v > 0 for v in last.values()), "SHARED_CHAIN")
        super().__init__(fast, r5, ReadOnlyR4(r4), io, source, marker,
                         expected_identity=expected_identity, clock=clock, wall=wall)
        self.fast.client_key, self.fast.client_pinned = expected_key, True
        self.policy_pin = LIMIT
        self.fast.last.update(last)

    def observe(self, alias, deadline):
        b = self.fast
        # Keep the existing observer's entire successful path. Record its
        # verified pre-identity/policy for the failure path only.
        identity_read = b.identity
        before = []

        def track(end, key, phase):
            result = identity_read(end, key, phase)
            if phase == "before":
                before.append(deepcopy(result))
            return result

        b.identity = track
        try:
            return super().observe(alias, deadline)
        except ReadTimeoutCandidate:
            self.marker.check()
            g.require(self.clock() < deadline and len(before) == 1, "OBSERVATION_TIMEOUT")
            identity, policy = before[0]
            g.require(identity == self.identity_pin, "DEPLOYMENT_CHANGED")
            g.require(g.policy_fields(policy) == LIMIT and policy["state"] == "READY",
                      "CLIENT_POLICY_CHANGED")
            # Discard the failed sample; validate identity, policy and local
            # workload again, under the same deadline. No GET retry here.
            key = json.loads(self.io.cmd(deadline, "docker", "exec", self.io.worker,
                                         "python", "-B", "-c", self.r5.CLIENT_READER))
            g.require(key == b.client_key, "CLIENT_CHANGED")
            after, post = identity_read(deadline, key, "after")
            g.require(after == identity, "DEPLOYMENT_CHANGED")
            g.require(g.policy_fields(post) == LIMIT and post["state"] == "READY",
                      "CLIENT_POLICY_CHANGED")
            b.readiness(deadline)
            self.marker.check()
            g.require(self.clock() < deadline, "OBSERVATION_TIMEOUT")
            raise
        finally:
            b.identity = identity_read


def assess_one(alias, ob, now):
    """Do not hide a fatal peer when the other read timed out."""
    g.require(ob.alias == alias, "MODEL_UNVERIFIED")
    m = ob.sample["models"][alias]
    delta = now - ob.observed_mono
    g.require(g.number(delta, 0, g.DIRECT_AGE) and
              g.number(m["age_seconds"] + delta, 0, g.DIRECT_AGE), "DIRECT_STALE_OR_TIMEOUT")
    g.require(g.policy_fields(ob.sample["policy"]) == LIMIT, "CLIENT_POLICY_CHANGED")
    decision = g.evaluate(ob.sample, alias)
    fatal = set(decision.blockers) - g.WAITABLE
    if fatal:
        raise g.Hold(sorted(fatal)[0])


def read_pair(observers, pin, worker, redis, deadline, *, clock=time.monotonic):
    """Drain both reads; any fatal error wins over a recoverable peer."""
    g.require(set(observers) == set(g.ALIASES), "MODEL_UNVERIFIED")
    pair, faults, fatal = {}, {}, []
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {a: pool.submit(observers[a].observe, a, deadline) for a in g.ALIASES}
        for alias, job in jobs.items():
            try:
                pair[alias] = job.result()
            except ReadTimeoutCandidate as exc:
                # Exact classification only; subclasses aren't trusted.
                if type(exc) is ReadTimeoutCandidate:
                    faults[alias] = exc
                else:
                    fatal.append(g.Hold("DOCKER_ERROR"))
            except Exception as exc:
                fatal.append(exc)
    if fatal:
        raise fatal[0]
    g.require(clock() < deadline, "OBSERVATION_TIMEOUT")
    identity = observers[g.ALIASES[0]].identity_pin
    shared.validate_identity(identity, pin, worker, redis)
    g.require(all(o.identity_pin == identity for o in observers.values()), "DEPLOYMENT_CHANGED")
    for alias, ob in pair.items():
        assess_one(alias, ob, clock())
    if faults:
        raise PairReadTimeout(faults)
    return pair


def window_receipt(pair, round_id, stage, streak, busy):
    # Numeric allowlist only; never emit identity, client key, HTTP response
    # or the direct error body. These describe a completed observation.
    models = {}
    for alias in g.ALIASES:
        ob = pair[alias]
        m = ob.sample["models"][alias]
        models[alias] = dict(
            before=g.counts(m["before"]), after=g.counts(m["after"]),
            capacity=m["capacity"], values=list(m["values"]),
            age_seconds=m["age_seconds"], scrape_seconds=m["scrape_seconds"],
            gpu=list(ob.sample["gpu"]), client=ob.sample["policy"]["inflight"])
    return "R43B_WINDOW " + json.dumps(dict(round=round_id, stage=stage,
        streak=streak, blockers=sorted(busy), models=models), sort_keys=True, allow_nan=False)


def final_window(read, marker, safety, *, early_spent, stage_start,
                 clock=time.monotonic, sleep=time.sleep, emit=print):
    """R4-R2 final window + one classified observation reset, same budget.

    Clock covers setup (stage_start is captured before setup), both reads,
    sleep, errors, observation refresh and final safety. Never retries a
    safety callback or any non-read operation on failure. Returns only a
    candidate snapshot and timing metadata, not execution authority.
    """
    g.require((g.TOTAL_WAIT, g.CALL_WAIT, g.INTERVAL, shared.r4.WINDOW,
               g.DIRECT_AGE, shared.r4.STORED_AGE) == (300, 45, 5, 7, 10, 60),
              "R4_POLICY_CHANGED")
    g.require(g.number(early_spent, 0, EARLY_CEILING) and 0 < early_spent < EARLY_CEILING
              and g.number(stage_start, 0, clock()), "SHARED_CHAIN")
    deadline = stage_start + FINAL_CEILING - early_spent
    round_id = recoveries = 0

    def pause():
        g.require(clock() < deadline, "SHARED_TIMEOUT")
        sleep(min(g.INTERVAL, deadline - clock()))
        g.require(clock() < deadline, "SHARED_TIMEOUT")

    def attempt(until):
        marker.check()
        g.require(clock() < until, "OBSERVATION_TIMEOUT")
        pair = read(until)
        marker.check()
        g.require(clock() < until, "OBSERVATION_TIMEOUT")
        return pair, shared.assess(pair, clock())

    def recover(exc, phase, until):
        nonlocal recoveries
        marker.check()
        g.require(type(exc) is PairReadTimeout, "DOCKER_ERROR")
        g.require(clock() < until and clock() < deadline, "OBSERVATION_TIMEOUT")
        g.require(recoveries < RECOVERY_LIMIT, "METRICS_RECOVERY_EXHAUSTED")
        recoveries += 1
        emit("R43B_METRICS_REFRESH " + json.dumps(dict(
            round=round_id, stage=phase, count=recoveries, streak=0,
            faults=exc.faults, cumulative_seconds=round(early_spent+clock()-stage_start, 3)),
            sort_keys=True))
        pause()

    while clock() < deadline:
        round_id += 1
        streak = 0
        try:
            while streak < shared.r4.WINDOW:
                pair, busy = attempt(deadline)
                streak = 0 if busy else streak + 1
                emit(window_receipt(pair, round_id, "observe", streak, busy))
                if streak < shared.r4.WINDOW:
                    pause()
        except PairReadTimeout as exc:
            recover(exc, "observe", deadline)
            continue
        observed = clock()
        g.require(observed < deadline and not shared.assess(pair, observed), "SHARED_EXPIRED")
        expiry = min(deadline, observed + shared.r4.STORED_AGE)
        marker.check()
        safety(round_id, expiry)
        marker.check()
        recheck_start = clock()
        g.require(recheck_start < expiry, "SHARED_EXPIRED")
        recheck_end = min(expiry, recheck_start + RECHECK_LIMIT)
        try:
            pair, busy = attempt(recheck_end)
        except PairReadTimeout as exc:
            recover(exc, "recheck", recheck_end)
            continue
        emit(window_receipt(pair, round_id, "recheck", 0 if busy else 1, busy))
        if busy:
            pause()
            continue
        marker.check()
        now = clock()
        spent = early_spent + now - stage_start
        g.require(now < recheck_end and not shared.assess(pair, now), "SHARED_EXPIRED")
        g.require(0 < spent < FINAL_CEILING and g.TOTAL_WAIT-spent >= PRECALL_RESERVE,
                  "SHARED_RESERVE")
        return pair, dict(round=round_id, recoveries=recoveries, observed_end=observed,
                          recheck_start=recheck_start, expiry=recheck_end, end=now,
                          spent=spent, precall_remaining=g.TOTAL_WAIT-spent)
    raise g.Hold("SHARED_TIMEOUT")


def run_final(observers, pin, worker, redis, marker, safety, *, early_spent,
              stage_start, clock=time.monotonic, sleep=time.sleep, emit=print):
    """Actual read-only transport integration; caller retains existing pins,
    prior-receipt verification and final-safety callback. No default switch."""
    g.require(marker.expected is None and marker.path.name == "e3e-r4-execution-consumed"
              and set(observers) == set(g.ALIASES) and
              len({id(o.fast) for o in observers.values()}) == len(g.ALIASES) and
              all(type(o) is RecoveryObserver and o.marker is marker
                  and o.expected_identity_bound and o.policy_pin == LIMIT
                  and type(o.fast.source) is str
                  and hashlib.sha256(o.fast.source.encode()).hexdigest() == o.r5.SOURCE_SHA
                  for o in observers.values()), "RECOVERY_CONTEXT_UNVERIFIED")
    identity = observers[g.ALIASES[0]].identity_pin
    shared.validate_identity(identity, pin, worker, redis)
    g.require(all(o.identity_pin == identity for o in observers.values()), "DEPLOYMENT_CHANGED")
    g.require(len({o.fast.client_key for o in observers.values()}) == 1, "CLIENT_CHANGED")
    pair, state = final_window(
        lambda end: read_pair(observers, pin, worker, redis, end, clock=clock),
        marker, safety, early_spent=early_spent, stage_start=stage_start,
        clock=clock, sleep=sleep, emit=emit)
    state["identity"] = deepcopy(identity)
    state["last"] = {a: observers[a].fast.last[a] for a in g.ALIASES}
    return pair, state


def verify_candidate_fresh(pair, state, marker, *, clock=time.monotonic):
    """Revalidate a candidate before existing read-only handoff; no marker write."""
    marker.check()
    now = clock()
    g.require(0 <= now-state["end"] < 5 and now < state["expiry"]
              and state["spent"] + now-state["end"] < FINAL_CEILING
              and g.TOTAL_WAIT-state["spent"]-(now-state["end"]) >= PRECALL_RESERVE
              and not shared.assess(pair, now), "SHARED_EXPIRED")
