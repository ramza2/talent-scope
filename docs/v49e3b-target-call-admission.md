# V49-E3B — shared GPU per-call admission candidate

## Scope and retained evidence

Base: PR #184 / 4b77c35506ac5d7f7c63a279b0c59aca825c6109.
Production remains df35f2ed376c675ff81c23acbc11bc6ac0152143. ModelOps contract
reviewed at 7e426babf9a0a280387fee71c9039cd82195d42b. R4, R5 shadow, fast
observer, existing one-time execution marker and all production files are
unchanged. The two E2 HOLD receipts stop before a live runner launch. The
second has seven valid idle R4 observations but a new LLM inflight request at
final recheck. This is a race under a shared workload, not a reason to replay
the live runner or disregard that failure.

Re-evaluation of the 23 retained R5-C-R3 normalized samples (diagnostic only):

| Target | Raw target-load ready | Client UNENFORCED | Candidate ready |
|---|---:|---:|---:|
| qwen3-14b | 3/23 | 23/23 | 0/23 |
| qwen25-vl | 23/23 | 23/23 | 0/23 |

Explicit observed max_num_seqs: LLM 2, VLM 1 in all 23 samples.
These are prior observations, not current admission, not a reservation, and
not evidence of successful concurrent inference. No original logs or raw
document contents are added to the repository.

## Separate E3B policy (not an amendment to R4/R5)

- Target-only load: LLM bound alias/deployment inflight and Running <=1,
  VLM those counts and Running ==0. Both sides of the target scrape must
  meet the route-counter limit. Target Waiting ==0 and KV <=0.70.
  Unbound/global-unbound counters for both aliases must be zero.
- Explicit per-target max_num_seqs must be exactly 2/1; unknown, changed or
  invalid capacity fails closed. The non-target model need not be idle.
  Both routes, Docker/runtime instances, same registered node, route version,
  and their distinct GPU mappings are verified before/after. GPU percentages
  are validated and reported but not a load veto in this separately approved
  E3B policy. Shared/overlapping GPU assignment is HOLD, not a broadening.
- Reuse the exact pinned R5-fast batch identity/readiness implementation,
  existing local Node Agent reader and token location, and R4 direct timestamp
  validation. Scrape only the target model (<=8s), check age <=10s at the end
  and again just before handoff. No stored or historical metrics fallback.
  No proof, lease, extra token export, new endpoint, or inference transport.
- R5 Client policy verification is retained. Valid fresh non-LKG process-local
  PolicyStore, same key and applicable policy fields before/after and across
  the session, zero Client inflight in both phases under positive enforced
  limit. Nonzero priority requires current trusted scheduler evidence for
  the target. Missing/unlimited limit -> CLIENT_UNENFORCED (terminal HOLD,
  raw load readiness still reported). Invalid policy -> fail closed. AUTH OFF
  remains the pinned R5 observation contract; the client key is not a new
  authentication or isolation mechanism.
- Only *valid busy* observations can wait: gateway/runtime/queue/KV/unbound/
  client busy. A 5s read-only pause; 45s maximum per call including
  observations, 300s run-scoped cumulative pre-call budget, and 1800s outer
  run bound. Monotonic deadlines; failures do not restart the budget.
  Identity/marker/policy/transport/stale errors latch HOLD, not retry.
- The injectable synchronous dispatch boundary is covered with fake HTTP
  results only. Requires a pre-bound host identity and matching private
  consumed marker SHA; absent marker cannot dispatch. Digest of canonical
  [model, messages] (excluding token-cap changes) must be supplied by the
  existing E2 HttpGate, never emitted. No parallel/duplicate dispatch, 32
  LLM / 5 VLM upper bounds preserved. A single callback invocation, 429,
  non-2xx or exception -> terminal latch, no re-send. Any partial response
  validation/provider semantics, capabilities/token-count bounds, transport
  deadline and validated payload/model/origin binding still belong to E2
  HttpGate; this module must not replace that boundary.
- There is no atomic deployment-wide admission lease in ModelOps. Its
  ClientConcurrencyTracker is process-local and returns 429 rather than
  queueing when its Client limit is reached. Observation cannot prevent
  another project's arrival after the check. This candidate permits *only*
  a bounded one-shot handoff, accepting a safe HOLD on a real rejection.
  No global GPU/demand cap or fairness guarantee is claimed.

## Integration boundary

E3C: approved read-only host wrapper may run the CLI against each model with
the existing exact pinned baseline, lock, full DB/Redis/Celery checks,
registered local Node Agent/listener verification and before/after operational
invariants. Supply pinned fast/R5/R4/legacy and exact R3 readiness source,
full production Worker/Redis IDs, exact agent-origin, existing marker path
(absent). The CLI reports target observation PASS/HOLD only; it cannot
dispatch a request or create a marker. Do not loop running the old E2 wrapper.
Historical samples may be evaluated locally only, never handed to dispatch.

E3D is **not implemented or authorized in this PR**. An approved wrapper must
retain the E2 outer lock, original/preview hashes, schema-only export,
isolated DB/Redis/runner, no production changes, full pre/post fingerprints,
exclusive persistent approval marker, one analysis invocation and cleanup.
Bind the new host-side observer to the approved preflight identity and marker
before any live handoff. Use a limited private authenticated host↔runner
control channel (not Docker socket/host bind, production credentials, generic
URLs or arbitrary commands in runner); the existing HttpGate must validate
exact model/prompt digest, never resend, consume grant synchronously within
freshness deadline, and handle provider error/no-retry semantics. The
run-scoped wait and inference time budget must not reset on model switches,
and the existing 1800s timeout must be enforced externally on the runner.
Host↔runner binding, actual timing and actual AI quality still need separate
approval and verification. No live dispatch CLI exists here.

Current Client policy remains an explicit blocker. Do not create a new client,
change policy/auth mode, or loosen freshness merely to get PASS. A separately
approved policy review must assess effect on existing TalentScope Chat and
Embeddings (same Client counter) before any configuration change. A ModelOps
deployment-wide atomic reservation/queue would be a separate design, not
necessary to pretend that E3B already guarantees shared capacity.

## Verification

    PYTHONDONTWRITEBYTECODE=1 python -B -m unittest discover -s scripts -p 'test_v49e3b_call_guard.py'

47 offline tests, Python 3.12. Existing fast/R5/R4 dependency bytes and
decision functions unchanged; mock clock, batch Docker/HTTP output, direct
scrape, marker fixtures and fake dispatch only. Includes selected-model
loading, GPU utilization 100%, non-target load, capacity/identity/priority/
client drift, freshness, bounded wait, duplicate/concurrent/error latch,
zero actual dispatch on HOLD, budget and marker protection. Existing R4/R5
CI steps retained; add E3B focused test. No operating tests, AI calls, actual
approval marker, server configuration changes, model restarts, or Cursor.
