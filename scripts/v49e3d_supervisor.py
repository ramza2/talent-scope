"""Private E2 supervisor. Only called from the hash-bound E2 wrapper."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import v49e1r4_guard as r4
import v49e1r5_shadow as r5
import v49e1r5_fast as fast
import v49e3b_call_guard as guard
from v49e3b_call_guard import require
from v49e3d_isolated_gate import Run, RUNNER_SHA

PRIOR = "e3c.r3.r1.bY5fFAJK"
R3_LOG = "8b299c3c1ebc42172b39e3b9e5ff15d061b730ccd9e3f639465bcc699246cadc"
POLICY_LOG = "419c7fd237298e16fe8f23a71d2b47d1da7acb6447b62368c3c4736b736d67d2"

# No bearer material in argv, env, logs or an additional file. Framing leaves
# stdin open for the child. Never fall back to the unmodified runner.
BOOT = """import sys,hashlib,signal
signal.alarm(1800)
f=sys.stdin.buffer
n=int.from_bytes(f.read(4),'big')
if not 0<n<=131072: raise SystemExit(90)
h=f.read(32)
s=f.read(n)
if len(s)!=n or hashlib.sha256(s).digest()!=h: raise SystemExit(91)
__file__='/tmp/v49e1/runner.py'
sys.argv[0]=__file__
exec(compile(s,__file__,'exec'),globals())
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def prior(out):
    def read(folder, name):
        p = out / folder / name
        require(p.resolve() == p and p.is_file() and p.stat().st_uid == os.getuid()
                and p.stat().st_size <= 2**21, "PRIOR_FILE")
        return p.read_bytes()

    require(sha(read(PRIOR, "e3c-observation.log")) == R3_LOG
            and read(PRIOR, "e3c.status") == b"E3C_PROBE_RC: 0; TEE_RC: 0; STDERR_BYTES: 0\n"
            and read(PRIOR, "e3c.exit-code") == read(PRIOR, "tee.exit-code") == b"0\n",
            "R3R1_HISTORY")
    policy = "e3c.r2.r2.jH3pIayF"
    require(sha(read(policy, "receipt.log")) == POLICY_LOG
            and not os.path.lexists(out / policy / "rollback-db-receipt.json"), "POLICY_HISTORY")
    intent = json.loads(read(policy, "policy-intent.json"))
    result = json.loads(read(policy, "apply-result.json"))
    require(result["status"] == "PASS" and result["policy_id"] == intent["policy_id"]
            and intent["policy_enabled"] is True and intent["expected_fields"] == dict(
                max_concurrent_requests=1, max_input_tokens=None, max_output_tokens=None,
                priority=None) and guard.HEX64.fullmatch(intent["key_sha256"]), "CLIENT_RECEIPT")
    return intent["key_sha256"]


def identity(pin, proof, worker, redis):
    old = proof["identity"]
    require(old["services"] == pin["services"] and old["agent_worker"] ==
            pin["service_instances"]["worker"] and old["talentscope_worker"] == worker
            and old["talentscope_redis"] == redis and worker != redis
            and set(old["routes"]) == set(pin["routes"]) == set(guard.ALIASES), "R4_BINDING")
    for alias in guard.ALIASES:
        route, expected = old["routes"][alias], pin["routes"][alias]
        require(set(route) == set(expected) | {"gpus"} and route["gpus"]
                and all(route[k] == v for k, v in expected.items()), "R4_ROUTE")
    a, b = guard.ALIASES
    require(set(old["routes"][a]["gpus"]).isdisjoint(old["routes"][b]["gpus"]), "GPU_OVERLAP")
    return dict(services=old["services"], instances=pin["service_instances"],
                routes=old["routes"], talentscope_worker=worker, talentscope_redis=redis)


def fail_timeout(*_):
    raise guard.Hold("SUPERVISOR_TIMEOUT")


def supervise(command, payload, run, observer, evidence, seconds=1800):
    """For a dedicated main process. Bound even a partial line or stalled ACK."""
    require(0 < seconds <= 1800 and len(payload) in range(1, 131073), "PIPE_BOUNDS")
    require(signal.getitimer(signal.ITIMER_REAL) == (0, 0), "SUPERVISOR_TIMER_BUSY")
    previous = signal.signal(signal.SIGALRM, fail_timeout)
    proc = None
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=None, start_new_session=True)
        packet = len(payload).to_bytes(4, "big") + hashlib.sha256(payload).digest() + payload
        require(proc.stdin.write(packet) == len(packet), "SHORT_BOOTSTRAP")
        proc.stdin.flush()
        run.serve(observer, proc.stdout, proc.stdin, evidence)
        require(proc.wait() == 0, "RUNNER_EXIT")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        if proc is not None:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=5)
            proc.stdout.close()
            proc.stdin.close()


def docker_command(cid):
    require(guard.HEX64.fullmatch(cid), "RUNNER_ID")
    return ["docker", "exec", "-i", cid, "python", "-B", "-u", "-c", BOOT, "live"]


def context(tmp, worker, redis):
    require(all(guard.HEX64.fullmatch(x) for x in (worker, redis)), "SERVICE_ID")
    pin = json.loads((tmp / "node-pin.json").read_bytes())
    proof = json.loads((tmp / "admission-proof.json").read_bytes())
    expected = identity(pin, proof, worker, redis)
    source = (tmp / "source.py").read_bytes()
    require(sha(source) == r5.SOURCE_SHA == r4.R3_SOURCE_SHA256, "SOURCE_CHANGED")
    io = r4.load_transport(tmp / "guard.py", redis, worker, tmp / "source.py")
    return expected, source.decode(), io


def main():
    mode, worker, redis, cid, *extra = sys.argv[1:]
    tmp = Path(__file__).resolve().parent.parent
    out = Path.home() / ".local/share/talentscope-v49"
    require(sys.flags.isolated and not sys.flags.optimize and os.path.samestat(
        os.fstat(9), out.stat()) and tmp.parent == Path("/dev/shm")
        and tmp.name.startswith("talentscope-v49e2.") and tmp.stat().st_mode & 0o077 == 0,
        "OUTER_CONTEXT")
    key_hash = prior(out)
    if mode == "history" and (worker, redis, cid, extra) == ("-", "-", "-", []):
        guard.MarkerBinding(out / "e1-execution-consumed").check()
        print("E3D_R3R1_HISTORY: VERIFIED (observations only)")
        return
    shared = mode.startswith("shared-")
    if shared:
        import v49e3d_shared as admission
        mode = mode.removeprefix("shared-")
        require(mode in admission.STAGES, "SHARED_MODE")
        require((cid == "-" if mode == "early" else guard.HEX64.fullmatch(cid))
                and (mode == "handoff" or not extra), "SHARED_ARGUMENTS")
        require(sha((tmp / "runner.py").read_bytes()) == RUNNER_SHA, "E2_RUNNER_CHANGED")
        key = None if mode == "early" else json.loads(
            (tmp / "input.json").read_bytes())["modelops_client_key"]
        result = admission.transition(tmp, mode, worker, redis, key_hash, out, key)
        if mode != "handoff":
            return
        state, source, io = result
        expected = state["identity"]
    else:
        expected, source, io = context(tmp, worker, redis)
    original = (tmp / "runner.py").read_bytes()
    require(sha(original) == RUNNER_SHA, "E2_RUNNER_CHANGED")
    if not shared:
        key = json.loads((tmp / "input.json").read_bytes())["modelops_client_key"]
    require(sha(key.encode()) == key_hash, "CLIENT_CHANGED")
    run = Run(key_hash)
    command = docker_command(cid)
    if mode == "precheck":
        guard.MarkerBinding(out / "e1-execution-consumed").check()
        live = fast.make_live(r5, r4, io, source, out / "e1-execution-consumed")
        ident, policy = live.identity(time.monotonic()+20, key, "precheck")
        require(ident == expected and guard.policy_fields(policy) == (1, None, None, None)
                and policy["state"] == "READY", "CURRENT_POLICY_OR_ROUTE")
        print("E3D_R3R1_AND_CURRENT_BINDING: PASS")
        return

    require(mode == "handoff" and len(extra) == 3, "HANDOFF_CONTEXT")
    consumed, start, evidence = extra
    observer = run.bind(fast, r5, r4, io, source, expected, key, consumed)
    if shared:
        observer.fast.last.update(state["last"])
        observer.preflight_seconds = state["spent"]
    marker = observer.marker.path.read_text().splitlines()
    require(marker[2] == "evidence="+evidence and Path(evidence).parent == out
            and Path(evidence).resolve() == Path(evidence), "MARKER_CONTEXT")
    # Consume only our private tmpfs runner copy, never a retained receipt.
    # An interrupted handoff cannot launch this same staged copy twice.
    payload = run.render(original)
    (tmp / "runner.py").unlink()

    def forward(line):
        require(sys.stdout.buffer.write(line) == len(line), "EVIDENCE_WRITE")
        sys.stdout.buffer.flush()

    observer.marker.check()
    elapsed = time.monotonic()-float(start)
    require(0 <= elapsed < 5 and (not shared or time.monotonic()-state["end"] < 5),
            "RECHECK_EXPIRED")
    supervise(command, payload, run, observer, forward)
    require(prior(out) == key_hash, "PRIOR_CHANGED")
    print("E3D_SUPERVISED_HANDOFF: COMPLETE")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("E3D_HOLD: " + guard.safe_reason(exc), flush=True)
        sys.exit(1)
