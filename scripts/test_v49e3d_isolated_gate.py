"""In-memory, fake observations and responses. Never start a runner or Docker."""
import hashlib
import io
import json
import socket
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_v49e3b_call_guard import FakeMarker, KEY, LLM, VLM, policy, sample
import v49e3d_isolated_gate as d

PIN = hashlib.sha256(KEY.encode()).hexdigest()


class Observer:
    expected_identity_bound = True
    identity_pin = {"fixture": True}
    fast = SimpleNamespace(client_pinned=True, client_key=KEY)
    policy_pin = (1, None, None, None)

    def __init__(self):
        self.marker = FakeMarker()
        self.aliases = []
        self.age = 1
        self.limit = 1

    def observe(self, alias, deadline):
        self.aliases.append(alias)
        data = sample(alias, age=self.age, pol=policy(self.limit, priority=None))
        return d.guard.Observation(alias, data, time.monotonic())


def request(alias, key=KEY):
    headers = SimpleNamespace(raw=[], get_list=lambda _: [key])
    data = dict(model=alias, messages=["synthetic"])
    sig = hashlib.sha256(json.dumps([alias, data["messages"]]).encode()).hexdigest()
    return SimpleNamespace(method="POST", url="fixture", content=json.dumps(data).encode(),
                           headers=headers), sig


class GateTests(unittest.TestCase):
    def setUp(self):
        self.run_gate = d.Run(PIN)
        self.ob = Observer()
        self.sent = []
        self.errors = []

    def bridge(self):
        host, runner = socket.socketpair()
        for sock in (host, runner):
            sock.settimeout(2)
            self.addCleanup(sock.close)
        a, b = [s.makefile("rwb", buffering=0) for s in (host, runner)]
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        self.run_gate.rendered = True  # stand-in for external private E2 source

        def serve():
            try:
                self.run_gate.serve(self.ob, a, a, lambda _: None)
            except d.guard.Hold as exc:
                self.errors.append(str(exc))
            finally:
                host.close()

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        self.thread = t
        self.child = d.Child(self.run_gate.secret, PIN, b, b)
        self.runner = runner

    def finish(self):
        self.runner.close()
        self.child.reader.close()
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())

    def send(self, alias=LLM, status=200):
        req, sig = request(alias)

        def invoke():
            self.sent.append(alias)
            return SimpleNamespace(status_code=status)

        return self.child.send(req, alias, sig, invoke)

    def test_two_models(self):
        self.bridge()
        self.send(VLM)
        self.send()
        self.finish()
        self.assertEqual((self.errors, self.ob.aliases, self.sent), ([], [VLM, LLM], [VLM, LLM]))

    def test_429_terminal(self):
        self.bridge()
        with self.assertRaises(ValueError):
            self.send(status=429)
        with self.assertRaises(ValueError):
            self.send(VLM)
        self.finish()
        self.assertEqual(self.errors, ["HTTP_STATUS_HOLD"])
        self.assertEqual(self.sent, [LLM])

    def test_duplicate(self):
        self.bridge()
        self.send()
        with self.assertRaises(ValueError):
            self.send()
        self.finish()
        self.assertEqual(self.errors, ["DUPLICATE_CHAT_FORBIDDEN"])
        self.assertEqual(self.sent, [LLM])

    def test_stale(self):
        self.ob.age = 11
        self.bridge()
        with self.assertRaises(ValueError):
            self.send()
        self.finish()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.errors, ["DIRECT_STALE_OR_TIMEOUT"])

    def test_no_binding(self):
        self.ob.marker.expected = None
        with self.assertRaisesRegex(d.guard.Hold, "PREFLIGHT_BINDING"):
            self.run_gate.rendered = True
            self.run_gate.serve(self.ob, io.BytesIO(), io.BytesIO(), None)

    def test_expired_or_tampered(self):
        req, sig = request(LLM)
        for secret, expiry, digest in [(b"x", time.monotonic()+5, sig),
                (b"k", 0.0, sig), (b"k", time.monotonic()+5, "a"*64)]:
            reply = d.frame(secret, ["GO", 1, LLM, digest, expiry])
            child = d.Child(b"k", PIN, io.BytesIO(reply), io.BytesIO())
            with self.assertRaises(ValueError):
                child.send(req, LLM, sig, lambda: self.fail("sent"))

    def test_wrong_key(self):
        req, sig = request(LLM, "different")
        with self.assertRaisesRegex(ValueError, "CLIENT_BINDING"):
            d.Child(b"k", PIN, None, None).send(req, LLM, sig, None)

    def test_source_drift(self):
        with self.assertRaisesRegex(d.guard.Hold, "E2_RUNNER_CHANGED"):
            self.run_gate.render(b"unexpected")

    def test_gate_injection(self):
        fixture = b"class HttpGate:\n    def send(self):\n                resp=old_send(client,request,*a,**kw)\n"
        with patch.object(d, "RUNNER_SHA", hashlib.sha256(fixture).hexdigest()):
            rendered = self.run_gate.render(fixture)
        self.assertIn(b"_e3d.send(request,model,signature", rendered)
        self.assertNotIn(KEY.encode(), rendered)
