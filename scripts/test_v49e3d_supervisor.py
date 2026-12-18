"""Exercise the real pipe supervisor with a network-free synthetic child."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import v49e3d_e2 as e2
import v49e3d_isolated_gate as gate
import v49e3d_supervisor as host
from test_v49e3d_isolated_gate import Observer, PIN, LLM, VLM

# Exact E2 HttpGate class; no document, DB code or identifiers.
HTTP_GATE = r'''
class HttpGate:
    limits={'llm':32,'vlm':5,'capabilities':256,'token_count':128}
    def __init__(self,enabled):
        self.enabled=enabled; self.calls=Counter(); self.errors=Counter(); self.blocked=0; self.budget_blocks=0; self.latched=False; self.seen_chat=set(); self.retry_denied=0
    def deny(self,code,budget=False):
        self.blocked+=1; self.budget_blocks+=int(budget); self.latched=True
        if code in ('AI_RETRY_FORBIDDEN','DUPLICATE_CHAT_FORBIDDEN'): self.retry_denied+=1
        emit('HTTP_GATE_BLOCKER',code)
        raise Blocked(code)
    def install(self):
        import httpx
        old_init,old_send=httpx.Client.__init__,httpx.Client.send
        gate=self
        def init(client,*a,**kw):
            if a or kw.get('transport') is not None or kw.get('proxy') is not None or kw.get('mounts') or kw.get('verify') is False:
                gate.deny('HTTP_CLIENT_OPTIONS')
            kw.update(trust_env=False,follow_redirects=False)
            old_init(client,**kw)
        def send(client,request,*a,**kw):
            if not gate.enabled or gate.latched: gate.deny('HTTP_DISABLED_OR_LATCHED')
            u=urlsplit(str(request.url))
            if (u.scheme!='https' or u.netloc not in ('modelops-gateway.openlink.kr','modelops-gateway.openlink.kr:443') or u.query or u.fragment or request.headers.get('authorization') or request.headers.get('proxy-authorization')):
                gate.deny('HTTP_ORIGIN_OR_AUTH')
            if request.method=='GET' and u.path=='/v1/models/qwen3-14b/capabilities': kind='capabilities'
            elif request.method=='POST' and u.path in ('/v1/chat/completions','/v1/token-count'):
                try: data=json.loads(request.content); model=data['model']
                except Exception: gate.deny('HTTP_PAYLOAD')
                if u.path=='/v1/token-count' and model=='qwen3-14b': kind='token_count'
                elif u.path=='/v1/chat/completions' and model in ('qwen3-14b','qwen25-vl'): kind='llm' if model=='qwen3-14b' else 'vlm'
                else: gate.deny('HTTP_MODEL')
            else: gate.deny('HTTP_PATH')
            if kind in ('llm','vlm'):
                # Same messages with a changed token cap are still a repeated request.
                try: signature=digest([model,data['messages']])
                except Exception: gate.deny('HTTP_PAYLOAD')
                if signature in gate.seen_chat: gate.deny('DUPLICATE_CHAT_FORBIDDEN')
                gate.seen_chat.add(signature)
            if gate.calls[kind]>=gate.limits[kind]: gate.deny('HTTP_BUDGET',True)
            gate.calls[kind]+=1
            kw['follow_redirects']=False
            try:
                resp=old_send(client,request,*a,**kw)
            except Exception as exc:
                gate.errors[type(exc).__name__]+=1; gate.latched=True
                emit('HTTP_CALL',{'kind':kind,'number':gate.calls[kind],'error_type':type(exc).__name__}); raise
            emit('HTTP_CALL',{'kind':kind,'number':gate.calls[kind],'status':resp.status_code})
            # Do not allow a later provider retry to issue more traffic after a failed transport/status.
            if not 200<=resp.status_code<300:
                gate.errors[str(resp.status_code)]+=1; gate.latched=True
            return resp
        def async_deny(*a,**kw): gate.deny('ASYNC_HTTP_FORBIDDEN')
        httpx.Client.__init__=init; httpx.Client.send=send
        httpx.AsyncClient.send=async_deny
'''

PREAMBLE = """
import hashlib, sys, json, time
from collections import Counter
from urllib.parse import urlsplit
from types import SimpleNamespace as Obj
OUT = sys.stdout
class Blocked(Exception): pass
def emit(tag, data): print(tag, flush=True)
def digest(x): return hashlib.sha256(json.dumps(x,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
class Client:
    def send(self, request, **kw):
        if kw['follow_redirects'] is not False: raise RuntimeError()
        return Obj(status_code=code)
sys.modules['httpx'] = Obj(Client=Client, AsyncClient=type('AsyncClient', (), {}))
"""

BODY = """
if __name__=='__main__':
    gate = HttpGate(True)
    gate.install()
    client = object.__new__(Client)
    for model in models:
        payload = json.dumps(dict(model=model, messages=['fixture'])).encode()
        request = Obj(method='POST', url='https://modelops-gateway.openlink.kr/v1/chat/completions',
                      content=payload, headers=Obj(raw=[], get=lambda _:None,
                                                  get_list=lambda _:['fixture-client']))
        try:
            client.send(request)
        except Exception:
            sys.exit(7)
    print('FIXTURE_COMPLETE', flush=True)
"""


def child(run, models, status):
    source = (PREAMBLE + HTTP_GATE + f"models={models!r}\ncode={status}\n" + BODY).encode()
    with patch.object(gate, "RUNNER_SHA", host.sha(source)):
        return run.render(source)


class PipeTests(unittest.TestCase):
    def exercise(self, models=(LLM, VLM), status=200, docker=None):
        run = gate.Run(PIN)
        observer = Observer()
        logs = []
        command = host.docker_command(docker) if docker else [
            sys.executable, "-B", "-u", "-c", host.BOOT, "live"]
        with contextlib.redirect_stdout(io.StringIO()):
            host.supervise(command, child(run, models, status), run, observer,
                           logs.append, seconds=15)
        self.assertEqual(observer.aliases, list(models))
        self.assertEqual(logs, [b"HTTP_CALL\n"]*len(models) + [b"FIXTURE_COMPLETE\n"])

    def test_subprocess(self):
        self.exercise()

    def test_http_failure(self):
        with self.assertRaisesRegex(gate.guard.Hold, "HTTP_STATUS_HOLD"):
            self.exercise(status=429)

    def test_nonzero_exit_after_chat(self):
        with self.assertRaisesRegex(gate.guard.Hold, "RUNNER_EXIT"):
            self.exercise((LLM, LLM))

    def test_partial_frame_timeout(self):
        timeout = "import sys,time; sys.stdout.write('E3D '); sys.stdout.flush(); time.sleep(5)"
        run = gate.Run(PIN)
        run.rendered = True
        with self.assertRaisesRegex(gate.guard.Hold, "SUPERVISOR_TIMEOUT"):
            host.supervise([sys.executable, "-c", timeout], b"x", run, Observer(),
                           None, seconds=.25)

    def test_bad_proof(self):
        ids = dict(services={"worker": "svc"}, service_instances={"worker": ["w", "start"]},
                   routes={a: {"version": 25} for a in (LLM, VLM)})
        proof = dict(identity=dict(services=ids["services"], agent_worker=["w", "start"],
                     talentscope_worker="wk", talentscope_redis="rd",
                     routes={a: dict(version=25, gpus=[a]) for a in (LLM, VLM)}))
        self.assertEqual(host.identity(ids, proof, "wk", "rd")["instances"], ids["service_instances"])
        proof["identity"]["routes"][LLM]["gpus"] = [VLM]
        with self.assertRaisesRegex(gate.guard.Hold, "GPU_OVERLAP"):
            host.identity(ids, proof, "wk", "rd")
        proof["identity"]["routes"][LLM]["version"] = 26
        with self.assertRaisesRegex(gate.guard.Hold, "R4_ROUTE"):
            host.identity(ids, proof, "wk", "rd")

    def test_invalid_id(self):
        with self.assertRaises(gate.guard.Hold):
            host.docker_command("--privileged")

    def test_wrapper_pin(self):
        with self.assertRaisesRegex(ValueError, "E2_WRAPPER_CHANGED"):
            e2.integrate(b"modified")
        for name, pin in e2.MODULES.items():
            self.assertEqual(host.sha(Path(e2.__file__).with_name(name+".py").read_bytes()), pin)

    def test_external_template_structure(self):
        fixture = b"""STAGE=read_only_fingerprint
STAGE=final_safety
guard_run recheck 35s
RECHECK_FINISHED=$SECONDS
""" + e2.ORIGINAL.encode() + b"""
require LIVE_QUALITY test 1 = 1
$OUT/e2.XXXXXXXX
"""
        with patch.object(e2, "E2_SHA", host.sha(fixture)):
            result = e2.integrate(fixture)
        subprocess.run(["bash", "-n"], input=result, check=True)
        self.assertNotIn(e2.ORIGINAL.encode(), result)
        self.assertEqual(result.count(b' handoff "$WORKER"'), 1)
        self.assertLess(result.index(b' precheck "$WORKER"'), result.index(b"guard_run recheck"))

    def test_docker(self):
        cid = os.getenv("E3D_FIXTURE_ID")
        if not cid:
            self.skipTest("requires disposable no-network Docker fixture")
        self.assertRegex(cid, "^[a-f0-9]{64}$")
        state = json.loads(subprocess.check_output(["docker", "inspect", cid]))[0]
        self.assertEqual(state["Config"]["Labels"]["v49.e3d.test"], "synthetic")
        self.assertEqual(state["HostConfig"]["NetworkMode"], "none")
        self.assertTrue(state["HostConfig"]["ReadonlyRootfs"])
        self.assertEqual(state["Mounts"], [])
        self.exercise(docker=cid)
        with self.assertRaisesRegex(gate.guard.Hold, "HTTP_STATUS_HOLD"):
            self.exercise(docker=cid, status=429)
        print("E3D_DOCKER_EXEC_PIPE_PASS (LLM, VLM, 429; fake only)")

    def test_r4_to_fast_identity_with_real_observer(self):
        import test_v49e3b_call_guard as f
        clock = f.Clock()
        transport = f.FakeIO(clock)
        transport.priority = None
        marker = f.FakeMarker()
        live = host.fast.make_live(host.r5, host.r4, transport, "fixture", marker.path,
                                   clock=clock.mono, wall=clock.wall)
        identity, policy = live.identity(clock.mono()+20, f.KEY, "precheck")
        self.assertEqual(gate.guard.policy_fields(policy), (1, None, None, None))
        pin = dict(services=identity["services"], service_instances=identity["instances"],
                   routes={a: {k:v for k,v in route.items() if k != "gpus"}
                           for a, route in identity["routes"].items()})
        old = dict(identity)
        old["agent_worker"] = old.pop("instances")["worker"]
        expected = host.identity(pin, dict(identity=old), transport.worker, transport.redis)
        self.assertEqual(identity, expected)
        with patch.object(gate.guard, "MarkerBinding", return_value=marker):
            observer = gate.Run(PIN).bind(host.fast, host.r5, host.r4, transport, "fixture",
                                          expected, f.KEY, marker.expected)
        observer.fast.clock = observer.clock = clock.mono
        observer.fast.wall = observer.wall = clock.wall
        ob = observer.observe(LLM, clock.mono()+45)
        self.assertTrue(gate.guard.evaluate(ob.sample, LLM).ready)
        transport.limit = 2
        with self.assertRaisesRegex(gate.guard.Hold, "CLIENT_POLICY_CHANGED"):
            observer.observe(LLM, clock.mono()+45)
