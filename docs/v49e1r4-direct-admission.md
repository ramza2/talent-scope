# V49-E1-R4 Direct Metrics Admission

Scope: server-local acceptance tooling only. No product runtime, ModelOps, image,
schema or deployment change. R4-B is offline development; R4-C and actual AI
analysis are separately approved steps.

## Source and policy

- Product base: df35f2ed376c675ff81c23acbc11bc6ac0152143.
- ModelOps contract checked at 7e426babf9a0a280387fee71c9039cd82195d42b.
- V43 transport remains immutable: e7b25dd679360a30dd90aecbd7de0fe2aaee9243,
  scripts/v43e3r_guard.py, blob cef46a1f0a2f28332c3da3f0f3d0c6039225d323.
- Use the exact R3 source.py readiness probe (SHA256
  dc35d3f1517b86b5186afe7072fd0dd0ce26143d7444b06dc81c6518cfbe75d7).
  The new CLI pins both inputs and does not execute the V43 stored-metrics gate.
- Direct Node Agent GET /internal/v1/deployments/{deployment_id}/runtime-metrics
  is the sole runtime load decision source. Resolve the registered Node via the
  existing Backend API; require its origin to equal a separately verified,
  operator-approved origin for this server. R4-C must establish that value,
  not guess it from an example or discover arbitrary external endpoints.
- GET runs inside the uniquely identified existing ModelOps Worker, using its
  existing node_agent_token in process. No credential export, mutation API,
  redirects, proxy, raw response logging, or token in command arguments.
- Direct request bound: 8 seconds including Docker exec; HTTP timeout 6 seconds.
  Require AVAILABLE, VLLM_PROMETHEUS, complete valid gauges, correct deployment,
  full container ID and StartedAt, sampled_at inside the current request, strictly
  newer than the previous accepted direct observation, and age <=10 seconds
  at completion of the joint observation. Fail closed on all lookup failures.
  This strict time contract assumes a common accurate host clock; verify live
  response times in R4-C. Do not silently loosen the deadline on failure.
- Backend runtime/latest is best-effort diagnostic only (2-second bound per model).
  Log normalized stored/direct gauges, age and disagreement; unavailable or
  stale stored values cannot replace or veto valid direct observations.
- Both models must pass in a joint sample. Gateway all four inflight counters
  zero, active/observed deployment and routing version consistency, managed
  healthy RUNNING instance, node/origin and GPU assignment, direct
  running/waiting zero and KV <=0.70. Re-resolve both routes, deployment/node/GPU
  identities and ModelOps services after sampling. GPU snapshot covers the union
  of their assigned devices. Seven consecutive joint observations, 5-second
  interval, 300-second overall deadline, average <=30% per GPU, at most one
  sample >=90% per GPU. Failure clears window; pinned identity changes abort.
- Reuse the original R3 DB/Redis priority/unacked readiness probe each sample.
  The outer R3 wrapper still owns the operating version, full Celery idle check,
  source/config fingerprint, isolation, lock, and cleanup guards.

## Integration contract (not executed by this PR)

The existing R3 PuTTY script is an external artifact, not a file in main.
R4-B adds a standalone guard; it does not rewrite that artifact or change
operating Git. R4-C is read-only and must not export personal documents, create
replay containers, consume approval or run AI. Verify the actual ModelOps Node
Agent origin, authentication, payload and timing, then the new admission
observer under a bounded window.

After separate R4-D approval, retain R3's early gateway gate, all existing
baseline/prepare/cleanup and final fingerprint/worker/queue checks. Replace only
its final dual admission invocation with this guard's observe mode. Pass the
exact V43 guard and R3 readiness probe extracted into its existing private
tmpfs directory, production Redis and TalentScope Worker container IDs, the
verified agent origin, the existing V49 execution marker, and a fresh private
proof file path. Use python3 -B. Accept only zero exit plus the explicit
DIRECT_DUAL_ADMISSION: PASS message.

After the original final read-only checks, call the same guard's recheck mode
with the same arguments/proof immediately before the existing atomic,
noclobber approval marker creation. Recheck repeats a joint sample, pins the
original identity and last timestamps, checks the rolling seven-sample GPU
window and original proof age <60 seconds. Require zero exit and
DIRECT_FINAL_RECHECK: PASS. Any failure leaves approval unconsumed. Proof is
0600 inside a private owner-only directory; remove it with the R3 tmpfs.
Do not persist proof contents in evidence. Preserve the outer flock and
one-time marker and exactly one existing runner execution, with no automatic
analysis retry. Neither guard mode creates, deletes or resets the marker,
calls generation, or executes analysis. An observation or proof is not
permission to execute AI and is not a GPU lease.

## Verification

Run locally with Python 3.12 or later:
    PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider scripts/test_v49e1r4_guard.py

Fake transport/clock and mocked HTTP only. Covers bidirectional stored/direct
disagreement, stale or unavailable observations, gauge/type errors, lookup
and auth failures, identity drift, routing, both models, DB/Redis gate,
consecutive observation reset, GPU limits, proof/recheck and consumed marker.
57 tests passed locally on Python 3.13.5; the existing CI now also invokes the
focused tests on Python 3.12. CI result and actual server response remain
unverified at PR creation. Admission cannot reserve GPU capacity or prevent
new requests from other services after the observation.
