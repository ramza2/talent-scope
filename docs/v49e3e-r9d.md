# V49-E3E-R9D — opt-in ModelOps MM-TOK-06 integration

Base: TalentScope #191 squash `b49bdfef9ee99da22cb8aafa90bde6301ed24a87`.
ModelOps #154 operating transition R5H-SIMPLE-R12-R1 and 2026-12-31
read-only consumer report are reused; ModelOps source reviewed at
`a42f54e5965c4462ae8d26b9e50291cacc6dcf0f`. Existing 112 local and 19
R9C integration PASS, all historical HOLD/consumed markers are retained
(no server access or replay). VLM 16K context, served model, Deployment
and Route metadata were reported verified. MM capability HTTP 200 is
not measurement verification: `MM_OBSERVATION_STALE_OR_UNVERIFIED`,
`measurement_status=HOLD`, and the reviewed source's trusted registry
is empty. No real measurement or generation is authorized.

## Narrow consumer adapter

- Reuse existing Gateway URL/auth/client-key helpers. The only measurement
  endpoints are GET `/v1/models/qwen25-vl/multimodal-capabilities?max_observation_age_seconds=10`
  and explicit POST `/v1/token-count/multimodal`. No default client, endpoint
  fallback, redirects, direct tokenize, or automatic retry.
- Explicit isolated `ModelOpsMultimodalSession.transcribe_image(trace, provider, ...)`
  replaces the VLM trace wrapper only in a separately approved runner.
  The same exact image/prompt builder supplies both measurement and Chat.
  The existing trace latches measurement failure before Chat and prevents
  later phases. Normal production provider/LLM/embedding paths are unchanged.
- Caller supplies the already-authorized HTTP client (no retry, controlled
  transport), independent **cache-only** current runtime evidence, and the
  existing E3D guarded_dispatch. The `VerifiedRuntimeBinding` is a trust
  boundary: it must be independently proved, including exact render identity,
  approved contract and runtime generation (PID/start/restart/artifacts);
  it must never be synthesized from the Gateway response itself. This PR
  neither obtains/registers real trust proofs nor changes any marker.
- Both capability and measurement must match independent alias, Route,
  Deployment, routing version, context, CID, generation, identity and
  contract. Reject HOLD, malformed/duplicate JSON, old/future timestamps,
  digest/receipt mismatch, HTTP error and any implied generation authority.
  Compute both canonical UTF-8 request and ASCII rendering hashes; preserve
  original observation time when converting to monotonic time. A fresh
  metadata sample cannot renew the older measurement. The separate output
  cap and breakdown are unknown (null in the v1 profile).
- Cache one validated receipt before R9B prepare; the existing R9B reader
  rechecks only local evidence immediately after E3D GO. No I/O during
  that recheck; same-CID generation drift and client-key drift fail closed.
  Never consider a count receipt a route lease or admission grant. Preserve
  300s total Guard, 7 observations, >=60s precall, age <=10s, five VLM attempts,
  output reserve, exact prompt usage/finish-reason checks. One measurement
  per unique payload, at most five per session, no extra count after failure.
  The default 1MiB request bound is checked without image resizing or splitting.

## Validation and scope

38 focused synthetic tests (MockTransport for all HTTP; socket denial)
including the real E3D Child's synthetic authenticated pipe exchange.
Existing R9B 58-test subset rerun because the provider payload helper
and budget diagnostic list/read-only closed property changed; other
historical tests are reused, not counted again. The exact adapter count
request and two fingerprints were also verified locally against ModelOps
pure request validation from the reviewed revision (PNG fixture only).
No server/GPU/DB/AI/Token Count POST traffic, operating change, model restart,
image rebuild, approval issuance/consumption, or production activation.

Remaining: actual independently verified MM rendering/usage parity and
trusted contract registration, 10s observation proof, then isolated runner
wiring and acceptance against a separately authorized live path. Existing
R9A-R2 baseline HOLD and R9C measurement HOLD remain historical. No test
or synthetic fixture changes the real HOLD or authorizes R10.
