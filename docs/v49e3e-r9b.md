# V49-E3E-R9B — isolated VLM budget and completion contract

## Evidence (historical, not authorization)

Base: TalentScope PR190 merge `00f70a458bfebf33f797191fb132f7311897b21d`.
PR188 CORE planning, PR189 shared admission/recovery, and ModelOps PR145
remain the baseline. Retain all PASS/HOLD and E1/R4/R8 consumed marker
receipts; no server evidence was replayed in development.

- R5-R1 historical page 2: 1,886 prompt + 2,210 completion = 4,096,
  finish `length`. This is a lower bound on required output, not a
  measurement of the missing text. R8-R1 HOLD and R9A/R9A-R1 receipts remain
  historical. R9A-R1 29 local PASS is reused, not counted as R9B tests.
- ModelOps CTX-02-R1 reports 16,384 context, max_num_seqs=1, GPU memory
  utilization .65, BGE-M3 preserved. R9A-R2 `e3e.r9a.r2.1s3hd8ml`
  observed pinned VLM argv and Gateway context 16,384. Its direct model
  metadata, desired fields, digest/rollback and old aggregate bridge
  were unverified. R9A-R2 remains HOLD, not an accepted new baseline.
- Preview geometry only: page 2, 120 DPI, 993x1404, no detected table bands,
  image crosses midpoint. Selected candidates 2–6 already need five calls;
  splitting page 2 into two would require >=6. No extra generation,
  downscaling, image resolution or source/coverage relaxation is permitted.
- ModelOps `gateway/app/policy/token_count.py` at blob
  `bb96c5b5da0c1317193937c675dc38fdafa945d4` rejects image_url and other
  multimodal parts on /v1/token-count. No text-only count, guessed image
  tokens, direct model tokenize call or previous usage is substituted for
  an exact multimodal rendering measurement.

## New opt-in contract

`IsolatedTrace(..., vlm_budget=VLMBudgetSession(...))` is explicit and
per-replay. Only test environment with embedding disabled and canonical
ModelOps Gateway origin, target qwen25-vl. Normal providers, R2/R6 isolated
legacy trace, CORE and project requests remain unchanged. This PR does not
activate a live runner.

The trusted runner must supply fresh, joined Gateway and direct current
runtime capability receipts (same alias, deployment, route, routing version,
context, optional output cap and exact runtime container generation); and a
trusted exact multimodal render measurement bound to the SAME canonical
model/messages/temperature fingerprint and runtime generation. The source
labels on typed receipts are interface assertions, not cryptographic proof
of origin: the caller must verify provenance outside this module. The
reader is an in-process cache-only function accepting a digest, not image
or text; no new metering HTTP endpoint is assumed. Timestamp uses the
original observation, mapped to the runner's monotonic clock, not the
time of retrieval. All receipts must be <=10s old, including at send.

Budget policy (conservative engineering choice, synthetic validation only):

- reserve safety = max(256, ceil(context/10))
- minimum desired output = max(2048, ceil(context/2), exact prompt count)
- explicit max_tokens = min(context - prompt - safety, separately verified
  output cap if present). If insufficient, HOLD; do not reduce resolution,
  trim inputs, split automatically, or drop other pages.
- Example at 16K with historical 1,886 input (hypothesis, not measured on
  current runtime): safety 1,639, minimum output 8,192, available 12,859.
  With 4K the available 1,800 is insufficient. Actual output demand,
  current exact image tokens and semantic source coverage remain unverified.
- Optional batch review rejects proposed >5 total calls before generation,
  including an explicit split candidate; per-call attempt cap, duplicate
  request denial and one-shot latch apply to every VLM provider invocation,
  including existing table/crop paths. No new rendering/splitting behavior.
- Request fingerprints cover exact data URL, system/user prompt and model;
  max_tokens is separately bound at dispatch. Any drift fails closed.

Existing E3D `Child.send` has an optional budgeted handoff that passes the
**original** monotonic grant deadline to the checked send callback. It does
not alter the previous guard, counters, client policy, observation, marker,
or deadline. The new local receipt read/recheck must fit inside the same
grant, including the check immediately before send. Guard maximum 300s,
7 consecutive observations and >=60s remaining before live phase remain
requirements of the existing supervisor; no new waiting/retry budget.
The R9B guarded_dispatch interface must be supplied by the separately
approved runner and use the single existing E3D guard, not a second layer
around a transport that already invokes Child.send. Missing measurement or
guard adapter is terminal HOLD. R9B's callback does not grant permission
to dispatch; the outer marker/protection and original HttpGate still apply.
The current R8 supervisor is **not** modified or authorized by this PR.
The new adapter must be integrated into a hash-pinned runner and exercised
with the existing exact transport/method/alias/client/request checks in
synthetic acceptance before considering any real generation.

Completion checks: one choice, assistant nonempty text, stop only, no
tool/function/refusal, exact measured prompt count, positive completion
<= requested max_tokens, total arithmetic and context+safety bounds.
HTTP 200 or nonempty text alone cannot prove completion. Length, missing
usage, 429, mismatched prompt, route or generation, stale receipt, absent
guard, or budget shortage latch the first failure and prevent further
provider calls (including CORE/projects via the existing trace).
Only fixed codes and bounded numeric diagnostics; no prompt/image,
response, receipt digest, identity or secret in R9B diagnostics.

## Focused tests

- `backend/tests/test_v49e3e_r9b.py`: 58 synthetic tests; MockTransport
  and socket connection denial. Includes actual E3D Child synthetic
  HMAC grant/expiry handoff, no real Node Agent/Gateway/AI.
- Existing R2 + R6: 45 tests PASS using pinned source; existing E3D
  Child suite: 9 PASS. Total 112 local tests (not including historical
  receipts). CI existing `test_v49e3e_r*.py` discovery includes R9B.
- No new dependency, change to rendering/CORE/client policy/marker,
  production deployment, ModelOps configuration or model restarts.

## Remaining gates

R9C read-only/synthetic acceptance still needs the model metadata/baseline
reconciliation and a verified exact multimodal measurement source,
including post-guard fresh receipt and actual Docker pipe binding. Until
then no real generation, new marker, reissue or replay. Semantic
transcription, certification/education/project quality and max length
runtime performance are not proven by the synthetic results.
