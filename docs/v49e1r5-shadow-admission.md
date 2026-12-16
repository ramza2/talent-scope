# V49-E1-R5 shared GPU policy — observation only

R5-B scope: compare proposed admission thresholds under a shared GPU workload.
This is a standalone read-only shadow tool, NOT an execution gate. R4 and V43
are unchanged. No product runtime, database, images, deployment, ModelOps or
Runner integration changes. R5-C server execution, R5-D per-call protection
and R5-E actual analysis each require separate approval.

## Pinned inputs and evidence

- Repository base cab97c41d36a1785a790262cd90e419303b2df4b (PR #182).
- Production TalentScope remains df35f2ed376c675ff81c23acbc11bc6ac0152143.
- ModelOps contract reviewed at 7e426babf9a0a280387fee71c9039cd82195d42b.
- R4 Guard blob fb2d155aa3cffe0439916d472c29b018dd2bec40; exact R3
  readiness source and V43 transport pins remain in force.
- R4-C-R1 r4c.r1.NZJ9TSqk: direct contract passed for both models;
  44 gateway blocks, no complete dual-model observation. Actual qwen3-14b
  max_num_seqs 2 previously confirmed by OPS-DIAG-01, not assumed from defaults.
- Local Node Agent origin http://host.docker.internal:8100 and host IPv4
  172.17.0.1; Routing Version 25. No alternate origin or routing version
  accepted by this tool.

## One common observation

Unlike R4's early busy exit, R5 shadow obtains both models' route counters
(before and after), fresh direct Runtime gauges, explicit capacity evidence,
mapped GPU utilization and the R3 read-only DB/Redis readiness check even when
load is above the proposed thresholds. Invalid identity or telemetry never
enters either comparison. Stored Backend metrics remain diagnostic only.
Direct request <=8s, direct sample age <=10s at joint sample completion,
monotonically newer sampled_at within the current request. No stale fallback.
Identity, capacity, client key or origin changes abort the window as applicable.
Use the existing R4 transport and auth-preserving Node Agent GET reader; extend
the normalized output only with explicit max_num_seqs evidence. Reject a
different hostname address before credential use. No raw token/argv/prompt,
response body or client key is emitted in evidence.

## Window rules

| Condition | R4-equivalent | R5 proposed |
|---|---|---|
| LLM Alias and Deployment inflight (both observations) | 0 | <=1 |
| LLM Running | 0 | <=1 |
| LLM Waiting | 0 | 0 |
| VLM Alias/Deployment inflight, Running/Waiting | 0 | 0 |
| Both Unbound counters | 0 | 0 |
| Both KV ratios | <=0.70 | <=0.70 |
| GPU observations | 7 | 7 |
| GPU average and high samples per device | <=30%, max one >=90% | unchanged |
| Consecutive eligible load observations | 7 | 3 |
| Observation pause and overall bound | 5s, 300s | unchanged |

R5 retains seven valid GPU observations across ordinary busy samples while
resetting the R5 load streak on overload. Invalid telemetry resets both
streaks and the GPU window. R4-equivalent requires seven consecutive fully
idle load samples, making its GPU window comparable to R4. Both decisions
are derived from the identical samples, not two separate replay periods.
The tool observes the entire bounded interval even if would-pass occurs.

## Client policy and capacity prerequisites

Read actual MODELOPS_CLIENT_KEY from the production TalentScope Worker,
without logging its value, using the existing Gateway origin/config contract.
For the pinned AUTH OFF environment, read existing internal GET endpoints
auth/stats, policies/runtime, policies/{key}/concurrency and policies/{key}.
Require ready DB-connected fresh policy snapshots (<=60s, not LKG), matching
client and limit, process-local scope. Record only normalized concurrency
limit, current count, token limits and priority. Nonzero priority requires
trusted route scheduler evidence for both models. The capacity evidence is
Node Agent's explicit recognized vLLM argv max_num_seqs, not an invented
default. LLM must still be exactly 2; VLM capacity is reported if available,
never used to broaden the VLM idle threshold.

The additional conservative prerequisite is deliberately distinct from the
requested R5 load comparison: an absent/unlimited/unverified Client policy
cannot establish an enforced free client slot. It does NOT erase valid raw
load comparisons, but prevents r5_would_pass. This is a shadow-only design
choice to review with actual R5-C policy evidence; it does not modify policy.
Client inflight must be 0 under an enforced positive limit. A changed client
policy resets the verified R5 streak; inconsistent pre/post policy readings
are unverified. R4-equivalent and raw R5 load windows remain reportable.

## Output and R5-C integration boundary

- SHADOW_SAMPLE: normalized common metrics, policy and per-sample comparison.
- SHADOW_SUMMARY: counts of valid/invalid, complete GPU windows, individual
  load passes, R4-equivalent would-pass, R5 raw load windows and R5 would-pass
  including prerequisites. Partial summary on identity abort.
- SHADOW_OBSERVATION_COMPLETE: PASS means a complete seven-sample valid
  GPU observation window was obtained, NOT that either policy would pass.
- SHADOW_ONLY: NO_EXECUTION_PROOF_OR_PERMISSION. No proof file, marker creation,
  recheck authorization or inference code path exists.

The R5-C wrapper must preserve the R4-C-R1 outer lock, pinned operating Git,
images and settings, source/queue fingerprints, full Celery idle check,
registered Node/local systemd listener and origin verification, all
before/after production invariants and private temporary cleanup. Pass the
pinned R4 and V43 files and exact R3 readiness probe extracted privately.
Use python3 -B with the shadow CLI's required --r4, --legacy, --source,
--redis, --worker, --marker and --agent-origin arguments. No actual server
execution or wrapper creation is authorized by R5-B. No R4 proof is reused
or emitted. Timing of the complete joint sample (including extra policy
GETs) has not been verified live; hold on freshness violation, do not widen
8/10s limits or claim admission from individual API contract PASS.

Admission observation is not a lease, a guarantee of token budget or a
reservation of a GPU sequence. Later R5-D must implement and mock individual
pre-call load checks and preserve all R3 isolation/HTTP/call-budget/one-shot
controls before R5-E can be considered.

## Verification

    PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider scripts/test_v49e1r5_shadow.py

98 offline tests passed on Python 3.13.5 (0.58s); original R4 module
reconstructed byte-for-byte and its Git blob SHA verified before tests.
Mock clock/transport/HTTP only. CI adds the R5 focused regression on Python
3.12; existing R4 CI test and production files are unchanged. No server
observation, actual AI, operating change or Cursor use in R5-B.
