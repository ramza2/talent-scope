#!/usr/bin/env bash
# Server-local replay, exact product commit; no compose mutations or image builds.
set -Eeuo pipefail
umask 077
REPO=/home/openlink/talent-scope
BASE=d12cce2957c4af9e757101768bc6b4c86ee20972
TARGET=914127b883e06ec302a29ff2efe544f1cf17d4c2
TOOL="$1"
MODE="${2:---prepare}"
case "$MODE" in --prepare|--run) ;; *) exit 2;; esac
[[ "$TOOL" =~ ^[0-9a-f]{40}$ ]]
test "$(id -un)" = openlink
cd "$REPO"
test "$(git branch --show-current)" = main
test "$(git rev-parse HEAD)" = "$BASE"
test -z "$(git status --porcelain --untracked-files=no)"
git cat-file -e "$TARGET^{commit}"
git cat-file -e "$TOOL^{commit}"
git merge-base --is-ancestor "$TARGET" "$TOOL"
git diff --quiet "$TARGET" "$TOOL" -- backend
test "$(git diff --name-only "$TARGET" "$TOOL" | sort)" = "$(printf '%s\n' scripts/v43e3b_isolated_replay.py scripts/v43e3b_isolated_replay.sh | sort)"
DC=(docker compose --env-file .env.server -f docker-compose.server.yml -f docker-compose.server.images.yml -f docker-compose.server.v42-flags.yml)
SERVICES=(api worker beat frontend postgres redis minio)
declare -A BEFORE
snapshot() {
    local name cid
    for name in "${SERVICES[@]}"; do
        cid="$("${DC[@]}" ps -q "$name")"
        test -n "$cid"
        printf '%s ' "$name"
        docker inspect --format '{{.Id}} {{.State.StartedAt}} {{.Image}} {{.State.Status}}' "$cid"
    done
}
API="$("${DC[@]}" ps -q api)"
WORKER="$("${DC[@]}" ps -q worker)"
PROD_PG="$("${DC[@]}" ps -q postgres)"
PROD_REDIS="$("${DC[@]}" ps -q redis)"
BE=sha256:f2506741f3e71eb95c3e4f301d41ab8fb3112dbeff3e6481e9b53938fbbd89d8
PG=sha256:7b822b0aac60967beb1ea5e576b8602c94c300a157d187f385ae3e0da199b90a
REDIS=sha256:ff02b58f971e7d7d156a1267e283fcbbeee91773b6aa36c49dac28ecfe28eadf
test "$(docker inspect --format '{{.Image}}' "$API")" = "$BE"
test "$(docker inspect --format '{{.Image}}' "$WORKER")" = "$BE"
test "$(docker inspect --format '{{.Image}}' "$PROD_PG")" = "$PG"
test "$(docker inspect --format '{{.Image}}' "$PROD_REDIS")" = "$REDIS"
for id in "$BE" "$PG" "$REDIS"; do docker image inspect "$id" >/dev/null; done
BEFORE_SNAPSHOT="$(snapshot)"
test "$(printf '%s\n' "$BEFORE_SNAPSHOT" | grep -c ' running$')" = 7
# Source material only in private RAM-backed tmpfs. No persistent fixture copies.
test "$(stat -f -c %T /dev/shm)" = tmpfs
TMP="$(mktemp -d /dev/shm/talentscope-v43e3.XXXXXXXX)"
CODE="$(mktemp -d /tmp/talentscope-v43e3-code.XXXXXXXX)"
WT="$CODE/worktree"
PY="$TMP/runner.py"
SUFFIX="$(openssl rand -hex 6)"
PREFIX="ts-v43e3-$SUFFIX"
PG_NAME="$PREFIX-pg"
REDIS_NAME="$PREFIX-redis"
NET_NAME="$PREFIX-net"
NET_ID=""
PG_ID=""
REDIS_ID=""
RUN_ID=""
FINGERPRINT=""
STAGE=setup

safe_error() {
    # Only known safe lines from private export logs, not stack traces or source.
    grep -E '^RUNNER_BLOCKER: [A-Za-z0-9_]+$' "$1" || true
}
cleanup() {
    local rc=$? clean=0 safe=0 now current
    trap - EXIT INT TERM
    set +e
    for id in "$RUN_ID" "$REDIS_ID" "$PG_ID"; do
        if test -n "$id"; then
            docker rm -f -v "$id" >/dev/null 2>&1 || clean=1
        fi
    done
    if test -n "$NET_ID"; then
        docker network rm "$NET_ID" >/dev/null 2>&1 || clean=1
    fi
    if test -n "$FINGERPRINT" && test -f "$PY"; then
        current="$(docker exec -i "$API" python - fingerprint < "$PY" 2>"$TMP/fingerprint-after.err")"
        if test "$?" -eq 0 && test "$current" = "$FINGERPRINT"; then
            echo "OPERATING_TARGET_FINGERPRINT: UNCHANGED"
        else
            echo "OPERATING_TARGET_FINGERPRINT: FAIL_OR_UNVERIFIED"
            safe=1
        fi
    else
        echo "OPERATING_TARGET_FINGERPRINT: N/A (export not completed)"
        safe=1
    fi
    now="$(snapshot)"
    if test "$?" -eq 0 && test "$now" = "$BEFORE_SNAPSHOT"; then
        echo "OPERATING_7_CONTAINERS: UNCHANGED"
    else
        echo "OPERATING_7_CONTAINERS: FAIL_OR_UNVERIFIED"
        safe=1
    fi
    if test "$(git -C "$REPO" rev-parse HEAD)" = "$BASE" &&
       test "$(git -C "$REPO" branch --show-current)" = main &&
       test -z "$(git -C "$REPO" status --porcelain --untracked-files=no)"; then
        echo "OPERATING_GIT: UNCHANGED"
    else
        echo "OPERATING_GIT: FAIL_OR_UNVERIFIED"
        safe=1
    fi
    if test -d "$WT"; then
        git -C "$REPO" worktree remove "$WT" >/dev/null 2>&1 || clean=1
    fi
    rmdir "$CODE" 2>/dev/null || clean=1
    # Exact mktemp path, no shared directory deletion.
    case "$TMP" in /dev/shm/talentscope-v43e3.*) rm -rf -- "$TMP" || clean=1;; *) clean=1;; esac
    echo "CLEANUP: $([ "$clean" -eq 0 ] && echo PASS || echo FAIL)"
    echo "SAFETY: $([ "$safe" -eq 0 ] && [ "$clean" -eq 0 ] && echo PASS || echo FAIL_OR_UNVERIFIED)"
    if [ "$rc" -eq 0 ] && [ "$clean" -eq 0 ] && [ "$safe" -eq 0 ]; then
        if [ "$MODE" = --run ]; then
            echo "TALENTSCOPE_V43E3R_STRUCTURAL_REPLAY_PASS"
        else
            echo "TALENTSCOPE_V43E3R_PREPARE_PASS"
        fi
        exit 0
    fi
    echo "V43E3R_STOPPED: stage=$STAGE exit=$rc"
    exit 1
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

check_idle() {
    local q count gpu
    for q in document analysis index; do
        if ! count="$(docker exec "$PROD_REDIS" redis-cli LLEN "$q")"; then
            echo "RUNNER_BLOCKER: REDIS_QUEUE_UNVERIFIED"
            return 1
        fi
        if ! [[ "$count" =~ ^[0-9]+$ ]]; then
            echo "RUNNER_BLOCKER: REDIS_QUEUE_UNVERIFIED"
            return 1
        fi
        printf 'QUEUE_%s: %s\n' "$q" "$count"
        if [ "$count" != 0 ]; then
            echo "RUNNER_BLOCKER: REDIS_QUEUE_BUSY"
            return 1
        fi
    done
    if [ "$MODE" = --prepare ]; then
        echo "GPU_GUARD: N/A (no AI calls)"
        return 0
    fi
    if ! gpu="$(nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits)"; then
        echo "RUNNER_BLOCKER: GPU_STATUS_UNVERIFIED"
        return 1
    fi
    if ! printf '%s\n' "$gpu" | awk 'NF {n++; if ($1 !~ /^[0-9]+$/ || $1 != 0) bad=1} END {exit !(n==2 && !bad)}'; then
        echo "RUNNER_BLOCKER: GPU_BUSY_OR_UNVERIFIED"
        return 1
    fi
    echo "GPU_GUARD: PASS"
}

echo "===== 1. pinned source and read-only export ====="
STAGE=export
git show "$TOOL:scripts/v43e3b_isolated_replay.py" > "$PY"
# Syntax validation without executing source or persisting bytecode.
python3 - "$PY" <<'CHECK'
import ast, pathlib, sys
ast.parse(pathlib.Path(sys.argv[1]).read_text())
CHECK
git worktree add --detach "$WT" "$TARGET" >/dev/null
test "$(git -C "$WT" rev-parse HEAD)" = "$TARGET"
# Establish the target fingerprint before any workload guard can stop the run.
STAGE=fingerprint
if ! FINGERPRINT="$(docker exec -i "$API" python - fingerprint < "$PY" 2>"$TMP/fingerprint.err")"; then
    safe_error "$TMP/fingerprint.err"
    exit 1
fi
[[ "$FINGERPRINT" =~ ^[0-9a-f]{64}$ ]]
STAGE=idle_guard
check_idle
STAGE=export
# Match the live worker's settings/caller identity, not API defaults.
if ! CONFIG_FP="$(docker exec -i "$WORKER" python - config-fingerprint < "$PY" 2>"$TMP/config.err")"; then
    safe_error "$TMP/config.err"
    exit 1
fi
[[ "$CONFIG_FP" =~ ^[0-9a-f]{64}$ ]]
if ! docker exec -i "$WORKER" python - export < "$PY" > "$TMP/input.json" 2>"$TMP/export.err"; then
    safe_error "$TMP/export.err"
    exit 1
fi
EXPORTED_FP="$(python3 - "$TMP/input.json" <<'READ'
import json, sys, re
data = json.load(open(sys.argv[1]))
value = data["fingerprint"]
assert re.fullmatch(r"[a-f0-9]{64}", value)
print(value)
READ
)"
test "$EXPORTED_FP" = "$FINGERPRINT"
echo "SOURCE_EXPORT: PASS (target only, no user credentials)"
STAGE=schema_export
# Use the actual production schema only, never a full data dump.
docker exec "$PROD_PG" sh -c '
    export PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=15000"
    pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --schema-only --no-owner --no-privileges --lock-wait-timeout=5s
' > "$TMP/schema.sql" 2>"$TMP/schema.err"
test -s "$TMP/schema.sql"

echo "===== 2. temporary DB, Redis, network ====="
STAGE=isolated_services
PASSWORD="$(openssl rand -hex 24)"
MARKER="$(openssl rand -hex 24)"
printf 'POSTGRES_USER=tsiso\nPOSTGRES_DB=tsiso_v43e3\nPOSTGRES_PASSWORD=%s\n' "$PASSWORD" > "$TMP/pg.env"
NET_ID="$(docker network create --driver bridge --label "talentscope.replay=$PREFIX" "$NET_NAME")"
PG_ID="$(docker create --pull never --name "$PG_NAME" --label "talentscope.replay=$PREFIX" \
    --network "$NET_NAME" --env-file "$TMP/pg.env" \
    --tmpfs /var/lib/postgresql/data:rw,nosuid,nodev,size=1024m \
    --memory 1536m "$PG")"
docker start "$PG_ID" >/dev/null
REDIS_ID="$(docker create --pull never --name "$REDIS_NAME" --label "talentscope.replay=$PREFIX" \
    --network "$NET_NAME" --tmpfs /data:rw,nosuid,nodev,size=32m \
    --memory 128m "$REDIS" redis-server --save "" --appendonly no)"
docker start "$REDIS_ID" >/dev/null
for i in $(seq 1 60); do
    if docker exec "$PG_ID" pg_isready -h 127.0.0.1 -U tsiso -d tsiso_v43e3 >/dev/null 2>&1; then break; fi
    sleep 1
done
docker exec "$PG_ID" pg_isready -h 127.0.0.1 -U tsiso -d tsiso_v43e3 >/dev/null
test "$(docker exec "$REDIS_ID" redis-cli ping)" = PONG
docker exec -i "$PG_ID" psql -X -U tsiso -d tsiso_v43e3 -v ON_ERROR_STOP=1 \
    < "$TMP/schema.sql" > "$TMP/restore.log" 2>&1
docker exec -i "$PG_ID" psql -X -U tsiso -d tsiso_v43e3 -v ON_ERROR_STOP=1 \
    > "$TMP/marker.log" 2>&1 <<SQL
INSERT INTO alembic_version(version_num) VALUES ('0004_analysis_deferred_status');
CREATE TABLE public.ts_v43e3_isolation_guard(marker text NOT NULL);
INSERT INTO public.ts_v43e3_isolation_guard(marker) VALUES ('$MARKER');
SQL
echo "ISOLATED_SCHEMA: PASS"

echo "===== 3. isolated runner ====="
STAGE=runner
cat > "$TMP/runner.env" <<ENV
APP_ENV=test
APP_SECRET_KEY=isolated
MODELOPS_API_KEY=
DATABASE_URL=postgresql+psycopg://tsiso:$PASSWORD@$PG_NAME:5432/tsiso_v43e3
REDIS_URL=redis://$REDIS_NAME:6379/0
S3_ENDPOINT=http://127.0.0.1:9
S3_ACCESS_KEY=isolated
S3_SECRET_KEY=isolated
ISO_PG_HOST=$PG_NAME
ISO_REDIS_HOST=$REDIS_NAME
ISO_MARKER=$MARKER
REPLAY_MODE=$MODE
PYTHONDONTWRITEBYTECODE=1
PYTHONPATH=/app
ENV
# Mount only required fixture/runner files, not schema logs or credential files.
RUN_ID="$(docker create --pull never --name "$PREFIX-run" \
    --label "talentscope.replay=$PREFIX" --network "$NET_NAME" \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,size=512m --memory 4096m \
    --env-file "$TMP/runner.env" \
    -v "$WT/backend:/app:ro" -v "$PY:/runner.py:ro" \
    -v "$TMP/input.json:/fixture/input.json:ro" -w /app \
    "$BE" python /runner.py run)"
# Ensure the created runner has only the unique network and no published ports.
test "$(docker inspect --format '{{range $n,$v := .NetworkSettings.Networks}}{{$n}}{{end}}' "$RUN_ID")" = "$NET_NAME"
test "$(docker inspect --format '{{len .HostConfig.PortBindings}}' "$RUN_ID")" = 0
STAGE=before_run_guard
test "$(docker exec -i "$API" python - fingerprint < "$PY" 2>"$TMP/fingerprint-before.err")" = "$FINGERPRINT"
if ! CURRENT_CONFIG_FP="$(docker exec -i "$WORKER" python - config-fingerprint < "$PY" 2>"$TMP/config-before.err")"; then
    safe_error "$TMP/config-before.err"
    exit 1
fi
test "$CURRENT_CONFIG_FP" = "$CONFIG_FP"
if ! docker exec -i "$WORKER" python - readiness < "$PY" 2>"$TMP/readiness.err"; then
    safe_error "$TMP/readiness.err"
    exit 1
fi
check_idle
STAGE=isolated_replay
# --prepare performs all local DB and source checks, then exits before LLM.
# --run executes exactly one analysis after the same checks, with no retry.
docker start -a "$RUN_ID"
test "$(docker inspect --format '{{.State.ExitCode}}' "$RUN_ID")" = 0
STAGE=completed
