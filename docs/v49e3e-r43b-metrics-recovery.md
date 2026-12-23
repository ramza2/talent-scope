# V49-E3E-R4-R3B: classified read-only Metrics recovery

## Evidence and scope

Companion draft: ramza2/ai-modelops#145.
Development base: TalentScope PR188 merge `c43e7c33eb2b12b33ba5c95d5c0cf1262332c3de`.
The companion ModelOps development base is
`1bda771a6830f130325fbda1652d2072653abd46` (not the deployed
`7e426babf9a0a280387fee71c9039cd82195d42b`).
The retained receipts from R3-R2 (69 PASS), R4-R2 (34 offline PASS) and
R3A-R1 (25 PASS) are evidence, not execution authority. No server evidence
was rerun or modified for this development.

| Prior step | Retained result |
|---|---|
| E3E | HOLD, 5 VLM + 3 CORE HTTP 200, no project call; initial provider exception unverified, original execution consumed |
| R3-R2 | Synthetic acceptance PASS (69), isolated loader verified |
| R4 | HOLD at initial full LLM capacity, no R4 execution |
| R4-R1 | HOLD at final busy recheck, no R4 execution |
| R4-R2 | HOLD at 7th paired observation, 6 completed, cumulative 89.775s, no R4 execution |
| R3 / R3A | Historical cause unconfirmed; R3A stopped on absent local Git object |
| R3A-R1 | Diagnostic PASS; 502→200 in 17.001s / 18.241s, no daemon warning/error, alias binding unverified; root cause unconfirmed |

None of the historical 502s can be reclassified: the original exception
type and deployment-to-alias binding were not retained. The temporal recovery
does not establish a cause, parallelism causality or permission to admit.

## Opt-in contract (FINAL only)

`scripts/v49e3e_r43b_recovery.py` composes the existing Fast/R5 and R4
readers, `TargetObserver`, shared validation, and R4-R2 continuous-final
window algorithm. It does not modify the original pinned R4/R5/E3B guards,
early admission, dispatch guard or runner. The companion Node Agent supplies
a sanitized HTTP 502 `DOCKER_ERROR` envelope with exact details:
schema RUNTIME_DOCKER_READ_V1, phase BEFORE or AFTER, operation VERSION or
LIST, kind READ_TIMEOUT, exception_type ReadTimeout, recoverable true.
All other codes/shapes, including old 502 without details, remain fatal.
A 200 response cannot supply the error marker. The local origin, IP,
method, endpoint and credentials stay bound by the existing R5 reader.

| Condition | Action |
|---|---|
| Both reads succeed | Existing capacity, Client limit, identity, freshness, workload and unbound checks; 7 consecutive valid pairs |
| Exact classified 502 and no other fatal condition | Discard both reads, validate identity/Client/workload again, invalidate entire streak, wait up to existing 5s interval; one recovery for entire final stage |
| Both reads classified 502 | One failed paired observation; same single recovery budget |
| Peer fatal, unknown/legacy 502, connection/permission/normalization error, stale or partial metrics, policy/identity drift | Immediate HOLD, never refresh as classified timeout |
| Second classified failure | HOLD METRICS_RECOVERY_EXHAUSTED |
| Busy final recheck | Existing R4-R2 refresh behavior; require a new complete 7-pair window |
| Failure of final-safety callback, marker drift, timeout, expired proof, inadequate reserve | HOLD, no recovery of these operations |

Pre/post policy for a failed read must still be READY with exact policy
fields (1, null, null, null). Completed peer observations are validated
even on a failed pair. Per-alias sample high-water marks are retained.
The replacement window and repeated final safety check must succeed under
the original 240s preflight ceiling (early up to 180s), 300s cumulative
Guard budget and minimum 60s reserved for pre-call checks. Setup, reads,
sleep, the failed reads and repeated safety checks are charged to the
same monotonic deadline. Final recheck is at most 30s, window expiry is
60s, direct freshness is 10s, and handoff is under 5s. No additional
inference, automatic AI retry, marker write or alternate authority exists.

## Future integration gates (not activated by this PR)

The external R4-R2 live wrapper is not a repository entry point. A future
separately authorized successor must retain its original pinned receipt
verification, source hashes, node/host fingerprint, original R4 marker path
and absent-mode check, final-safety callback and quality/cleanup checks.
After independently reviewing and accepting the companion ModelOps API
contract, use its verified early receipt identity/key/high-water marks to
construct one RecoveryObserver per alias with the verified transport.
Capture stage start before setup; use run_final and verify_candidate_fresh,
and carry the candidate's spent time (including any subsequent handoff time)
to the existing per-call guard. Do not substitute a callback that skips
the original final safety checks. No live wrapper, approval mechanism,
deployment or settings change is included here. Existing deployed agents
without the new exact contract continue to fail closed.

## Local tests

Synthetic HTTP, fake clock/command transport, real pinned observer modules
and state machine; no production contact. New targeted tests run in the
existing focused Analysis CI workflow. Local result: 35 new cases PASS;
combined existing E3B/E3D + new suite 116 cases (115 PASS, 1 existing skip).
The separately configured R4/R5 pytest suites require pytest (not installed
in this development sandbox) and remain CI verification items. Previous R4/early/per-call entry
points are not altered. Companion Node Agent tests exercise real adapter
and service with mocked Docker SDK/metrics response (not a real daemon).
