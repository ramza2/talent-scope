"""Compose the private E2 wrapper in memory. No launch or marker-writing CLI."""
from hashlib import sha256
from pathlib import Path

E2_SHA = "201089a07d6c938ddd22f5e1d35e95ac044bd650d1ecb38fd55d41ce4f7d1a12"
MODULES = {
    "v49e1r4_guard": "878c56cdc06fb1d31f7465509e7e4d3fe350dc0b5241527f44931692d5c43d8a",
    "v49e1r5_shadow": "6eacc49797a4d8774a19fc17eb28e20a86ab0f93fd0c7da0b147af9db0cfbce6",
    "v49e1r5_fast": "ad5ad484671439f62960188468d118ed6f5cb759cbef1a75f75a2ecaa6216d52",
    "v49e3b_call_guard": "0363ddba97458d7ed85079cc545540baea5b5548af7ed65e21e632698d5aa7da",
    "v49e3d_isolated_gate": "b7887633b457a1240180ce869aefcdcc785dd449dcdce44b2299bb2cac48691c",
    "v49e3d_supervisor": "517b1cf4ad16d62cd515d8de4f4574231e3be461d3c7dd66dc3f63f1d98f6a0b",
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
