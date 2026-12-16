"""Offline-only regression tests; no real Docker, Node Agent, DB or AI calls."""
import datetime as dt
import io
import json
import sys
import types
import urllib.error
import urllib.request

import pytest
import v49e1r4_guard as g


ORIGIN = "http://host.docker.internal:8100"
DEP = {a: f"00000000-0000-4000-8000-00000000000{i}" for i,a in enumerate(g.ALIASES,1)}
NODE = "00000000-0000-4000-8000-000000000003"
GPU = "00000000-0000-4000-8000-000000000004"
GPU_UUID = "GPU-00000000-0000-4000-8000-000000000005"
STARTED = "2026-01-01T00:00:00.000000000Z"
EPOCH = 1797400000
CONTAINER = {a: str(i)*64 for i,a in enumerate(g.ALIASES,1)}


def timestamp(t):
    return dt.datetime.fromtimestamp(t,dt.UTC).isoformat()


def payload(alias=g.ALIASES[0], sampled=EPOCH, running=0, waiting=0, kv=0.0):
    return dict(deployment_id=DEP[alias], sampled_at=timestamp(sampled), availability="AVAILABLE",
                runtime_status="RUNNING", source="VLLM_PROMETHEUS", error_code=None, missing_metrics=[],
                runtime_instance=dict(container_id=CONTAINER[alias],started_at=STARTED),
                num_requests_running=running,num_requests_waiting=waiting,kv_cache_usage_ratio=kv)


def identity(alias=g.ALIASES[0]):
    return dict(deployment=DEP[alias],container=CONTAINER[alias],started=STARTED)


class Clock:
    now = EPOCH
    def wall(self): return self.now
    def mono(self): return self.now-EPOCH
    def sleep(self,n): self.now+=n


class FakeIO:
    redis="a"*64
    worker="b"*64
    def __init__(self,clock):
        self.clock=clock
        self.live={a:0 for a in g.ALIASES}
        self.stored={a:0 for a in g.ALIASES}
        self.wait=0; self.kv=0.0; self.inflight=0; self.version=25
        self.origin=ORIGIN; self.queue="0"; self.ready=True
        self.gpu=0; self.after=None; self.calls=[]; self.agent_error=None
        self.stored_error=False; self.age=28.89; self.started=STARTED
    def service(self,deadline,s):
        return {"gateway":"c"*64,"backend":"d"*64,"worker":"e"*64}[s]
    def get(self,deadline,container,port,path):
        self.clock.sleep(.03125); self.calls.append(path)
        health=dict(status="READY",database_connected=True,using_last_known_good_routes=False)
        if path=="/ready": return dict(health,routing_version=self.version)
        if path=="/internal/v1/runtime": return dict(health,applied_routing_version=self.version)
        if path.startswith("/internal/v1/routes/"):
            a=path.split("/")[4]
            return dict(alias=a,enabled=True,traffic_state="SERVING",api_type="CHAT",runtime_status="RUNNING",health_status="HEALTHY",
                        active_deployment_id=DEP[a],observed_deployment_id=DEP[a],applied_routing_version=self.version,upstream_base_url="http://runtime:8000",**{k:self.inflight for k in g.COUNTERS})
        if path.startswith("/api/v1/deployments/"):
            a=next(a for a in DEP if path.endswith(DEP[a]))
            return dict(id=DEP[a],deployment_type="MANAGED",runtime_status="RUNNING",health_status="HEALTHY",retired_at=None,
                        upstream_base_url="http://runtime:8000",node_id=NODE,container_id=CONTAINER[a],gpu_assignments=[dict(gpu_device_id=GPU)])
        if path=="/api/v1/nodes/"+NODE: return dict(id=NODE,agent_base_url=self.origin)
        if path=="/api/v1/gpus/"+GPU: return dict(id=GPU,node_id=NODE,gpu_uuid=GPU_UUID)
        if path.startswith("/api/v1/observability/runtime/latest?"):
            if self.stored_error: raise TimeoutError()
            a=next(a for a in DEP if path.endswith(DEP[a]))
            return {"items":[dict(payload(a,self.clock.now-self.age,self.stored[a]),retired_at=None)]}
        raise AssertionError(path)
    def cmd(self,deadline,*args,stdin=None):
        self.clock.sleep(.03125); self.calls.append(args)
        if args[:2]==("docker","inspect"): return f"{args[-1]} true {self.started}"
        if "redis-cli" in args: return self.queue
        if args[-1]=="readiness": return "ACTIVE_ANALYSIS_GUARD: PASS" if self.ready else "HOLD"
        if args[0]=="nvidia-smi": return f"{GPU_UUID}, {self.gpu}"
        assert stdin==g.AGENT_READER and args[-2]==ORIGIN
        a=next(a for a in DEP if args[-1]==DEP[a])
        if self.agent_error: raise TimeoutError()
        m=payload(a,self.clock.now,self.live[a],self.wait,self.kv)
        m["runtime_instance"]["started_at"]=self.started
        if self.after: self.after(self,a)
        return json.dumps(m)


@pytest.fixture
def setup(tmp_path):
    c=Clock(); f=FakeIO(c); logs=[]
    live=g.Live(f,ORIGIN,"mock-readiness",tmp_path/"marker",logs.append,c.mono,c.wall)
    return c,f,live,logs


@pytest.mark.parametrize("old,new,ok",[(2,0,True),(0,1,False),(0,0,True),(1,1,False)])
def test_bidirectional_metrics(setup,old,new,ok):
    c,f,live,logs=setup; f.stored[g.ALIASES[0]]=old; f.live[g.ALIASES[0]]=new
    if ok: assert live.sample(c.mono()+30)==[0]
    else:
        with pytest.raises(g.Blocked,match="RUNTIME_BUSY"): live.sample(c.mono()+30)
    row=json.loads(next(x for x in logs if x.startswith("DIRECT_METRICS: ")).split(": ",1)[1]); assert row["stored_comparison"]["stored"][0]==old
    assert row["stored_comparison"]["direct"][0]==new
    assert ("num_requests_running" in row["stored_comparison"]["different"])==(old!=new)


@pytest.mark.parametrize("error,age",[(False,90),(True,0)])
def test_stored_diagnostic_only(setup,error,age):
    c,f,live,logs=setup; f.stored_error=error; f.age=age
    assert live.sample(c.mono()+30)==[0]
    assert ("STORED_UNVERIFIED" if error else "TIME_SKEW_OR_STALE") in next(x for x in logs if x.startswith("DIRECT_METRICS: "))


@pytest.mark.parametrize("change",[
    {"availability":"PARTIAL"},{"availability":"UNAVAILABLE"},{"error_code":"DOCKER_ERROR"},
    {"error_code":"AGENT_HTTP_ERROR"},{"sampled_at":timestamp(EPOCH-1)},
    {"sampled_at":timestamp(EPOCH+2)},{"sampled_at":"2026-01-01T00:00:00"},
    {"runtime_instance":{"container_id":"f"*64,"started_at":STARTED}},
    {"runtime_instance":{"container_id":CONTAINER[g.ALIASES[0]],"started_at":None}},
    {"deployment_id":NODE},{"num_requests_running":True},{"num_requests_running":-1},
    {"num_requests_waiting":None},{"kv_cache_usage_ratio":float("nan")},{"kv_cache_usage_ratio":1.1},
    {"missing_metrics":["num_requests_waiting"]}, {"source":"OTHER"},
])
def test_direct_fail_closed(change):
    m=payload(); m.update(change)
    with pytest.raises((g.Blocked,ValueError,TypeError,KeyError)):
        g.direct(m,identity(),EPOCH,EPOCH+1,0)


def test_replay_and_timeout():
    m=payload()
    with pytest.raises(g.Blocked,match="REPLAYED"): g.direct(m,identity(),EPOCH,EPOCH+1,EPOCH)
    with pytest.raises(g.Blocked,match="TIMEOUT"): g.direct(m,identity(),EPOCH,EPOCH+9,0)


@pytest.mark.parametrize("field,value",[("agent_error",True),("wait",1),("kv",.71),("inflight",1),
                                         ("queue","1"),("ready",False),("origin","http://evil.example:8100")])
def test_sample_blockers(setup,field,value):
    c,f,live,_=setup; setattr(f,field,value)
    with pytest.raises((g.Blocked,TimeoutError)): live.sample(c.mono()+30)
    if field=="origin": assert not any(isinstance(x,tuple) and x[-2:-1]==(ORIGIN,) for x in f.calls)


@pytest.mark.parametrize("field,value",[("version",26),("started","2026-01-02T00:00:00Z"),("inflight",1)])
def test_change_during_scrape(setup,field,value):
    c,f,live,_=setup
    def after(obj,alias):
        if alias==g.ALIASES[1]: setattr(obj,field,value)
    f.after=after
    with pytest.raises(g.Blocked): live.sample(c.mono()+30)


def test_second_model_busy(setup):
    c,f,live,_=setup; f.live[g.ALIASES[1]]=1
    with pytest.raises(g.Blocked,match="RUNTIME_BUSY"): live.sample(c.mono()+30)


def test_observe_recheck_and_marker(setup):
    c,f,live,_=setup; proof=g.observe(live,c.sleep)
    assert len(proof["window"])==7 and c.mono()>=30
    proof=json.loads(json.dumps(proof))
    c.sleep(1); live=g.Live(f,ORIGIN,"mock-readiness",live.marker,lambda _:None,c.mono,c.wall); g.recheck(live,proof)
    assert not live.marker.exists()
    live.marker.write_text("already consumed")
    with pytest.raises(g.Blocked,match="CONSUMED"): g.recheck(live,proof)
    assert live.marker.read_text()=="already consumed"


def test_recheck_new_work_or_expiry(setup):
    c,f,live,_=setup; proof=g.observe(live,c.sleep); f.inflight=1
    with pytest.raises(g.Blocked,match="BUSY"): g.recheck(live,proof)
    assert not live.marker.exists()
    c.sleep(61)
    with pytest.raises(g.Blocked,match="EXPIRED"): g.recheck(live,proof)


def test_identity_change_between_samples(setup):
    c,f,live,_=setup; live.sample(c.mono()+30); f.version=26
    with pytest.raises(g.Blocked,match="DEPLOYMENT_CHANGED"): live.sample(c.mono()+30)


def test_window_reset_and_deadline(setup):
    c,f,live,_=setup; count=0; sample=live.sample
    def wrapped(deadline):
        nonlocal count
        count+=1
        if count==6: raise g.Blocked("DIRECT_LOOKUP_FAILED")
        return sample(deadline)
    live.sample=wrapped; g.observe(live,c.sleep); assert count==13
    c,f,live,_=setup; f.inflight=1
    with pytest.raises(g.Blocked,match="GUARD_TIMEOUT"): g.observe(live,c.sleep)
    assert c.mono()>=300 and not live.marker.exists()


def test_gpu_window_limits():
    assert g.acceptable([[0]]*6+[[100]])
    assert not g.acceptable([[0]]*5+[[90],[90]])
    assert not g.acceptable([[31]]*7)
    assert not g.acceptable([[False]]*7)
    assert not g.acceptable([[0]]*6)


@pytest.mark.parametrize("url",["http://user:secret@host:8100","http://@host:8100","http://host:8100/path",
                               "http://host:8100/?x=1","http://host:8100/#x","ftp://host:8100","http://host:8100\\evil"])
def test_agent_origin_invalid(url):
    with pytest.raises((g.Blocked,ValueError)): g.origin(url)


@pytest.mark.parametrize("status",[200,302,401,403,500,502])
def test_reader_get_only_no_proxy_redirect_secret(monkeypatch,capsys,status):
    fake=types.ModuleType("app.core.config"); fake.get_settings=lambda:types.SimpleNamespace(node_agent_token="not-for-output")
    monkeypatch.setitem(sys.modules,"app.core.config",fake)
    monkeypatch.setattr(sys,"argv",["-",ORIGIN,DEP[g.ALIASES[0]]])
    class Response(io.BytesIO):
        def geturl(self): return ORIGIN+"/internal/v1/deployments/"+DEP[g.ALIASES[0]]+"/runtime-metrics"
    def build(*handlers):
        assert handlers[0].proxies=={}
        assert handlers[1].redirect_request(None,None,None,None,None,None) is None
        def open_request(req,timeout):
            assert req.method=="GET" and req.get_header("Authorization")=="Bearer not-for-output"
            assert req.full_url.startswith(ORIGIN+"/internal/v1/deployments/") and timeout==6
            if status!=200:
                raise urllib.error.HTTPError(req.full_url,status,"bad",{},io.BytesIO(json.dumps({"error":{"code":"DOCKER_ERROR" if status==502 else "OTHER"}}).encode()))
            r=Response(json.dumps(dict(payload(),secret="not-for-output")).encode()); r.status=200; return r
        return types.SimpleNamespace(open=open_request)
    monkeypatch.setattr(urllib.request,"build_opener",build)
    exec(g.AGENT_READER,{"__name__":"__main__"})
    output=capsys.readouterr().out; assert "not-for-output" not in output
    m=json.loads(output)
    if status==200: assert m["availability"]=="AVAILABLE"
    else: assert m["error_code"]==("DOCKER_ERROR" if status==502 else "AGENT_HTTP_ERROR")


def test_legacy_blob_pin(tmp_path):
    p=tmp_path/"guard.py"; p.write_text("raise RuntimeError('must not execute')")
    with pytest.raises(g.Blocked,match="LEGACY_BLOB_MISMATCH"): g.load_transport(p,"a","b","c")


def test_joint_sample_freshness(setup):
    c,f,live,_=setup
    f.after=lambda obj,a: c.sleep(7.5) if a==g.ALIASES[1] else None
    original=f.get
    def slow_get(deadline,container,port,path):
        if path.startswith("/api/v1/deployments/") and f.after and c.mono()>7:
            c.sleep(1.5)
        return original(deadline,container,port,path)
    f.get=slow_get
    with pytest.raises(g.Blocked,match="DIRECT_STALE_OR_TIMEOUT"): live.sample(c.mono()+30)


def test_recheck_identity_drift_and_marker_symlink(setup,tmp_path):
    c,f,live,_=setup; proof=g.observe(live,c.sleep); f.version=26
    with pytest.raises(g.Blocked,match="DEPLOYMENT_CHANGED"): g.recheck(live,proof)
    assert not live.marker.exists()
    live.marker.symlink_to(tmp_path/"absent")
    with pytest.raises(g.Blocked,match="EXECUTION_ALREADY_CONSUMED"): live.marker_absent()


def test_recheck_rejects_invalid_proof(setup):
    c,f,live,_=setup; proof=g.observe(live,c.sleep); proof["last"]={}
    with pytest.raises(g.Blocked,match="PROOF_UNVERIFIED"): g.recheck(live,proof)
