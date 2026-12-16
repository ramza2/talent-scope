"""Offline regression of optimized shadow with exact R4/R5 modules."""
import datetime as dt
import json
from pathlib import Path
import subprocess
import threading
from unittest.mock import patch
from uuid import UUID

import pytest

import v49e1r4_guard as r4
import v49e1r5_shadow as r5
import v49e1r5_fast as fast

ROOT = Path(__file__).parent
KEY = 'test-client'
SID = {s: str(i+1)*64 for i,s in enumerate(fast.SERVICES)}
DEPS = [str(UUID(int=11)),str(UUID(int=12))]
CONTS = ['a'*64,'b'*64]
NODE = str(UUID(int=13))
GIDS = [str(UUID(int=14)),str(UUID(int=15))]
GPUS = ['GPU-'+str(UUID(int=16)),'GPU-'+str(UUID(int=17))]
START = '2026-12-16T01:00:00Z'


class Clock:
    def __init__(self):
        self.t=100.0
    def mono(self):
        return self.t
    def wall(self):
        return 1800000000+self.t
    def advance(self,n):
        self.t+=n
    def stamp(self,offset=0):
        return dt.datetime.fromtimestamp(self.wall()+offset,dt.UTC).isoformat()


class IO:
    """Fake Docker command boundary; no subprocess or network is executed."""
    worker='c'*64
    redis='d'*64
    def __init__(self,clock):
        self.c=clock
        self.calls=[]
        self.phase=0
        self.key=KEY
        self.delay=0.2
        self.direct_delay=2
        self.after_delay=0
        self.barrier=threading.Barrier(2,timeout=2)
        self.direct_fail={}
        self.gauge=[(1,0,.4),(0,0,.1)]
        self.cap=[2,1]
        self.loads=[1,0]
        self.after_load=None
        self.policy_limit=1
        self.after_policy_limit=None
        self.policy_error=False
        self.after_started=None
        self.duplicate=False
        self.project_bad=False
        self.missing_gpu=False
        self.readiness_bad=False
        self.stored_error=False
        self.active=0
        self.max_active=0
        self.lock=threading.Lock()
        self.scrape_start=[]
    def get(self,*args):
        raise AssertionError('sequential GET fallback forbidden')
    def gateway(self):
        self.phase+=1
        after=self.phase%2==0
        h=dict(status='READY',database_connected=True,using_last_known_good_routes=False)
        out={'/ready':dict(h,routing_version=25),'/internal/v1/runtime':dict(h,applied_routing_version=25)}
        for i,a in enumerate(r5.ALIASES):
            n=(self.after_load if after and self.after_load is not None else self.loads)[i]
            out['/internal/v1/routes/'+a+'/runtime']=dict(alias=a,enabled=True,traffic_state='SERVING',api_type='CHAT',runtime_status='RUNNING',health_status='HEALTHY',active_deployment_id=DEPS[i],observed_deployment_id=DEPS[i],applied_routing_version=25,upstream_base_url='http://runtime'+str(i),inflight_requests=n,observed_deployment_inflight_requests=n,unbound_requests=0,global_unbound_requests=0,priority_scheduler_trusted=True)
        limit=self.after_policy_limit if after and self.after_policy_limit is not None else self.policy_limit
        ts=self.c.stamp()
        out.update({'/internal/v1/auth/stats':{'mode':'OFF'},'/internal/v1/policies/runtime':dict(status='READY',database_connected=True,using_last_known_good=False,loaded_at=ts),'/internal/v1/policies/'+KEY+'/concurrency':dict(client_key=KEY,scope='PROCESS_LOCAL',policy_snapshot_loaded=True,using_last_known_good=False,loaded_at=ts,max_concurrent_requests=limit,inflight_requests=0,enforcing=limit is not None),'/internal/v1/policies/'+KEY:dict(client_key=KEY,loaded_at=ts,policy=dict(max_concurrent_requests=limit,max_input_tokens=None,max_output_tokens=None,priority=0))})
        if self.policy_error:
            out['/internal/v1/policies/runtime']=None
        return out
    def backend(self):
        out={'/api/v1/nodes/'+NODE:dict(id=NODE,agent_base_url=r5.ORIGIN)}
        for i,d in enumerate(DEPS):
            out['/api/v1/deployments/'+d]=dict(id=d,deployment_type='MANAGED',runtime_status='RUNNING',health_status='HEALTHY',retired_at=None,upstream_base_url='http://runtime'+str(i),node_id=NODE,container_id=CONTS[i],gpu_assignments=[{'gpu_device_id':GIDS[i]}])
            out['/api/v1/gpus/'+GIDS[i]]=dict(id=GIDS[i],node_id=NODE,gpu_uuid=GPUS[i])
        return out
    def cmd(self,deadline,*a,stdin=None):
        self.calls.append(a)
        if stdin and 'out["capacity"]' in stdin:
            i=DEPS.index(a[-1]); start=self.c.mono(); sampled=self.c.stamp(.1)
            with self.lock:
                self.active+=1;self.max_active=max(self.max_active,self.active);self.scrape_start.append(start)
            try:
                self.barrier.wait()
                # Advance the common clock to one shared completion instant.
                with self.lock:
                    self.c.t=max(self.c.t,start+self.direct_delay)
                self.barrier.wait()
                if i in self.direct_fail:
                    if self.direct_fail[i]=='timeout': raise subprocess.TimeoutExpired('mock',8)
                    return json.dumps({'error_code':self.direct_fail[i]})
                r,w,kv=self.gauge[i]
                return json.dumps(dict(deployment_id=DEPS[i],sampled_at=sampled,runtime_status='RUNNING',source='VLLM_PROMETHEUS',availability='AVAILABLE',num_requests_running=r,num_requests_waiting=w,kv_cache_usage_ratio=kv,error_code=None,missing_metrics=[],runtime_instance=dict(container_id=CONTS[i],started_at=START),capacity=dict(observed=True,max_num_seqs=self.cap[i])))
            finally:
                with self.lock:self.active-=1
        self.c.advance(self.delay)
        if a[:2]==('docker','ps'):
            rows=[c+' '+s for s,c in SID.items()]
            if self.duplicate:rows.append('e'*64+' gateway')
            return '\n'.join(rows)
        if a[:2]==('docker','inspect'):
            ids=a[4:]; labelled='working_dir' in a[3]; rows=[]
            for c in ids:
                if labelled:
                    s=next(s for s,v in SID.items() if v==c)
                    rows.append(c+' true '+START+' '+('/wrong' if self.project_bad else fast.MODEL_DIRS[1])+' '+s+' compose')
                else:
                    rows.append(c+' true '+(self.after_started if self.phase%2==0 and self.after_started else START))
            return '\n'.join(rows)
        if stdin==fast.BATCH_READER:
            kind=a[-2]
            if kind=='gateway':
                out=self.gateway()
                if self.phase%2==0:self.c.advance(self.after_delay)
                return json.dumps(out)
            if kind=='backend':return json.dumps(self.backend())
            if kind=='stored':
                if self.stored_error:raise subprocess.TimeoutExpired('mock',4)
                return '{}'
        if a[:2]==('nvidia-smi','--query-gpu=uuid,utilization.gpu'):
            return GPUS[0]+', 10\n'+('' if self.missing_gpu else GPUS[1]+', 20\n')
        if a[-3:-1]==('redis-cli','LLEN'):return '0'
        if a[-1]=='readiness':return 'NO' if self.readiness_bad else 'ACTIVE_ANALYSIS_GUARD: PASS'
        if a[-1]==r5.CLIENT_READER:return json.dumps(self.key)
        raise AssertionError('unexpected command: '+str(a[:3]))


@pytest.fixture
def env(tmp_path):
    c=Clock();io=IO(c);logs=[]
    live=fast.make_live(r5,r4,io,'source',tmp_path/'marker',emit=logs.append,clock=c.mono,wall=c.wall)
    return c,io,logs,live


def timing(logs):
    return json.loads([x for x in logs if x.startswith('SHADOW_SAMPLE_TIMING: ')][-1].split(': ',1)[1])


def test_exact_dependencies():
    assert fast.git_blob((ROOT/'v49e1r4_guard.py').read_bytes())==r5.R4_BLOB
    assert fast.git_blob((ROOT/'v49e1r5_shadow.py').read_bytes())==fast.R5_BLOB
    assert (r5.WINDOW,r5.STREAK,r5.INTERVAL,r5.MAX_WAIT,r4.DIRECT_TIMEOUT,r4.DIRECT_AGE)==(7,3,5,300,8,10)


def test_batch_and_parallel_actual_pinned_functions(env):
    c,io,logs,live=env
    sample=live.sample(c.mono()+300)
    assert io.max_active==2 and len(io.scrape_start)==2 and io.scrape_start[0]==io.scrape_start[1]
    assert sample['policy']['state']=='READY' and sample['models'][r5.ALIASES[0]]['capacity']==2
    assert r5.load_ok(sample,1) and not r5.load_ok(sample,0)
    assert max(m['age_seconds'] for m in sample['models'].values())<=10
    assert [a[-2] for a in io.calls if a[-2] in ('gateway','backend','stored')]==['gateway','backend','stored','gateway','backend']
    assert sum(a[:2]==('docker','inspect') for a in io.calls)==4
    assert timing(logs)['failure'] is None and KEY not in '\n'.join(logs)
    assert live.phase is None and live.instances is None


def test_seven_gpu_three_load_windows(env):
    c,io,logs,live=env;windows=r5.Windows()
    for i in range(7):
        io.loads=[2 if i<4 else 1,0]
        res=windows.accept(live.sample(c.mono()+300));c.advance(5)
        assert res['r5_would_pass']==(i==6)
    assert not res['r4_would_pass'] and res['r5_load_window']


@pytest.mark.parametrize('delay,code',[(9,'DIRECT_AGE_EXCEEDED'),(300,'OBSERVATION_TIMEOUT')])
def test_slow_final_stage(env,delay,code):
    c,io,logs,live=env;io.after_delay=delay
    with pytest.raises(r5.Hold,match=code):live.sample(c.mono()+300)
    t=timing(logs);assert t['failure']==code and t['stages']['after_gateway_policy']>=delay
    assert len(t['ages_seconds'])==2 and len(t['direct_diagnostic'])==2
    assert KEY not in '\n'.join(logs)


@pytest.mark.parametrize('model,error,code',[(0,'timeout','DIRECT_TIMEOUT'),(1,'timeout','DIRECT_TIMEOUT'),(0,'AGENT_HTTP_ERROR','DIRECT_LOOKUP_FAILED'),(1,'AGENT_READ_FAILED','DIRECT_LOOKUP_FAILED')])
def test_one_direct_failure_keeps_other_diagnostic(env,model,error,code):
    c,io,logs,live=env;io.direct_fail[model]=error
    with pytest.raises(r5.Hold,match=code):live.sample(c.mono()+300)
    t=timing(logs);assert t['direct_errors'][r5.ALIASES[model]]==code
    assert list(t['direct_diagnostic'])==[r5.ALIASES[1-model]]
    assert io.max_active==2 and io.active==0


@pytest.mark.parametrize('attr,value,code',[('duplicate',True,'MODELOPS_SERVICE_UNVERIFIED'),('project_bad',True,'MODELOPS_PROJECT_UNVERIFIED'),('missing_gpu',True,'GPU_MAPPING_UNVERIFIED'),('after_started','2026-12-16T02:00:00Z','DEPLOYMENT_CHANGED'),('readiness_bad',True,'ACTIVE_ANALYSIS_UNVERIFIED')])
def test_preserved_fail_closed(env,attr,value,code):
    c,io,logs,live=env;setattr(io,attr,value)
    with pytest.raises((r5.Hold,r4.Blocked),match=code):live.sample(c.mono()+300)
    assert live.phase is None and live.instances is None
    assert timing(logs)['failure'] in (code,'Blocked')


@pytest.mark.parametrize('change,value,state',[('policy_error',True,'UNVERIFIED'),('policy_limit',None,'UNENFORCED'),('after_policy_limit',2,'UNVERIFIED')])
def test_policy_is_diagnostic_for_raw_load(env,change,value,state):
    c,io,logs,live=env;setattr(io,change,value)
    s=live.sample(c.mono()+300);assert s['policy']['state']==state and r5.load_ok(s,1)
    assert not r5.Windows().accept(s)['r5_prerequisites']


def test_stored_timeout_is_diagnostic(env):
    c,io,logs,live=env;io.stored_error=True
    s=live.sample(c.mono()+300);assert r5.load_ok(s,1)
    assert all(m['stored']['state']=='STORED_UNVERIFIED' for m in s['models'].values())


def test_post_gateway_busy_blocks(env):
    c,io,logs,live=env;io.after_load=[2,0]
    s=live.sample(c.mono()+300);assert not r5.load_ok(s,1)


def test_capacity_change_aborts(env):
    c,io,logs,live=env;live.sample(c.mono()+300);c.advance(5);io.cap[0]=3
    with pytest.raises(r5.Hold,match='CAPACITY_CHANGED'):live.sample(c.mono()+300)


def test_marker_blocks_without_io(env):
    c,io,logs,live=env;live.marker.touch()
    with pytest.raises(r4.Blocked,match='EXECUTION_ALREADY_CONSUMED'):live.sample(c.mono()+300)
    assert not io.calls


def test_no_phase_fallback(env):
    c,io,logs,live=env
    with pytest.raises(r5.Hold,match='BATCH_PATH_UNVERIFIED'):live.get(999,SID['gateway'],8080,'/ready')
    assert not io.calls


def test_stage_timeout_distinct(env):
    c,io,logs,live=env
    with pytest.raises(r5.Hold,match='STAGE_TIMEOUT'):
        with live.stage('test',c.mono()+20):raise subprocess.TimeoutExpired('mock',8)
    assert 'test' in live.timings


class Response:
    status=200
    def __init__(self,url,value,redirect=False):self.url=url;self.value=value;self.redirect=redirect
    def __enter__(self):return self
    def __exit__(self,*a):pass
    def geturl(self):return self.url+('/other' if self.redirect else '')
    def read(self,n):return json.dumps(self.value).encode()


def run_reader(kind,arg,values,capsys,fail=(),redirect=()):
    import urllib.request
    seen=[]
    class Opener:
        def open(self,request,timeout):
            assert request.get_method()=='GET' and request.data is None
            url=request.full_url;seen.append(url)
            path=url.split(':',2)[2].split('/',1)[1];path='/'+path
            if path in fail:raise TimeoutError()
            return Response(url,values[path],path in redirect)
    with patch.object(urllib.request,'build_opener',return_value=Opener()) as build,patch('sys.argv',['-',kind,json.dumps(arg)]):
        exec(compile(fast.BATCH_READER,'<mock-batch>','exec'),{})
        assert build.call_args.args[0].proxies=={}
        assert build.call_args.args[1].redirect_request(None,None,None,None,None,None) is None
    return json.loads(capsys.readouterr().out),seen


def test_batch_reader_gateway_paths(capsys):
    io=IO(Clock());out,seen=run_reader('gateway',KEY,io.gateway(),capsys)
    assert len(seen)==8 and len(out)==8 and all(s.startswith('http://127.0.0.1:8080/') for s in seen)


def test_batch_reader_policy_failure_is_optional(capsys):
    io=IO(Clock());out,seen=run_reader('gateway',KEY,io.gateway(),capsys,fail=['/internal/v1/policies/runtime'])
    assert out['/internal/v1/policies/runtime'] is None and '/ready' in out and len(seen)==8


def test_batch_reader_backend_deduplicates_node(capsys):
    io=IO(Clock());out,seen=run_reader('backend',DEPS,io.backend(),capsys)
    assert len(seen)==5 and len(out)==5 and all(s.startswith('http://127.0.0.1:8000/') for s in seen)


@pytest.mark.parametrize('kind,arg',[('gateway','../bad'),('gateway','..'),('gateway','.'),('backend',['https://bad',DEPS[1]]),('stored',[DEPS[0]]),('other',None)])
def test_batch_reader_rejects_arbitrary_paths(capsys,kind,arg):
    out,seen=run_reader(kind,arg,{},capsys);assert out=={'batch_error':True} and not seen


def test_batch_reader_redirect_rejected(capsys):
    io=IO(Clock());out,_=run_reader('gateway',None,io.gateway(),capsys,redirect=['/ready'])
    assert out=={'batch_error':True}


def test_pinned_loader_rejects_mismatch(tmp_path):
    p=tmp_path/'bad.py';p.write_text('raise AssertionError()')
    with pytest.raises(ValueError,match='PINNED_BLOB_MISMATCH'):fast.load_pinned(p,fast.R5_BLOB,'bad')


def test_mock_docker_overhead_matches_fast_budget(env):
    c,io,logs,live=env;io.delay=.7;io.direct_delay=2.05
    s=live.sample(c.mono()+300)
    t=timing(logs)
    assert 5 < max(m['age_seconds'] for m in s['models'].values()) < 10
    assert 2 <= t['stages']['direct_parallel'] < 3
    assert t['stages']['after_gateway_policy'] >= .69
    # Actual delays are mock assumptions, not production timings.


@pytest.mark.parametrize('duration,expected',[(7.9,'PASS'),(8.1,'DIRECT_TIMEOUT')])
def test_direct_bound_with_mock_delay(env,duration,expected):
    c,io,logs,live=env;io.direct_delay=duration
    if expected=='PASS':
        # Reduce only fake command overhead so both valid direct ages fit 10s.
        io.delay=.05
        assert live.sample(c.mono()+300)['policy']['state']=='READY'
    else:
        with pytest.raises(r5.Hold,match=expected):live.sample(c.mono()+300)
        assert set(timing(logs)['direct_errors'].values())=={expected}


def test_observe_invalid_resets_existing_gpu_window(env,monkeypatch):
    c,io,logs,live=env;monkeypatch.setattr(r5,'MAX_WAIT',150)
    original=live.sample;n=0
    def sample(deadline):
        nonlocal n
        n+=1
        io.after_delay=9 if n==4 else 0
        return original(deadline)
    live.sample=sample
    result=r5.observe(live,sleep=c.advance)
    rows=[json.loads(x.split(': ',1)[1])['result'] for x in logs if x.startswith('SHADOW_SAMPLE: ')]
    assert rows[2]['gpu_samples']==3 and rows[3]['gpu_samples']==1
    assert result['invalid']>=1 and result['complete_gpu_windows']>0
    assert result['r5_would_pass']>0


def test_direct_partial_fails_closed(env):
    c,io,logs,live=env
    original=io.cmd
    def cmd(deadline,*a,stdin=None):
        raw=original(deadline,*a,stdin=stdin)
        if stdin and 'out["capacity"]' in stdin and a[-1]==DEPS[0]:
            m=json.loads(raw);m['availability']='PARTIAL';return json.dumps(m)
        return raw
    io.cmd=cmd
    with pytest.raises(r4.Blocked,match='DIRECT_PARTIAL'):live.sample(c.mono()+300)
    assert timing(logs)['direct_errors'][r5.ALIASES[0]]=='DIRECT_PARTIAL'


def test_direct_replayed_timestamp_fails_closed(env):
    c,io,logs,live=env;live.sample(c.mono()+300);prior=live.last[r5.ALIASES[0]];c.advance(5)
    original=io.cmd
    def cmd(deadline,*a,stdin=None):
        raw=original(deadline,*a,stdin=stdin)
        if stdin and 'out["capacity"]' in stdin and a[-1]==DEPS[0]:
            m=json.loads(raw);m['sampled_at']=dt.datetime.fromtimestamp(prior,dt.UTC).isoformat();return json.dumps(m)
        return raw
    io.cmd=cmd
    with pytest.raises(r4.Blocked,match='DIRECT_STALE_OR_REPLAYED'):live.sample(c.mono()+300)
    assert timing(logs)['direct_errors'][r5.ALIASES[0]]=='DIRECT_STALE_OR_REPLAYED'


def test_marker_appears_during_sample_is_never_removed(env):
    c,io,logs,live=env;original=live.identity
    def identity(deadline,key,label):
        result=original(deadline,key,label)
        if label=='after':live.marker.write_text('external-marker')
        return result
    live.identity=identity
    with pytest.raises(r4.Blocked,match='EXECUTION_ALREADY_CONSUMED'):live.sample(c.mono()+300)
    assert live.marker.read_text()=='external-marker'
