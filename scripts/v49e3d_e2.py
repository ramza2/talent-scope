"""Compose the private E2 wrapper in memory. No launch or marker-writing CLI."""
from hashlib import sha256
from pathlib import Path

E2_SHA = "201089a07d6c938ddd22f5e1d35e95ac044bd650d1ecb38fd55d41ce4f7d1a12"
SHARED_SHA = "4ee8a9b55a03472f9129beda8c59c232d59224fd6f1abb34c225c7f08bb03043"
MODULES = {
    "v49e1r4_guard": "878c56cdc06fb1d31f7465509e7e4d3fe350dc0b5241527f44931692d5c43d8a",
    "v49e1r5_shadow": "6eacc49797a4d8774a19fc17eb28e20a86ab0f93fd0c7da0b147af9db0cfbce6",
    "v49e1r5_fast": "ad5ad484671439f62960188468d118ed6f5cb759cbef1a75f75a2ecaa6216d52",
    "v49e3b_call_guard": "0363ddba97458d7ed85079cc545540baea5b5548af7ed65e21e632698d5aa7da",
    "v49e3d_isolated_gate": "6e514cd1144b20e6bdc744a3403952f956c16c408239c28c7759b4cb6a0a3b77",
    "v49e3d_supervisor": "e8d6e7f8a36a304cb5b2c36b3488e20579acfb247d2e4c02365fa5acef0e74df",
}
ORIGINAL = 'timeout --signal=TERM --kill-after=10s 1800s docker exec "$RUNID" python -B -u /tmp/v49e1/runner.py live'
HOST = 'python3 -I -B -u "$TMP/e3d/v49e3d_supervisor.py"'
ARGS = '"$WORKER" "$PROD_RED" "$RUNID"'


def integrate(original):
    if sha256(original).hexdigest() != E2_SHA:
        raise ValueError("E2_WRAPPER_CHANGED")
    text = original.decode()

    def replace(old, new):
        nonlocal text
        if text.count(old) != 1:
            raise ValueError("E2_ANCHOR_CHANGED")
        text = text.replace(old, new)

    install = ['mkdir -m 700 "$TMP/e3d"']
    for name, digest in MODULES.items():
        data = Path(__file__).with_name(name+".py").read_bytes()
        if sha256(data).hexdigest() != digest or not data.endswith(b"\n"):
            raise ValueError("MODULE_CHANGED")
        compile(data, name, "exec")
        path = f'"$TMP/e3d/{name}.py"'
        install.extend([f"cat > {path} <<'E3D_MODULE'", data.decode()[:-1],
                        "E3D_MODULE", f'require MODULE_PIN test "$(sha256sum {path} | cut -d " " -f1)" = {digest}'])
    install.append(f"{HOST} history - - -")
    replace("STAGE=read_only_fingerprint", "\n".join(install)+"\nSTAGE=read_only_fingerprint")
    replace("STAGE=final_safety", f"timeout 30s {HOST} precheck {ARGS}\nSTAGE=final_safety")
    replace("RECHECK_FINISHED=$SECONDS", """RECHECK_FINISHED=$SECONDS
RECHECK_MONO="$(python3 -I -B -c 'import time; print(time.monotonic())')" """.rstrip())
    replace(ORIGINAL, f'timeout --signal=TERM --kill-after=10s 1800s {HOST} handoff {ARGS} '
            '"$TOKEN_HASH" "$RECHECK_MONO" "$EVIDENCE"')
    replace("require LIVE_QUALITY ", """require LIVE_STDERR_EMPTY test ! -s "$TMP/live.err"
require SUPERVISED grep -Fxq 'E3D_SUPERVISED_HANDOFF: COMPLETE' "$EVIDENCE/live-replay.log"
require LIVE_QUALITY """)
    replace('$OUT/e2.XXXXXXXX', '$OUT/e3d.XXXXXXXX')
    return text.encode()


def integrate_shared(original):
    """Explicit opt-in only. No switching from R4 on failure."""
    text = integrate(original).decode()
    name = "v49e3d_shared"
    data = Path(__file__).with_name(name+".py").read_bytes()
    if sha256(data).hexdigest() != SHARED_SHA:
        raise ValueError("SHARED_MODULE_CHANGED")
    compile(data, name, "exec")
    path = f'"$TMP/e3d/{name}.py"'
    install = (f"cat > {path} <<'E3D_SHARED'\n" + data.decode() + "E3D_SHARED\n"
               + f'require SHARED_PIN test "$(sha256sum {path} | cut -d " " -f1)" = {SHARED_SHA}\n')

    def span(first, stop, replacement):
        nonlocal text
        if text.count(first) != 1 or text.count(stop) != 1:
            raise ValueError("SHARED_ANCHOR_CHANGED")
        i = text.index(first)
        j = text.index(stop, i)
        text = text[:i] + replacement + text[j:]

    def phase(label, seconds):
        args = ARGS if label != "early" else '"$WORKER" "$PROD_RED" -'
        return (f'STAGE=shared_{label}\n'
                f'timeout --kill-after=5s {seconds}s {HOST} shared-{label} {args} '
                f'2>"$TMP/shared-{label}.err" | tee "$EVIDENCE/shared-{label}.log"\n'
                f'require SHARED_STDERR test ! -s "$TMP/shared-{label}.err"\n'
                f'require SHARED_PASS grep -q "^SHARED_PASS {label} " "$EVIDENCE/shared-{label}.log"\n')

    span("STAGE=early_gateway_guard\n", "source_cmd readiness\nSTAGE=read_only_export",
         install + phase("early", 50))
    span("guard_run observe 310s\n", "STAGE=final_safety\n",
         phase("observe", 310) + "GUARD_FINISHED=$SECONDS\n")
    span("STAGE=final_r4_recheck\n", "RECHECK_FINISHED=$SECONDS\n", phase("recheck", 35))
    span("require RECHECK_PASS grep ", "require FINAL_MARKER_ABSENT marker_absent\necho 'FINAL_PRE", "")
    old = HOST + " handoff " + ARGS
    if text.count(old) != 1:
        raise ValueError("SHARED_HANDOFF_CHANGED")
    return (text.replace(old, HOST+" shared-handoff "+ARGS)
            .replace("V49-E2; R4 ADMISSION", "V49-E3D-R3; SHARED ADMISSION")
            .replace("$OUT/e3d.XXXXXXXX", "$OUT/e3d.shared.XXXXXXXX")
            .replace("# R4 admission strictly", "# Shared admission strictly").encode())
