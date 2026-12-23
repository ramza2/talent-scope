"""E2 isolated runner adapter. No launch, marker creation or network CLI.

Render only in private tmpfs before the E2 bootstrap. Pass the same Run object
the already supervised runner's dedicated binary stdout/stdin pipes after
exclusive consumption. Never tee raw control traffic or persist rendered code.
"""
import hashlib
import hmac
import inspect
import json
import math
from pathlib import Path
import secrets
import threading
import time
from types import SimpleNamespace

import v49e3b_call_guard as guard
from v49e3b_call_guard import require

RUNNER_SHA = "791fe599fc903b4900017e5acef0c75cc01dfadb863a4eadcc25b43cce599e83"
GUARD_SHA = "0363ddba97458d7ed85079cc545540baea5b5548af7ed65e21e632698d5aa7da"


def frame(secret, fields):
    body = json.dumps(fields, separators=(",", ":"), allow_nan=False).encode()
    return b"E3D " + hmac.digest(secret, body, "sha256").hex().encode() + b" " + body + b"\n"


def decode(secret, line):
    if len(line) > 512 or not line.startswith(b"E3D ") or not line.endswith(b"\n"):
        raise ValueError("CONTROL_FRAME")
    _, mac, body = line[:-1].split(b" ", 2)
    if not hmac.compare_digest(mac, hmac.digest(secret, body, "sha256").hex().encode()):
        raise ValueError("CONTROL_AUTH")
    fields = json.loads(body)
    if type(fields) is not list or frame(secret, fields) != line:
        raise ValueError("CONTROL_FORMAT")
    return fields


def write_frame(pipe, secret, fields):
    line = frame(secret, fields)
    if pipe.write(line) != len(line):
        raise ValueError("SHORT_WRITE")
    pipe.flush()


class Child:
    """Injected into the hash-pinned E2 HttpGate. Single outstanding chat."""
    def __init__(self, secret, key_hash, reader, writer):
        self.secret, self.key_hash = secret, key_hash
        self.reader, self.writer = reader, writer
        self.lock = threading.Lock()
        self.failed = False
        self.serial = 0

    def send(self, request, model, signature, invoke, *, budgeted=False):
        if self.failed or not self.lock.acquire(False):
            self.failed = True
            raise ValueError("CONTROL_BUSY")
        try:
            def binding():
                keys = request.headers.get_list("X-AI-Client")
                if len(keys) != 1 or hashlib.sha256(keys[0].encode()).hexdigest() != self.key_hash:
                    raise ValueError("CLIENT_BINDING")
                data = json.loads(request.content)
                actual = hashlib.sha256(json.dumps([data["model"], data["messages"]],
                    sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                if data["model"] != model or actual != signature:
                    raise ValueError("REQUEST_BINDING")
                return request.method, str(request.url), tuple(request.headers.raw), request.content

            original = binding()
            self.serial += 1
            tag = [self.serial, model, signature]
            started = time.monotonic()
            write_frame(self.writer, self.secret, ["ASK", *tag])
            reply = decode(self.secret, self.reader.readline(513))
            expiry = reply[-1]
            if (reply[:-1] != ["GO", *tag] or type(expiry) is not float
                    or not math.isfinite(expiry) or original != binding() or self.failed
                    or not started <= time.monotonic() < min(expiry, started + 45)):
                raise ValueError("GRANT_INVALID")
            # R9B opt-in: give the exact existing grant deadline to the
            # checked send callback so its local token-budget recheck cannot
            # extend admission freshness. Legacy callbacks remain unchanged.
            response = invoke(min(expiry, started + 45)) if budgeted else invoke()
            write_frame(self.writer, self.secret, ["DONE", *tag, response.status_code])
            if decode(self.secret, self.reader.readline(513)) != ["ACK", *tag]:
                raise ValueError("ACK_INVALID")
            return response
        except BaseException:
            self.failed = True
            raise
        finally:
            self.lock.release()


class Session(guard.PerCallSession):
    def wait_for(self, alias):
        ob = super().wait_for(alias)
        age = ob.sample["models"][alias]["age_seconds"]
        self.expiry = min(ob.valid_until, ob.observed_mono + (guard.DIRECT_AGE - age),
                          self.started + guard.RUN_LIMIT)
        return ob


class Run:
    def __init__(self, client_sha256):
        require(guard.HEX64.fullmatch(client_sha256), "CLIENT_PIN")
        self.key_hash = client_sha256
        self.secret = secrets.token_bytes(32)
        self.rendered = False
        self.once = threading.Lock()

    def render(self, source):
        require(not self.rendered and hashlib.sha256(source).hexdigest() == RUNNER_SHA,
                "E2_RUNNER_CHANGED")
        self.rendered = True
        helpers = "import hmac, math, threading\n" + "\n".join(
            inspect.getsource(f) for f in (frame, decode, write_frame, Child))
        helpers += f"\n_e3d = Child({self.secret!r}, {self.key_hash!r}, sys.stdin.buffer, OUT.buffer)\n"
        text = source.decode().replace("class HttpGate:", helpers + "\nclass HttpGate:")
        anchor = "resp=old_send(client,request,*a,**kw)"
        require(text.count(anchor) == 1, "E2_SEND_CHANGED")
        text = text.replace(anchor, """if kind in ('llm','vlm'):
                    resp=_e3d.send(request,model,signature,lambda: old_send(client,request,*a,**kw))
                else:
                    resp=old_send(client,request,*a,**kw)""")
        # Protect a blocked child even if the outer docker client disappears.
        text = text.replace("    try: sys.exit(main())", """    if sys.argv[1:] == ['live']:
        import signal
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.alarm(1800)
    try: sys.exit(main())""")
        compile(text, "runner.py", "exec")
        return text.encode()

    def bind(self, fast, r5, r4, io, source, identity, key, consumed_sha):
        """Bind only to independent preflight pins after E2 consumes approval."""
        require(identity and consumed_sha and guard.CLIENT_KEY.fullmatch(key)
                and key not in (".", "..") and hashlib.sha256(key.encode()).hexdigest()
                == self.key_hash, "PREFLIGHT_BINDING")
        marker = guard.MarkerBinding(
            Path.home()/".local/share/talentscope-v49/e1-execution-consumed", consumed_sha)
        marker.check()
        observer = guard.TargetObserver(fast, r5, r4, io, source, marker,
                                        expected_identity=identity)
        observer.fast.client_key, observer.fast.client_pinned = key, True
        observer.policy_pin = (1, None, None, None)
        return observer

    def serve(self, observer, reader, writer, evidence):
        """Run under E2 external 1800s supervisor. Close stdin on every exit."""
        require(self.once.acquire(False), "RUN_ALREADY_USED")
        try:
            require(self.rendered and hashlib.sha256(Path(guard.__file__).read_bytes()).hexdigest()
                    == GUARD_SHA, "SOURCE_BINDING")
            require(observer.expected_identity_bound and observer.identity_pin
                    and observer.marker.expected is not None
                    and observer.fast.client_pinned
                    and hashlib.sha256(observer.fast.client_key.encode()).hexdigest() == self.key_hash
                    and observer.policy_pin == (1, None, None, None), "PREFLIGHT_BINDING")
            observer.marker.check()
            session = Session(observer)
            session.waited = getattr(observer, "preflight_seconds", 0.0)
            require(guard.number(session.waited, 0, guard.TOTAL_WAIT)
                    and session.waited < guard.TOTAL_WAIT, "WAIT_BUDGET_EXHAUSTED")
            self._pump(session, reader, writer, evidence)
            observer.marker.check()
            require(session.sent[guard.ALIASES[0]] > 0 and not session.latched
                    and session.clock() < session.started + guard.RUN_LIMIT, "INCOMPLETE_RUN")
        except Exception as error:
            raise guard.Hold(guard.safe_reason(error)) from None
        finally:
            writer.close()

    def _pump(self, session, reader, writer, evidence):
        serial = 0
        while True:
            line = reader.readline(65537)
            if not line:
                return
            require(len(line) <= 65536 and line.endswith(b"\n"), "PIPE_FORMAT")
            if not line.startswith(b"E3D"):
                evidence(line)
                continue
            op, index, alias, digest = decode(self.secret, line)
            serial += 1
            require(op == "ASK" and type(index) is int and index == serial, "CONTROL_ORDER")
            tag = [index, alias, digest]

            def grant(model, signature):
                require([model, signature] == tag[1:] and session.clock() < session.expiry,
                        "GRANT_EXPIRED")
                write_frame(writer, self.secret, ["GO", *tag, float(session.expiry)])
                done = decode(self.secret, reader.readline(513))
                require(done[:-1] == ["DONE", *tag], "CONTROL_STATUS")
                return SimpleNamespace(status_code=done[-1])

            session.dispatch_once(alias, digest, grant)
            write_frame(writer, self.secret, ["ACK", *tag])
