# V49-E1-R5-B-R1 — optimized read-only shadow observation

## Reason and scope

R5-C evidence r5c.NveYyPZM reported 0 valid, 10 DIRECT_STALE_OR_TIMEOUT and
1 GUARD_TIMEOUT. The exact old serial phase timing is unavailable. Source
inspection shows repeated Docker exec calls and policy/identity reads after
the first direct scrape, a plausible bottleneck. This PR changes the
observation transport, not the approved R5 decision thresholds or execution
permissions. Base 3d1977de67130b1118d1f6050511d13226302686 (PR #183).

New scripts/v49e1r5_fast.py loads exact immutable R5 and R4 files by Git blob
SHA, checks the readiness probe hash, and reuses the R4 transport, R5
identity/route/policy/direct reader contracts and R5 window/summary logic.
Existing R4, V43 and R5 files remain unchanged.

## Optimized flow

- Each pre/post identity phase: one Docker ps scoped to the ModelOps project,
  one batched inspect of the three expected services (full IDs, running,
  StartedAt, project/working-dir/service labels); one Gateway GET batch for
  policy and route evidence; one Backend GET batch with validated deployment,
  node and GPU UUIDs; one batched runtime inspect. The per-phase cache is
  destroyed even on failure, never used across samples and never falls back
  to older responses. Original resolve and route checks still apply.
- DB and Redis readiness use the pinned R3 code each sample before scrapes.
- Backend stored metrics: one best-effort diagnostic batch with a four-second
  outer deadline. Stored values never authorize a sample.
- Two direct Node Agent scrapes, maximum two threads, individual 8s deadline
  and existing 6s HTTP bound. No inference or other concurrent operations.
  Existing reader verifies the exact origin and host IPv4 before using the
  existing Worker token. Token stays inside the Worker.
- GPU snapshot followed by new policy/route/identity phase; all checks must
  pass. Both direct timestamps must be inside their own request intervals,
  monotonically newer and no more than 10s old at the end. No freshness
  relaxation. The 300s observation, 5s pause, seven GPU samples, three
  consecutive R5 load samples and all R4/R5 threshold rules remain unchanged.
- Policy GETs share a conservative 2s optional budget per phase (1.5s each
  at most); unavailable fields yield unverified policy, not an invented
  client slot. Raw load windows can still be compared. A complete required
  batch transport failure invalidates the sample. Required GETs have 4s
  HTTP timeouts and the existing 8s Docker command bound, subject to the
  overall observation deadline. No redirects, proxy, arbitrary URLs, writes,
  new credentials or mutation API. Responses are bounded per GET.
- Same final Shadow outputs and success semantics as R5. No proof file,
  execution permission, marker creation, AI call or Runner integration.

## Failure diagnostics

Each attempt emits SHADOW_SAMPLE_TIMING, including per-phase durations,
elapsed/remaining time, ages of any successfully scraped observations,
normalized direct gauges/capacity, normalized before/after Client policy,
and per-model errors. No raw response, client key, token or document
contents in evidence. Invalid attempt timing is diagnostic only, never
a window input. The original R5 observe function emits invalid reason and
resets windows; terminal identity/capacity/client/marker changes still abort.

DIRECT_TIMEOUT: individual scrape bound; DIRECT_AGE_EXCEEDED: end-of-sample
age above 10s; DIRECT_CLOCK_SKEW: negative final age; OBSERVATION_TIMEOUT:
overall deadline; STAGE_TIMEOUT: a required non-scrape command timeout
before overall deadline. Other R4/R5 validation failures are preserved.
A valid direct response from one model can appear in diagnostic output
even when the other model fails; that is not a valid joint observation.

## Verification and next step

    PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider scripts/test_v49e1r5_fast.py

41 tests passed locally (Python 3.13.5, 2.29s), with exact original R4/R5
Git blobs reconstructed and checked. Fake Docker commands, mock HTTP and
clock, real two-thread barrier. Tests cover original policy windows,
latency boundaries, no sequential fallback, invalid-window reset, post
load/identity changes, policy/metrics errors, marker protection, exact
dependency pin and loopback GET restrictions. The simulated 0.7s command
overhead and 2.05s scrape are assumptions, not measured live speed.
Python 3.12 CI added; result pending when PR created. Actual batch endpoint
timing and Node Agent concurrent scrape behavior remain unverified.

R5-C-R1 requires separate approval. Reuse the R5-C wrapper's operational
lock, exact Git/image/config/DB/Redis invariants, prior API evidence, local
Node Agent systemd/listener verification and cleanup. Extract the pinned
new module plus unchanged R5/R4/V43 and readiness probe in private tmpfs;
invoke python3 -B v49e1r5_fast.py with the old required arguments and
additional --r5 path to the exact original R5 file. The wrapper may aggregate
SHADOW_SAMPLE_TIMING separately from SHADOW_SAMPLE; retain invalid samples
and diagnostic evidence without counting them as valid. No server execution
or wrapper modification in this PR. R5-D individual-call protection and
R5-E live analysis remain separate approvals.
