"""V49 R5 read-only shadow comparison. No execution proof, reservation or AI calls."""
from __future__ import annotations

import argparse
from collections import Counter, deque
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import sys
import time

ALIASES = ('qwen3-14b', 'qwen25-vl')
COUNTERS = ('inflight_requests', 'unbound_requests', 'global_unbound_requests',
            'observed_deployment_inflight_requests')
WINDOW, STREAK, INTERVAL, MAX_WAIT = 7, 3, 5, 300
R4_BLOB = 'fb2d155aa3cffe0439916d472c29b018dd2bec40'
SOURCE_SHA = 'dc35d3f1517b86b5186afe7072fd0dd0ce26143d7444b06dc81c6518cfbe75d7'
ORIGIN = 'http://host.docker.internal:8100'
CLIENT_READER = ('import os,re,json; k=os.getenv("MODELOPS_CLIENT_KEY", "").strip(); '
                 'print(json.dumps(k if re.fullmatch(r"[A-Za-z0-9._-]{1,120}",k) else None))')


class Hold(RuntimeError):
    pass


def require(ok, code):
    if not ok:
        raise Hold(code)


def reason(exc):
    known = isinstance(exc, Hold) or (type(exc).__name__ == 'Blocked' and
        type(exc).__module__ in ('pinned_r4', 'pinned_v43_guard', 'v49e1r4_guard'))
    return str(exc) if known and re.fullmatch('[A-Z0-9_]+', str(exc)) else type(exc).__name__


def integer(v, low=0):
    return type(v) is int and v >= low


def counts(raw):
    result = {k: raw[k] for k in COUNTERS}
    require(all(integer(v) for v in result.values()), 'COUNTERS_UNVERIFIED')
    return result


def load_ok(sample, limit):
    """Same fresh joint sample, including route counters on both sides of scrape."""
    ok = True
    for alias in ALIASES:
        m = sample['models'][alias]
        cap = limit if alias == ALIASES[0] else 0
        for observed in (m['before'], m['after']):
            c = counts(observed)
            if (c['inflight_requests'] > cap or c['observed_deployment_inflight_requests'] > cap
                    or c['unbound_requests'] or c['global_unbound_requests']):
                ok = False
        r, w, kv = m['values']
        require(integer(r) and integer(w) and type(kv) in (int, float)
                and math.isfinite(kv) and 0 <= kv <= 1, 'GAUGES_UNVERIFIED')
        if r > cap or w != 0 or kv > .70:
            ok = False
    return ok


def gpu_ok(samples):
    return len(samples) == WINDOW and all(
        len(v) == len(samples[0]) and v and all(integer(x) and x <= 100 for x in v)
        for v in samples) and all(sum(c) <= 30*WINDOW and sum(x >= 90 for x in c) <= 1
                                 for c in zip(*samples))


def capacity(payload):
    """Explicit argv evidence only: never synthesize runtime defaults."""
    c = payload.get('capacity')
    if not isinstance(c, dict) or c.get('observed') is not True:
        return None
    n = c.get('max_num_seqs')
    return n if integer(n, 1) else None


def policy_state(runtime, concurrency, detail, key, now, stamp):
    """Do not equate a missing limit with a verified free client slot."""
    try:
        require(runtime['status'] == 'READY' and runtime['database_connected'] is True
                and runtime['using_last_known_good'] is False
                and concurrency['policy_snapshot_loaded'] is True
                and concurrency['using_last_known_good'] is False
                and concurrency['scope'] == 'PROCESS_LOCAL'
                and concurrency['client_key'] == detail['client_key'] == key,
                'POLICY_UNVERIFIED')
        require(all(0 <= now-stamp(x['loaded_at']) <= 60
                    for x in (runtime, concurrency, detail)), 'POLICY_STALE')
        limit, current = concurrency['max_concurrent_requests'], concurrency['inflight_requests']
        p = detail['policy']
        require(integer(current) and (limit is None or integer(limit, 1)), 'POLICY_UNVERIFIED')
        require(p is None or (isinstance(p, dict) and all(k in p for k in
                ('max_concurrent_requests', 'max_input_tokens', 'max_output_tokens', 'priority'))),
                'POLICY_UNVERIFIED')
        detail_limit = p['max_concurrent_requests'] if p is not None else None
        require(detail_limit is None or integer(detail_limit, 1), 'POLICY_UNVERIFIED')
        require(detail_limit == limit, 'POLICY_CHANGED')
        fields = {k: p.get(k) if p else None for k in
                  ('max_input_tokens', 'max_output_tokens', 'priority')}
        require(all(v is None or integer(v, 1) for k, v in fields.items() if k != 'priority')
                and (fields['priority'] is None or type(fields['priority']) is int), 'POLICY_UNVERIFIED')
        require(concurrency['enforcing'] is (limit is not None), 'POLICY_UNVERIFIED')
        state = 'UNENFORCED' if limit is None else ('CLIENT_BUSY' if current else 'READY')
        return dict(state=state, limit=limit, inflight=current, **fields)
    except Exception as exc:
        return dict(state='UNVERIFIED', reason=reason(exc))


class Windows:
    """GPU samples stay independent of valid-but-busy load; bad telemetry resets all."""
    def __init__(self):
        self.gpu = deque(maxlen=WINDOW)
        self.r4 = self.r5 = self.load5 = 0
        self.counts = Counter({k: 0 for k in ('valid', 'invalid', 'complete_gpu_windows',
            'r4_load', 'r5_load', 'r5_prerequisites', 'gpu_window', 'r4_would_pass',
            'r5_load_window', 'r5_would_pass')})
        self.policy = None

    def invalid(self):
        self.gpu.clear()
        self.r4 = self.r5 = self.load5 = 0
        self.policy = None
        self.counts['invalid'] += 1

    def accept(self, sample):
        load4, load5 = load_ok(sample, 0), load_ok(sample, 1)
        gpu = sample['gpu']
        require(gpu and all(integer(x) and x <= 100 for x in gpu), 'GPU_UNVERIFIED')
        require(not self.gpu or len(gpu) == len(self.gpu[-1]), 'GPU_MAPPING_CHANGED')
        pol = sample['policy']
        cap = sample['models'][ALIASES[0]]['capacity']
        verified = pol.get('state') == 'READY' and type(cap) is int and cap == 2
        # Never join observations across a change in the applicable client policy.
        if pol != self.policy:
            self.r5 = 0
        self.policy = pol.copy()
        self.gpu.append(tuple(gpu))
        self.r4 = self.r4+1 if load4 else 0
        self.load5 = self.load5+1 if load5 else 0
        self.r5 = self.r5+1 if load5 and verified else 0
        stable = gpu_ok(self.gpu)
        result = dict(r4_load=load4, r5_load=load5, r5_prerequisites=verified,
                      gpu_samples=len(self.gpu), gpu_window=stable,
                      r4_streak=self.r4, r5_streak=self.r5, r5_load_streak=self.load5,
                      r4_would_pass=stable and self.r4 >= WINDOW,
                      r5_load_window=stable and self.load5 >= STREAK,
                      r5_would_pass=stable and self.r5 >= STREAK)
        self.counts['valid'] += 1
        self.counts['complete_gpu_windows'] += len(self.gpu) == WINDOW
        for k in ('r4_load', 'r5_load', 'r5_prerequisites', 'gpu_window',
                  'r4_would_pass', 'r5_load_window', 'r5_would_pass'):
            self.counts[k] += int(result[k])
        return result


def reader(r4):
    """Extend only the pinned reader's sanitized output; no new HTTP endpoint."""
    anchor = '    print(json.dumps(out))'
    require(r4.AGENT_READER.count(anchor) == 1, 'READER_CONTRACT_CHANGED')
    addition = '''    c=m.get("runtime_config")
    c=c if isinstance(c,dict) else {}
    values=c.get("values")
    n=values.get("max_num_seqs") if isinstance(values,dict) else None
    explicit=c.get("explicit_fields")
    invalid=c.get("invalid_fields")
    observed=(c.get("source")=="CONTAINER_ARGV" and c.get("entrypoint")=="VLLM"
        and isinstance(explicit,list) and isinstance(invalid,list)
        and "max_num_seqs" in explicit and "max_num_seqs" not in invalid
        and type(n) is int and n>0)
    out["capacity"]={"observed":observed,"max_num_seqs":n if observed else None}
'''
    bind = '    base,dep=sys.argv[1:]'
    require(r4.AGENT_READER.count(bind) == 1, 'READER_CONTRACT_CHANGED')
    # Same local origin and IPv4 address verified by R4-C-R1. The R5-C wrapper
    # must also revalidate the registered Node and local listening service.
    local = '''
    import socket
    if base!="http://host.docker.internal:8100": raise ValueError()
    addresses={x[4][0] for x in socket.getaddrinfo("host.docker.internal",8100,0,socket.SOCK_STREAM)}
    if addresses!={"172.17.0.1"}: raise ValueError()
'''
    return r4.AGENT_READER.replace(anchor, addition+anchor).replace(bind,bind+local)


def make_live(r4, io, source, marker, emit=print, clock=time.monotonic, wall=time.time):
    """Reuse R4 identity/transport/readiness, with a busy-tolerant route observation."""
    class Shadow(r4.Live):
        def __init__(self):
            super().__init__(io, ORIGIN, source, marker, emit=emit, clock=clock, wall=wall)
            self.route_counts = {}
            self.priority_trust = {}
            self.capacity_pin = None
            self.client_key = None
            self.client_pinned = False

        def route(self, deadline, services, alias):
            get = lambda p: self.get(deadline, services['gateway'], 8080, p)
            h, rt = get('/ready'), get('/internal/v1/runtime')
            for b in (h, rt):
                require(b['status'] == 'READY' and b['database_connected'] is True
                        and b['using_last_known_good_routes'] is False, 'GATEWAY_NOT_READY')
            r = get('/internal/v1/routes/'+alias+'/runtime')
            dep = r4.uid(r['active_deployment_id'])
            v = r['applied_routing_version']
            require(r['alias'] == alias and r['enabled'] is True and r['traffic_state'] == 'SERVING'
                    and r['api_type'] == 'CHAT' and r['runtime_status'] == 'RUNNING'
                    and r['health_status'] == 'HEALTHY' and r['observed_deployment_id'] == dep
                    and integer(v) and type(h['routing_version']) is int
                    and h['routing_version'] == v and type(rt['applied_routing_version']) is int
                    and rt['applied_routing_version'] == v, 'ROUTE_IDENTITY_OR_VERSION_UNVERIFIED')
            require(v == 25, 'DEPLOYMENT_CHANGED')
            self.route_counts[alias] = counts(r)
            self.priority_trust[alias] = r.get('priority_scheduler_trusted') is True
            return dep, v, r['upstream_base_url']

        def identify(self, deadline):
            services = self.services(deadline)
            instances = {s: self.instance(deadline, c) for s,c in services.items()}
            routes = {a: self.resolve(deadline, services, a) for a in ALIASES}
            require(len({i['node'] for i in routes.values()}) == 1, 'NODE_UNVERIFIED')
            return dict(services=services, instances=instances, routes=routes,
                        talentscope_worker=self.io.worker, talentscope_redis=self.io.redis)

        def policy(self, deadline, services, key):
            if key is None:
                return dict(state='UNVERIFIED', reason='CLIENT_KEY_UNVERIFIED')
            try:
                get = lambda p: self.get(min(deadline, self.clock()+2), services['gateway'], 8080, p)
                require(get('/internal/v1/auth/stats')['mode'] == 'OFF', 'AUTH_MODE_UNVERIFIED')
                return policy_state(get('/internal/v1/policies/runtime'),
                    get('/internal/v1/policies/'+key+'/concurrency'),
                    get('/internal/v1/policies/'+key), key, self.wall(), r4.stamp)
            except Exception as exc:
                return dict(state='UNVERIFIED', reason=reason(exc))

        def sample(self, deadline):
            self.marker_absent()
            identity = self.identify(deadline)
            if self.pinned is None:
                self.pinned = identity
            require(identity == self.pinned, 'DEPLOYMENT_CHANGED')
            before = self.route_counts.copy()
            priority_before = self.priority_trust.copy()
            self.readiness(deadline)
            try:
                key = json.loads(self.io.cmd(deadline, 'docker', 'exec', self.io.worker,
                                  'python', '-B', '-c', CLIENT_READER))
                require(key is None or (type(key) is str and re.fullmatch('[A-Za-z0-9._-]{1,120}', key)),
                        'CLIENT_KEY_UNVERIFIED')
            except Exception:
                key = None
            if not self.client_pinned:
                self.client_key, self.client_pinned = key, True
            require(key == self.client_key, 'CLIENT_CHANGED')
            services, routes = identity['services'], identity['routes']
            pol = self.policy(deadline, services, key)
            stored = {}
            for a,i in routes.items():
                try:
                    stored[a] = self.get(min(deadline, self.clock()+2), services['backend'], 8000,
                        '/api/v1/observability/runtime/latest?deployment_id='+i['deployment'])
                except Exception:
                    stored[a] = None
            models = {}
            for a,i in routes.items():
                begin, mono = self.wall(), self.clock()
                m = json.loads(self.io.cmd(min(deadline, mono+r4.DIRECT_TIMEOUT), 'docker', 'exec', '-i',
                    services['worker'], 'python', '-B', '-', ORIGIN, i['deployment'], stdin=reader(r4)))
                end = self.wall()
                require(self.clock()-mono <= r4.DIRECT_TIMEOUT, 'DIRECT_TIMEOUT')
                require(m.get('error_code') not in ('AGENT_HTTP_ERROR','AGENT_READ_FAILED'), 'DIRECT_LOOKUP_FAILED')
                sampled, values = r4.direct(m, i, begin, end, self.last[a])
                self.last[a] = sampled
                models[a] = dict(before=before[a], values=list(values), capacity=capacity(m),
                    stored=r4.compare_stored(stored[a], i, sampled, values),
                    scrape_seconds=round(self.clock()-mono,3))
            cap = {a:m['capacity'] for a,m in models.items()}
            if self.capacity_pin is None:
                self.capacity_pin = cap
            require(cap == self.capacity_pin, 'CAPACITY_CHANGED')
            target = sorted({g for i in routes.values() for g in i['gpus']})
            raw = self.io.cmd(deadline, 'nvidia-smi', '--query-gpu=uuid,utilization.gpu',
                              '--format=csv,noheader,nounits')
            seen = {}
            for line in raw.splitlines():
                g,v = map(str.strip,line.split(','))
                if g in target:
                    require(g not in seen and re.fullmatch('[0-9]{1,3}',v) and int(v)<=100, 'GPU_UNVERIFIED')
                    seen[g] = int(v)
            require(sorted(seen)==target and target, 'GPU_MAPPING_UNVERIFIED')
            # Policy reads are diagnostic; re-read before final route/identity check.
            after_policy = self.policy(deadline, services, key)
            if pol != after_policy:
                pol = dict(state='UNVERIFIED', reason='POLICY_CHANGED_DURING_SAMPLE')
            require(self.identify(deadline)==identity, 'DEPLOYMENT_CHANGED')
            if pol.get('priority') not in (None,0) and not all(
                    priority_before[a] and self.priority_trust[a] for a in ALIASES):
                pol = dict(state='UNVERIFIED', reason='PRIORITY_SCHEDULER_UNVERIFIED')
            self.marker_absent()
            require(self.clock()<deadline and all(0<=self.wall()-self.last[a]<=r4.DIRECT_AGE
                    for a in ALIASES), 'DIRECT_STALE_OR_TIMEOUT')
            for a in ALIASES:
                models[a]['after'] = self.route_counts[a]
                models[a]['age_seconds'] = round(self.wall()-self.last[a],3)
            return dict(models=models, gpu=[seen[g] for g in target], policy=pol)
    return Shadow()


def observe(live, sleep=time.sleep):
    """Always observe the bounded window; no early return on a would-pass."""
    deadline = live.clock()+MAX_WAIT
    windows = Windows()
    while live.clock()<deadline:
        try:
            sample = live.sample(deadline)
            require(live.clock()<deadline, 'OBSERVATION_TIMEOUT')
            result = windows.accept(sample)
            live.emit('SHADOW_SAMPLE: '+json.dumps(dict(sample=sample, result=result),sort_keys=True))
        except Exception as exc:
            windows.invalid()
            live.emit('SHADOW_SAMPLE_INVALID: '+reason(exc))
            if reason(exc) in ('DEPLOYMENT_CHANGED','AGENT_ORIGIN_CHANGED','CAPACITY_CHANGED',
                               'CLIENT_CHANGED','EXECUTION_ALREADY_CONSUMED'):
                live.emit('SHADOW_SUMMARY_PARTIAL: '+json.dumps(dict(windows.counts),sort_keys=True))
                raise Hold(reason(exc)) from None
        remaining = deadline-live.clock()
        if remaining>0:
            sleep(min(INTERVAL,remaining))
    live.marker_absent()
    return dict(windows.counts)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('r4','legacy','source','redis','worker','marker','agent-origin'):
        p.add_argument('--'+name,required=True)
    a=p.parse_args()
    sys.dont_write_bytecode=True
    try:
        require(a.agent_origin==ORIGIN, 'AGENT_ORIGIN_UNVERIFIED')
        require(Path(a.marker)==Path.home()/'.local/share/talentscope-v49/e1-execution-consumed', 'MARKER_PATH_UNVERIFIED')
        require(not os.path.lexists(a.marker), 'EXECUTION_ALREADY_CONSUMED')
        source=Path(a.source).read_bytes()
        require(hashlib.sha256(source).hexdigest()==SOURCE_SHA,'READINESS_PROBE_MISMATCH')
        data=Path(a.r4).read_bytes()
        require(hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()==R4_BLOB,'R4_BLOB_MISMATCH')
        spec=importlib.util.spec_from_file_location('pinned_r4',a.r4)
        r4=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(r4)
        require((r4.WINDOW,r4.INTERVAL,r4.MAX_WAIT,r4.DIRECT_TIMEOUT,r4.DIRECT_AGE)==(7,5,300,8,10), 'R4_POLICY_CHANGED')
        io=r4.load_transport(a.legacy,a.redis,a.worker,a.source)
        live=make_live(r4,io,source.decode(),a.marker)
        result=observe(live)
        print('SHADOW_SUMMARY: '+json.dumps(result,sort_keys=True))
        print('SHADOW_ONLY: NO_EXECUTION_PROOF_OR_PERMISSION')
        require(result.get('complete_gpu_windows',0)>0,'INSUFFICIENT_VALID_OBSERVATIONS')
        print('SHADOW_OBSERVATION_COMPLETE: PASS (comparison only)')
        return 0
    except Exception as exc:
        print('SHADOW_BLOCKER: '+reason(exc))
        return 1


if __name__=='__main__':
    sys.exit(main())
