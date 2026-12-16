"""Optimized R5 shadow observation only; no proof or inference path."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

R5_BLOB = '861f4f29cb6f7825f9442f0dc263d43300d47749'
SERVICES = ('gateway', 'backend', 'worker')
MODEL_DIRS = ('/home/openlink/ai-modelops', '/home/openlink/ai-modelops/deploy/compose')
HEX = re.compile(r'[0-9a-f]{12,64}')
# Fixed loopback GETs only. Dynamic Backend paths derive from validated UUIDs.
# No token, proxy, redirect, request body, generic URL or mutation API.
BATCH_READER = '''import json,sys,urllib.request,re,time
from uuid import UUID
kind,arg=sys.argv[1:]
arg=json.loads(arg)
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**kw): return None
op=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
port=8080 if kind=="gateway" else 8000
out={}
def uid(v):
    if type(v) is not str or str(UUID(v))!=v: raise ValueError()
    return v
def get(p,optional=False,limit=None):
    if p in out: return out[p]
    url="http://127.0.0.1:"+str(port)+p
    try:
        timeout=1.5 if optional else 4
        if limit is not None:
            timeout=min(timeout,limit-time.monotonic())
            if timeout<=0: raise TimeoutError()
        with op.open(urllib.request.Request(url,method="GET",headers={"Accept":"application/json"}),timeout=timeout) as r:
            if r.status!=200 or r.geturl()!=url: raise ValueError()
            b=r.read(1048577)
        if len(b)>1048576: raise ValueError()
        out[p]=json.loads(b)
    except Exception:
        if not optional: raise
        out[p]=None
    return out[p]
try:
    if kind=="gateway":
        if arg is not None:
            if not isinstance(arg,str) or not re.fullmatch("[A-Za-z0-9._-]{1,120}",arg) or arg in (".",".."): raise ValueError()
            limit=time.monotonic()+2
            for p in ("/internal/v1/auth/stats","/internal/v1/policies/runtime","/internal/v1/policies/"+arg+"/concurrency","/internal/v1/policies/"+arg): get(p,True,limit)
        get("/ready"); get("/internal/v1/runtime")
        for a in ("qwen3-14b","qwen25-vl"): get("/internal/v1/routes/"+a+"/runtime")
    elif kind=="backend":
        if not isinstance(arg,list) or len(arg)!=2: raise ValueError()
        for dep in arg:
            d=get("/api/v1/deployments/"+uid(dep))
            get("/api/v1/nodes/"+uid(d["node_id"]))
            assignments=d["gpu_assignments"]
            if not isinstance(assignments,list) or not 1<=len(assignments)<=16: raise ValueError()
            for a in assignments: get("/api/v1/gpus/"+uid(a["gpu_device_id"]))
    elif kind=="stored":
        if not isinstance(arg,list) or len(arg)!=2: raise ValueError()
        for dep in arg: get("/api/v1/observability/runtime/latest?deployment_id="+uid(dep),True)
    else: raise ValueError()
    print(json.dumps(out))
except Exception:
    print(json.dumps({"batch_error":True}))
'''


def git_blob(data):
    return hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()


def load_pinned(path, blob, name):
    if git_blob(Path(path).read_bytes()) != blob:
        raise ValueError('PINNED_BLOB_MISMATCH')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_live(r5, r4, io, source, marker, emit=print, clock=time.monotonic, wall=time.time):
    base = r5.make_live(r4, io, source, marker, emit=emit, clock=clock, wall=wall)
    require = r5.require

    class Fast(type(base)):
        def __init__(self):
            super().__init__()
            self.phase = None
            self.instances = None
            self.timings = {}

        @contextmanager
        def stage(self, name, deadline):
            start = self.clock()
            try:
                require(start < deadline, 'OBSERVATION_TIMEOUT')
                yield
                require(self.clock() < deadline, 'OBSERVATION_TIMEOUT')
            except subprocess.TimeoutExpired:
                raise r5.Hold('OBSERVATION_TIMEOUT' if self.clock() >= deadline else 'STAGE_TIMEOUT') from None
            finally:
                self.timings[name] = round(self.clock()-start, 3)

        def batch(self, deadline, container, kind, arg):
            data = json.loads(self.io.cmd(deadline, 'docker', 'exec', '-i', container,
                'python', '-B', '-', kind, json.dumps(arg), stdin=BATCH_READER))
            require(isinstance(data, dict) and 'batch_error' not in data, 'BATCH_LOOKUP_FAILED')
            return data

        def get(self, deadline, container, port, path):
            # Never reuse a previous phase or fall back to sequential reads.
            require(self.phase is not None and (container,port,path) in self.phase, 'BATCH_PATH_UNVERIFIED')
            return self.phase[container,port,path]

        def instance(self, deadline, container):
            require(self.instances is not None and container in self.instances, 'RUNTIME_INSTANCE_UNVERIFIED')
            return self.instances[container]

        def inspect_many(self, deadline, ids, services=None):
            require(all(type(c) is str and HEX.fullmatch(c) for c in ids), 'RUNTIME_INSTANCE_UNVERIFIED')
            ids = list(dict.fromkeys(ids))
            fmt = '{{.Id}} {{.State.Running}} {{.State.StartedAt}}'
            if services is not None:
                fmt += ' {{index .Config.Labels "com.docker.compose.project.working_dir"}} {{index .Config.Labels "com.docker.compose.service"}} {{index .Config.Labels "com.docker.compose.project"}}'
            rows = [x.split() for x in self.io.cmd(deadline,'docker','inspect','--format',fmt,*ids).splitlines()]
            require(len(rows)==len(ids), 'RUNTIME_INSTANCE_UNVERIFIED')
            result = {}
            for c in ids:
                matches = [v for v in rows if len(v)==(6 if services is not None else 3) and v[0].startswith(c)]
                require(len(matches)==1, 'RUNTIME_INSTANCE_UNVERIFIED')
                v=matches[0]
                require(re.fullmatch('[0-9a-f]{64}',v[0]) and v[1]=='true' and r4.stamp(v[2])>0, 'RUNTIME_INSTANCE_UNVERIFIED')
                if services is not None:
                    require(v[3] in MODEL_DIRS and v[4] in services and services[v[4]]==c and v[5]=='compose', 'MODELOPS_PROJECT_UNVERIFIED')
                result[c]=[v[0],v[2]]
            require(len({v[0] for v in result.values()})==len(ids), 'RUNTIME_INSTANCE_UNVERIFIED')
            return result

        def identity(self, deadline, key, label):
            self.phase, self.instances = {}, {}
            try:
                with self.stage(label+'_services',deadline):
                    raw=self.io.cmd(deadline,'docker','ps','--no-trunc','--filter','label=com.docker.compose.project=compose',
                        '--format','{{.ID}} {{.Label "com.docker.compose.service"}}')
                    rows=[x.split() for x in raw.splitlines()]
                    require(all(len(v)==2 for v in rows), 'MODELOPS_SERVICE_UNVERIFIED')
                    services={}
                    for s in SERVICES:
                        found=[v[0] for v in rows if v[1]==s]
                        require(len(found)==1 and re.fullmatch('[0-9a-f]{64}',found[0]), 'MODELOPS_SERVICE_UNVERIFIED')
                        services[s]=found[0]
                    self.instances.update(self.inspect_many(deadline,list(services.values()),services))
                    instances={s:self.instances[c] for s,c in services.items()}
                with self.stage(label+'_gateway_policy',deadline):
                    g=self.batch(deadline,services['gateway'],'gateway',key)
                    self.phase.update({(services['gateway'],8080,p):v for p,v in g.items()})
                    deps=[self.route(deadline,services,a)[0] for a in r5.ALIASES]
                    pol=self.policy(deadline,services,key)
                with self.stage(label+'_backend',deadline):
                    b=self.batch(deadline,services['backend'],'backend',deps)
                    self.phase.update({(services['backend'],8000,p):v for p,v in b.items()})
                    ids=[b['/api/v1/deployments/'+d]['container_id'] for d in deps]
                with self.stage(label+'_runtime_identity',deadline):
                    self.instances.update(self.inspect_many(deadline,ids))
                    routes={a:self.resolve(deadline,services,a) for a in r5.ALIASES}
                    require(len({i['node'] for i in routes.values()})==1,'NODE_UNVERIFIED')
                return dict(services=services,instances=instances,routes=routes,
                    talentscope_worker=self.io.worker,talentscope_redis=self.io.redis),pol
            finally:
                self.phase,self.instances=None,None

        def scrape(self, deadline, services, alias, identity):
            begin,mono=self.wall(),self.clock()
            try:
                require(mono<deadline,'OBSERVATION_TIMEOUT')
                try:
                    raw=self.io.cmd(min(deadline,mono+r4.DIRECT_TIMEOUT),'docker','exec','-i',services['worker'],
                        'python','-B','-',r5.ORIGIN,identity['deployment'],stdin=r5.reader(r4))
                except subprocess.TimeoutExpired:
                    raise r5.Hold('OBSERVATION_TIMEOUT' if self.clock()>=deadline else 'DIRECT_TIMEOUT') from None
                m=json.loads(raw)
                require(self.clock()-mono<=r4.DIRECT_TIMEOUT,'DIRECT_TIMEOUT')
                require(m.get('error_code') not in ('AGENT_HTTP_ERROR','AGENT_READ_FAILED'),'DIRECT_LOOKUP_FAILED')
                sampled,values=r4.direct(m,identity,begin,self.wall(),self.last[alias])
                return sampled,values,r5.capacity(m)
            finally:
                self.timings['direct_'+alias]=round(self.clock()-mono,3)

        def sample(self, deadline):
            start=self.clock()
            self.timings={}
            ages={}
            sampled_times={}
            diagnostic={}
            direct_errors={}
            policies={}
            failure=None
            try:
                self.marker_absent()
                with self.stage('client_identity',deadline):
                    try:
                        key=json.loads(self.io.cmd(deadline,'docker','exec',self.io.worker,'python','-B','-c',r5.CLIENT_READER))
                        require(key is None or (type(key) is str and re.fullmatch('[A-Za-z0-9._-]{1,120}',key)),'CLIENT_KEY_UNVERIFIED')
                    except Exception:
                        key=None
                    if not self.client_pinned:
                        self.client_key,self.client_pinned=key,True
                    require(key==self.client_key,'CLIENT_CHANGED')
                identity,pol=self.identity(deadline,key,'before')
                policies['before']=pol
                if self.pinned is None:
                    self.pinned=identity
                require(identity==self.pinned,'DEPLOYMENT_CHANGED')
                before,priority_before=self.route_counts.copy(),self.priority_trust.copy()
                services,routes=identity['services'],identity['routes']
                with self.stage('readiness',deadline):
                    self.readiness(deadline)
                with self.stage('stored_diagnostic',deadline):
                    try:
                        stored=self.batch(min(deadline,self.clock()+4),services['backend'],'stored',[i['deployment'] for i in routes.values()])
                    except Exception:
                        stored={}
                models={}
                with self.stage('direct_parallel',deadline):
                    # Only two bounded read-only Node Agent scrapes; never AI.
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        jobs={a:pool.submit(self.scrape,deadline,services,a,i) for a,i in routes.items()}
                        first_error=None
                        for a,i in routes.items():
                            try:
                                sampled,values,cap=jobs[a].result()
                                self.last[a]=sampled
                                sampled_times[a]=sampled
                                models[a]=dict(before=before[a],values=list(values),capacity=cap,
                                    stored=r4.compare_stored(stored.get('/api/v1/observability/runtime/latest?deployment_id='+i['deployment']),i,sampled,values),
                                    scrape_seconds=self.timings['direct_'+a])
                                diagnostic[a]={'capacity':cap,'values':list(values)}
                            except Exception as exc:
                                direct_errors[a]=r5.reason(exc)
                                if first_error is None:
                                    first_error=exc
                        if first_error is not None:
                            raise first_error
                cap={a:m['capacity'] for a,m in models.items()}
                if self.capacity_pin is None:
                    self.capacity_pin=cap
                require(cap==self.capacity_pin,'CAPACITY_CHANGED')
                with self.stage('gpu',deadline):
                    target=sorted({g for i in routes.values() for g in i['gpus']})
                    seen={}
                    for line in self.io.cmd(deadline,'nvidia-smi','--query-gpu=uuid,utilization.gpu','--format=csv,noheader,nounits').splitlines():
                        g,v=map(str.strip,line.split(','))
                        if g in target:
                            require(g not in seen and re.fullmatch('[0-9]{1,3}',v) and int(v)<=100,'GPU_UNVERIFIED')
                            seen[g]=int(v)
                    require(sorted(seen)==target and target,'GPU_MAPPING_UNVERIFIED')
                after,after_policy=self.identity(deadline,key,'after')
                policies['after']=after_policy
                require(after==identity,'DEPLOYMENT_CHANGED')
                if pol!=after_policy:
                    pol=dict(state='UNVERIFIED',reason='POLICY_CHANGED_DURING_SAMPLE')
                if pol.get('priority') not in (None,0) and not all(priority_before[a] and self.priority_trust[a] for a in r5.ALIASES):
                    pol=dict(state='UNVERIFIED',reason='PRIORITY_SCHEDULER_UNVERIFIED')
                self.marker_absent()
                end=self.wall()
                ages={a:end-sampled_times[a] for a in r5.ALIASES}
                require(self.clock()<deadline,'OBSERVATION_TIMEOUT')
                require(all(v>=0 for v in ages.values()),'DIRECT_CLOCK_SKEW')
                require(all(v<=r4.DIRECT_AGE for v in ages.values()),'DIRECT_AGE_EXCEEDED')
                for a in r5.ALIASES:
                    models[a]['after']=self.route_counts[a]
                    models[a]['age_seconds']=round(ages[a],3)
                return dict(models=models,gpu=[seen[g] for g in target],policy=pol)
            except Exception as exc:
                failure=r5.reason(exc)
                if not ages:
                    now=self.wall()
                    ages={a:now-t for a,t in sampled_times.items()}
                raise
            finally:
                # Diagnostic only, including invalid samples; never a window input.
                self.emit('SHADOW_SAMPLE_TIMING: '+json.dumps(dict(stages=self.timings,total_seconds=round(self.clock()-start,3),
                    remaining_seconds=round(max(0,deadline-self.clock()),3),ages_seconds={a:round(v,3) for a,v in ages.items()},
                    direct_diagnostic=diagnostic,direct_errors=direct_errors,policy_diagnostic=policies,
                    failure=failure),sort_keys=True))
    return Fast()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('r5','r4','legacy','source','redis','worker','marker','agent-origin'):
        p.add_argument('--'+name,required=True)
    a=p.parse_args()
    sys.dont_write_bytecode=True
    try:
        r5=load_pinned(a.r5,R5_BLOB,'pinned_r5')
        r5.require(a.agent_origin==r5.ORIGIN,'AGENT_ORIGIN_UNVERIFIED')
        r5.require(Path(a.marker)==Path.home()/'.local/share/talentscope-v49/e1-execution-consumed','MARKER_PATH_UNVERIFIED')
        r5.require(not os.path.lexists(a.marker),'EXECUTION_ALREADY_CONSUMED')
        source=Path(a.source).read_bytes()
        r5.require(hashlib.sha256(source).hexdigest()==r5.SOURCE_SHA,'READINESS_PROBE_MISMATCH')
        r4=load_pinned(a.r4,r5.R4_BLOB,'pinned_r4')
        r5.require((r4.WINDOW,r4.INTERVAL,r4.MAX_WAIT,r4.DIRECT_TIMEOUT,r4.DIRECT_AGE)==(7,5,300,8,10),'R4_POLICY_CHANGED')
        r5.require((r5.WINDOW,r5.STREAK,r5.INTERVAL,r5.MAX_WAIT)==(7,3,5,300),'R5_POLICY_CHANGED')
        io=r4.load_transport(a.legacy,a.redis,a.worker,a.source)
        live=make_live(r5,r4,io,source.decode(),a.marker)
        result=r5.observe(live)
        print('SHADOW_SUMMARY: '+json.dumps(result,sort_keys=True))
        print('SHADOW_ONLY: NO_EXECUTION_PROOF_OR_PERMISSION')
        r5.require(result.get('complete_gpu_windows',0)>0,'INSUFFICIENT_VALID_OBSERVATIONS')
        print('SHADOW_OBSERVATION_COMPLETE: PASS (comparison only)')
        return 0
    except Exception as exc:
        print('SHADOW_BLOCKER: '+(r5.reason(exc) if 'r5' in locals() else type(exc).__name__))
        return 1


if __name__=='__main__':
    sys.exit(main())
