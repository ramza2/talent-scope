"""Offline tests: real pinned R4 functions, fake clock/transport/HTTP only."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import socket
import sys
import types
import urllib.request
from uuid import UUID

import pytest

import v49e1r4_guard as r4
import v49e1r5_shadow as s

A, B = s.ALIASES


def ctr(n=0, **kw):
    c = dict(zip(s.COUNTERS, (n, 0, 0, n)))
    c.update(kw)
    return c


def sample(n=0, r=None, w=0, kv=0, gpu=(0, 0), cap=2, policy='READY'):
    def model(n, r, w, kv, cap):
        return dict(before=ctr(n), after=ctr(n), values=[r,w,kv],capacity=cap)
    return dict(models={A:model(n,n if r is None else r,w,kv,cap), B:model(0,0,0,0,None)},
                gpu=list(gpu), policy=dict(state=policy,limit=1,inflight=0,priority=None))


@pytest.mark.parametrize('n,r,w,kv,want4,want5',[
    (0,0,0,0,True,True),(1,1,0,.70,False,True),(1,0,0,0,False,True),
    (0,1,0,0,False,True),(2,1,0,0,False,False),(1,2,0,0,False,False),
    (1,1,1,0,False,False),(0,0,0,.700001,False,False),(3,2,1,.31,False,False),
])
def test_load_comparison(n,r,w,kv,want4,want5):
    x=sample(n,r,w,kv)
    assert s.load_ok(x,0)==want4 and s.load_ok(x,1)==want5


@pytest.mark.parametrize('model,side,key,value',[
    (A,'before','unbound_requests',1),(A,'after','global_unbound_requests',1),
    (A,'after','observed_deployment_inflight_requests',2),(B,'before','inflight_requests',1),
    (B,'after','observed_deployment_inflight_requests',1),(B,'after','unbound_requests',1),
])
def test_busy_route_both_sides(model,side,key,value):
    x=sample(1); x['models'][model][side][key]=value
    assert not s.load_ok(x,1)


@pytest.mark.parametrize('values',[[1,0,0],[0,1,0],[0,0,.71]])
def test_vlm_keeps_idle(values):
    x=sample(1);x['models'][B]['values']=values
    assert not s.load_ok(x,1)


@pytest.mark.parametrize('value',[True,-1,1.0,None,'0'])
def test_invalid_counter_even_when_other_busy(value):
    x=sample(3);x['models'][B]['after']['inflight_requests']=value
    with pytest.raises(s.Hold,match='COUNTERS_UNVERIFIED'):
        s.load_ok(x,1)


@pytest.mark.parametrize('values',[[True,0,0],[0,-1,0],[0,0,float('nan')],[0,0,1.1],[0,0,True]])
def test_invalid_gauge_even_when_other_busy(values):
    x=sample(3);x['models'][B]['values']=values
    with pytest.raises(s.Hold,match='GAUGES_UNVERIFIED'):
        s.load_ok(x,1)


def test_r5_uses_7_gpu_and_3_load():
    win=s.Windows()
    for _ in range(4):
        assert not win.accept(sample(2))['r5_would_pass']
    for _ in range(2):
        assert not win.accept(sample(1))['r5_would_pass']
    last=win.accept(sample(1))
    assert last['gpu_samples']==7 and last['r5_would_pass'] and not last['r4_would_pass']
    assert win.counts['r5_load_window']==1


def test_r4_equivalent_7_idle_and_busy_reset():
    w=s.Windows()
    for _ in range(6): assert not w.accept(sample())['r4_would_pass']
    assert w.accept(sample())['r4_would_pass']
    assert not w.accept(sample(1))['r4_would_pass']
    assert w.accept(sample())['r4_streak']==1


def test_busy_load_retains_gpu_but_invalid_clears_all():
    w=s.Windows()
    for _ in range(7): w.accept(sample(1))
    x=w.accept(sample(2));assert x['gpu_samples']==7 and x['r5_streak']==0
    w.invalid();x=w.accept(sample(1))
    assert x['gpu_samples']==x['r5_streak']==1 and not x['r5_would_pass']


@pytest.mark.parametrize('gpu,want', [([30]*7,True),([31]*7,False),([90,0,0,0,0,0,0],True),
    ([90,90,0,0,0,0,0],False),([0]*6,False),([True]*7,False),([101]*7,False)])
def test_gpu_window(gpu,want):
    assert s.gpu_ok([[n,0] for n in gpu])==want


@pytest.mark.parametrize('cap,policy',[(None,'READY'),(3,'READY'),(2.0,'READY'),(2,'UNENFORCED'),
                                      (2,'UNVERIFIED'),(2,'CLIENT_BUSY')])
def test_prerequisite_separate_from_load(cap,policy):
    w=s.Windows()
    for _ in range(7): x=w.accept(sample(1,cap=cap,policy=policy))
    assert x['r5_load_window'] and not x['r5_would_pass']


def test_policy_change_resets_only_verified_streak():
    w=s.Windows()
    for _ in range(7): w.accept(sample(1))
    x=sample(1);x['policy']['limit']=2
    out=w.accept(x)
    assert out['r5_streak']==1 and out['r5_load_streak']==8 and not out['r5_would_pass']


def test_r4_blob_exact():
    b=Path(r4.__file__).read_bytes()
    assert hashlib.sha1(b'blob '+str(len(b)).encode()+b'\0'+b).hexdigest()==s.R4_BLOB


def iso(t): return dt.datetime.fromtimestamp(t,dt.UTC).isoformat().replace('+00:00','Z')


def policy_payload(now=1700000000,limit=1,current=0):
    stamp=iso(now-1)
    return (dict(status='READY',database_connected=True,using_last_known_good=False,loaded_at=stamp),
            dict(client_key='talent-scope',scope='PROCESS_LOCAL',policy_snapshot_loaded=True,
                 using_last_known_good=False,loaded_at=stamp,max_concurrent_requests=limit,
                 inflight_requests=current,enforcing=limit is not None),
            dict(client_key='talent-scope',loaded_at=stamp,policy=None if limit is None else
                 dict(max_concurrent_requests=limit,max_input_tokens=8192,max_output_tokens=2048,priority=0)))


@pytest.mark.parametrize('limit,current,want',[(1,0,'READY'),(2,1,'CLIENT_BUSY'),(None,0,'UNENFORCED')])
def test_policy_real_contract(limit,current,want):
    now=1700000000
    assert s.policy_state(*policy_payload(now,limit,current),'talent-scope',now,r4.stamp)['state']==want


@pytest.mark.parametrize('idx,key,value',[(0,'database_connected',False),(0,'using_last_known_good',True),
    (1,'policy_snapshot_loaded',False),(1,'enforcing',False),(1,'inflight_requests',True),
    (1,'scope','CLUSTER'),(1,'client_key','other'),(2,'loaded_at',iso(1699999900)),
    (2,'loaded_at',iso(1700000001)),(2,'policy',dict(max_concurrent_requests=2))])
def test_policy_fail_closed(idx,key,value):
    p=policy_payload();p[idx][key]=value
    assert s.policy_state(*p,'talent-scope',1700000000,r4.stamp)['state']=='UNVERIFIED'


class Clock:
    def __init__(self): self.t=0.
    def mono(self): return self.t
    def wall(self): return 1700000000+self.t
    def sleep(self,n): self.t+=n


def uid(n): return str(UUID(int=n))


class IO:
    """Full R4 resolver/identity/readiness exercised without Docker or network."""
    worker='d'*64
    redis='e'*64
    services=dict(gateway='a'*64,backend='b'*64,worker='c'*64)
    node=uid(10)
    deps={A:uid(1),B:uid(2)}
    containers={A:'1'*64,B:'2'*64}
    gids={A:uid(11),B:uid(12)}
    gpus={A:'GPU-'+uid(21),B:'GPU-'+uid(22)}
    started='2026-12-15T00:00:00Z'
    def __init__(self,c):
        self.c=c; self.s=sample(1); self.calls=[]; self.route_calls={A:0,B:0}
        self.version=25;self.fail=None;self.policy_limit=1;self.client_current=0
        self.key='talent-scope';self.auth='OFF';self.origin=s.ORIGIN;self.priority=0
        self.priority_trust=False;self.delay=0.;self.stored=True;self.source_ok=True
        self.drift=False;self.bad_readiness=False
    def service(self,deadline,name): return self.services[name]
    def get(self,deadline,container,port,path):
        self.calls.append(('GET',path))
        common=dict(status='READY',database_connected=True,using_last_known_good_routes=False)
        if path=='/ready':return dict(common,routing_version=self.version)
        if path=='/internal/v1/runtime':return dict(common,applied_routing_version=self.version)
        if path.startswith('/internal/v1/routes/'):
            a=path.split('/')[4]; assert a in s.ALIASES
            side='before' if self.route_calls[a]%2==0 else 'after';self.route_calls[a]+=1
            return dict(self.s['models'][a][side],alias=a,enabled=True,traffic_state='SERVING',
                api_type='CHAT',runtime_status='RUNNING',health_status='HEALTHY',
                active_deployment_id=self.deps[a],observed_deployment_id=self.deps[a],
                applied_routing_version=self.version,upstream_base_url='http://'+a,
                priority_scheduler_trusted=self.priority_trust)
        if path.startswith('/api/v1/deployments/'):
            a=next(a for a,d in self.deps.items() if path.endswith(d))
            return dict(id=self.deps[a],deployment_type='MANAGED',runtime_status='RUNNING',
                health_status='HEALTHY',retired_at=None,upstream_base_url='http://'+a,
                node_id=self.node,container_id=self.containers[a],gpu_assignments=[dict(gpu_device_id=self.gids[a])])
        if path.startswith('/api/v1/nodes/'):
            return dict(id=self.node,agent_base_url=self.origin)
        if path.startswith('/api/v1/gpus/'):
            a=next(a for a,d in self.gids.items() if path.endswith(d))
            return dict(id=self.gids[a],node_id=self.node,gpu_uuid=self.gpus[a])
        if path.startswith('/api/v1/observability/runtime/latest?'):
            if not self.stored: raise TimeoutError()
            a=next(a for a,d in self.deps.items() if path.endswith(d))
            m=self.payload(a,stored=True);m['retired_at']=None
            return {'items':[m]}
        if path=='/internal/v1/auth/stats':return {'mode':self.auth}
        p=policy_payload(self.c.wall(),self.policy_limit,self.client_current)
        if p[2]['policy']:p[2]['policy']['priority']=self.priority
        if path=='/internal/v1/policies/runtime':return p[0]
        if path=='/internal/v1/policies/talent-scope/concurrency':return p[1]
        if path=='/internal/v1/policies/talent-scope':return p[2]
        raise AssertionError(path)
    def payload(self,a,stored=False):
        vals=[0,0,0] if stored else self.s['models'][a]['values']
        return dict(deployment_id=self.deps[a],runtime_status='RUNNING',source='VLLM_PROMETHEUS',
            availability='AVAILABLE',sampled_at=iso(self.c.wall()-15 if stored else self.c.wall()),
            runtime_instance=dict(container_id=self.containers[a],started_at=self.started),
            num_requests_running=vals[0],num_requests_waiting=vals[1],kv_cache_usage_ratio=vals[2],
            capacity=dict(observed=self.s['models'][a]['capacity'] is not None,max_num_seqs=self.s['models'][a]['capacity']))
    def cmd(self,deadline,*args,stdin=None):
        self.calls.append(('CMD',args))
        if args[:2]==('docker','inspect'):
            return args[-1]+' true '+self.started
        if args[0]=='nvidia-smi':
            return '\n'.join(f'{g}, {v}' for g,v in zip(sorted(self.gpus.values()),self.s['gpu']))
        if 'redis-cli' in args:return '0'
        if args[-1]=='readiness':return 'BUSY' if self.bad_readiness else 'ACTIVE_ANALYSIS_GUARD: PASS'
        if args[-1]==s.CLIENT_READER:return json.dumps(self.key)
        if args[-2]==s.ORIGIN:
            assert stdin==s.reader(r4)
            a=next(a for a,d in self.deps.items() if args[-1]==d)
            self.c.sleep(.25);p=self.payload(a)
            if self.fail and a==A:
                if self.fail=='stale':p['sampled_at']=iso(self.c.wall()-20)
                elif self.fail=='replayed':p['sampled_at']=iso(1700000000.25)
                elif self.fail=='identity':p['runtime_instance']['started_at']='2025-01-01T00:00:00Z'
                elif self.fail=='timeout':raise TimeoutError('SENSITIVE')
                elif self.fail=='DOCKER_ERROR':p={'error_code':'DOCKER_ERROR'}
                else:p['availability']=self.fail
            if a==B and self.drift:self.version=26
            self.c.sleep(.25+self.delay)
            return json.dumps(p)
        raise AssertionError(args)


def live(tmp_path):
    c=Clock();io=IO(c);out=[]
    l=s.make_live(r4,io,'mock-readiness',tmp_path/'marker',out.append,c.mono,c.wall)
    return l,io,c,out


def test_full_sample_busy_does_not_short_circuit_and_same_metrics(tmp_path):
    l,io,c,_=live(tmp_path);x=l.sample(100)
    assert not s.load_ok(x,0) and s.load_ok(x,1)
    assert x['models'][A]['capacity']==2 and x['models'][B]['capacity'] is None
    assert x['models'][A]['stored']['different']==['num_requests_running']
    assert x['policy']['state']=='READY'
    assert io.route_calls=={A:2,B:2}
    assert len([x for x in io.calls if x[0]=='CMD' and x[1][-2]==s.ORIGIN])==2


@pytest.mark.parametrize('kind,match',[('PARTIAL','DIRECT_PARTIAL'),('UNAVAILABLE','DIRECT_UNAVAILABLE'),
    ('DOCKER_ERROR','DOCKER_ERROR'),('stale','DIRECT_STALE_OR_REPLAYED'),('identity','METRICS_UNVERIFIED')])
def test_direct_failure_blocks_sample(tmp_path,kind,match):
    l,io,_,_=live(tmp_path);io.fail=kind
    with pytest.raises(r4.Blocked,match=match):l.sample(100)


def test_direct_timeout_and_sanitized_error(tmp_path):
    l,io,_,_=live(tmp_path);io.fail='timeout'
    with pytest.raises(TimeoutError) as e:l.sample(100)
    assert s.reason(e.value)=='TimeoutError'


def test_replayed_direct_sample(tmp_path):
    l,io,c,_=live(tmp_path);l.sample(100);c.sleep(5);io.fail='replayed'
    with pytest.raises(r4.Blocked,match='DIRECT_STALE_OR_REPLAYED'):l.sample(100)


def test_no_stored_fallback(tmp_path):
    l,io,_,_=live(tmp_path);io.stored=False
    x=l.sample(100);assert s.load_ok(x,1) and x['models'][A]['stored']['state']=='STORED_UNVERIFIED'


def test_route_change_during_sample(tmp_path):
    l,io,_,_=live(tmp_path);io.drift=True
    with pytest.raises(s.Hold,match='DEPLOYMENT_CHANGED'):l.sample(100)


def test_container_change_between_samples(tmp_path):
    l,io,c,_=live(tmp_path);l.sample(100);c.sleep(5);io.containers[A]='3'*64
    with pytest.raises(s.Hold,match='DEPLOYMENT_CHANGED'):l.sample(100)


def test_capacity_change_between_samples(tmp_path):
    l,io,c,_=live(tmp_path);l.sample(100);c.sleep(5);io.s['models'][A]['capacity']=3
    with pytest.raises(s.Hold,match='CAPACITY_CHANGED'):l.sample(100)


def test_changed_origin_no_agent_call(tmp_path):
    l,io,_,_=live(tmp_path);io.origin='http://wrong:8100'
    with pytest.raises(r4.Blocked,match='AGENT_ORIGIN_CHANGED'):l.sample(100)
    assert not any(x[0]=='CMD' and x[1][-2]==s.ORIGIN for x in io.calls)


def test_readiness_blocks_before_agent(tmp_path):
    l,io,_,_=live(tmp_path);io.bad_readiness=True
    with pytest.raises(r4.Blocked,match='ACTIVE_ANALYSIS_UNVERIFIED'):l.sample(100)
    assert not any(x[0]=='CMD' and x[1][-2]==s.ORIGIN for x in io.calls)


def test_new_gateway_load_after_scrape_blocks_r5(tmp_path):
    l,io,_,_=live(tmp_path);io.s['models'][A]['after']=ctr(2)
    assert not s.load_ok(l.sample(100),1)


@pytest.mark.parametrize('which,expected',[('unenforced','UNENFORCED'),('no-key','UNVERIFIED'),
    ('auth','UNVERIFIED'),('priority','UNVERIFIED'),('client-busy','CLIENT_BUSY')])
def test_policy_diagnostic_does_not_erase_raw_load(tmp_path,which,expected):
    l,io,_,_=live(tmp_path)
    if which=='unenforced':io.policy_limit=None
    if which=='no-key':io.key=None
    if which=='auth':io.auth='ENFORCE'
    if which=='priority':io.priority=1
    if which=='client-busy':io.client_current=1
    x=l.sample(100);assert x['policy']['state']==expected and s.load_ok(x,1)


def test_priority_supported_is_diagnostic_ready(tmp_path):
    l,io,_,_=live(tmp_path);io.priority=1;io.priority_trust=True
    assert l.sample(100)['policy']['state']=='READY'


def test_joint_sample_stale_even_if_each_call_fast(tmp_path):
    l,io,c,_=live(tmp_path);io.delay=5
    with pytest.raises(s.Hold,match='DIRECT_STALE_OR_TIMEOUT'):l.sample(100)


def test_marker_already_consumed_blocks_without_io(tmp_path):
    l,io,_,_=live(tmp_path);l.marker.write_text('consumed')
    with pytest.raises(r4.Blocked,match='EXECUTION_ALREADY_CONSUMED'):l.sample(100)
    assert not io.calls and l.marker.read_text()=='consumed'


def test_observe_bounded_even_after_would_pass(tmp_path,monkeypatch):
    l,io,c,out=live(tmp_path);monkeypatch.setattr(s,'MAX_WAIT',55)
    result=s.observe(l,c.sleep)
    assert result['valid']>=7 and result['r5_would_pass']>0 and result['r4_would_pass']==0
    assert c.mono()==55 and not l.marker.exists()
    assert all('DIRECT_DUAL_ADMISSION' not in line for line in out)


def test_observe_invalid_resets_then_recovers(tmp_path,monkeypatch):
    l,io,c,out=live(tmp_path);monkeypatch.setattr(s,'MAX_WAIT',59)
    original=l.sample;calls=0
    def f(deadline):
        nonlocal calls
        calls+=1
        if calls==5:raise TimeoutError('SENSITIVE')
        return original(deadline)
    l.sample=f;result=s.observe(l,c.sleep)
    assert result['invalid']==1 and result['complete_gpu_windows']==0
    assert not l.marker.exists() and all('SENSITIVE' not in line for line in out)


@pytest.mark.parametrize('change',[False,True])
def test_agent_reader_real_mock_http_and_origin(tmp_path,monkeypatch,capsys,change):
    config=types.ModuleType('app.core.config');config.get_settings=lambda:types.SimpleNamespace(node_agent_token='secret-example')
    monkeypatch.setitem(sys.modules,'app.core.config',config)
    monkeypatch.setattr(sys,'argv',['-',s.ORIGIN,uid(1)])
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a:[(None,None,None,None,('198.51.100.2' if change else '172.17.0.1',8100))])
    requests=[]
    url=s.ORIGIN+'/internal/v1/deployments/'+uid(1)+'/runtime-metrics'
    class Response:
        status=200
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def geturl(self):return url
        def read(self,n):
            return json.dumps(dict(runtime_config=dict(source='CONTAINER_ARGV',entrypoint='VLLM',
                values=dict(max_num_seqs=2,secret='not-returned'),explicit_fields=['max_num_seqs'],invalid_fields=[]))).encode()
    class Opener:
        def open(self,request,timeout):
            requests.append(request);assert request.full_url==url and request.get_method()=='GET' and timeout==6
            assert request.get_header('Authorization')=='Bearer secret-example'
            return Response()
    def build(*handlers):
        assert handlers[0].proxies=={} and handlers[1].redirect_request(None,None,None,None,None,None) is None
        return Opener()
    monkeypatch.setattr(urllib.request,'build_opener',build)
    exec(compile(s.reader(r4),'<reader>','exec'),{})
    stdout=capsys.readouterr().out;d=json.loads(stdout)
    assert 'secret-example' not in stdout and 'not-returned' not in stdout
    if change:assert not requests and d['error_code']=='AGENT_READ_FAILED'
    else:assert len(requests)==1 and s.capacity(d)==2


def test_deadline_boundary_sample_not_counted(tmp_path,monkeypatch):
    l,io,c,out=live(tmp_path);monkeypatch.setattr(s,'MAX_WAIT',1)
    result=s.observe(l,c.sleep)
    assert result['valid']==0 and result['invalid']==1 and c.mono()==1


def test_observe_identity_change_stops_and_reports_partial(tmp_path,monkeypatch):
    l,io,c,out=live(tmp_path);monkeypatch.setattr(s,'MAX_WAIT',100)
    original=l.sample; calls=0
    def f(deadline):
        nonlocal calls
        calls+=1
        if calls==2:io.version=26
        return original(deadline)
    l.sample=f
    with pytest.raises(s.Hold,match='DEPLOYMENT_CHANGED'):s.observe(l,c.sleep)
    assert calls==2 and any(line.startswith('SHADOW_SUMMARY_PARTIAL:') for line in out)
    assert not l.marker.exists()


def test_policy_change_during_scrape_is_not_ready(tmp_path):
    l,io,_,_=live(tmp_path);original=l.policy;calls=0
    def p(*args):
        nonlocal calls
        calls+=1
        if calls==2:io.policy_limit=2
        return original(*args)
    l.policy=p
    x=l.sample(100)
    assert x['policy']==dict(state='UNVERIFIED',reason='POLICY_CHANGED_DURING_SAMPLE')
    assert s.load_ok(x,1)


@pytest.mark.parametrize('c',[None,{}, {'observed':False,'max_num_seqs':2},
    {'observed':True,'max_num_seqs':True},{'observed':True,'max_num_seqs':0},
    {'observed':True,'max_num_seqs':'2'}])
def test_capacity_missing_invalid(c):assert s.capacity({'capacity':c}) is None


def test_gpu_changed_or_invalid_mapping(tmp_path):
    l,io,_,_=live(tmp_path);io.s['gpu']=[0]
    with pytest.raises(s.Hold,match='GPU_MAPPING_UNVERIFIED'):l.sample(100)


def test_client_key_change_stops(tmp_path):
    l,io,c,_=live(tmp_path);l.sample(100);c.sleep(5);io.key='another-client'
    with pytest.raises(s.Hold,match='CLIENT_CHANGED'):l.sample(100)


def test_late_marker_stops_read_only_window(tmp_path):
    l,io,_,_=live(tmp_path);original=l.identify;calls=0
    def f(deadline):
        nonlocal calls
        calls+=1
        if calls==2:l.marker.write_text('external consumption')
        return original(deadline)
    l.identify=f
    with pytest.raises(r4.Blocked,match='EXECUTION_ALREADY_CONSUMED'):l.sample(100)
    assert l.marker.read_text()=='external consumption'
