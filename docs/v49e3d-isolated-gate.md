# V49 E3D-R1 isolated analysis integration

The private E2 PuTTY wrapper stays outside git. For a future, separately
authorized run, v49e3d_e2.integrate(original_bytes) composes the entire
hash-pinned wrapper in memory. It has no execution CLI. Do not run the old
E2 script separately. Never commit a composed wrapper or an exported payload.

## Invariants

* The wrapper retains the original exclusive lock, early gateway gate, document
  hashes, schema isolation, workload and operational checks, dual R4 observation,
  final R4 recheck, exclusive approval consumption, launch freshness, quality
  receipts and cleanup. An early busy R4 gate can still stop a shared run.
* Before export, require the pinned R3-R1 log, exit receipts and R2-R2 policy
  history. The observed spare slot is historical only. Before final safety,
  compare the R4 proof and local node pin to the fast identity, both GPU
  mappings, route instances, Client key and current enforced limit of one.
* E2 prepare stays HTTP-disabled. Only after consumption, recheck the private
  marker against its SHA and evidence directory. Consume the temporary host
  runner copy once. Send the authenticated adapter and original runner as one
  length/hash-framed packet to a single docker exec -i over stdin. No TTY,
  bind mount, Docker socket, extra credential, or secret command argument.
  The host and child require the same monotonic clock domain.
* E2 HttpGate validates every request. One E3B session for LLM and VLM
  enforces 45 s per call, 300 s cumulative wait and 10 s freshness.
  ASK / GO / DONE / ACK use an ephemeral HMAC key. Never tee control frames.
  No grant reserves capacity. Duplicate, 429, stale, corrupt, partial, timeout
  or nonzero exit stops the run. No fallback or automatic retry.
* The outer 1800 s timeout, supervisor timer and child alarm are independent.
  Host failure closes pipes and reaps the local child process. E2 cleanup
  remains responsible for its private containers. Require zero stderr, both
  pipeline statuses, supervisor completion and the original quality PASS.

## Synthetic verification

Run python3 -B -m unittest discover -s scripts -p 'test_v49e3d*.py'.
The Docker case requires E3D_FIXTURE_ID pointing to a disposable container
created by the dedicated CI job. It tests real docker exec pipes with the
exact E2 HttpGate class and a fake httpx module. No database, document,
real Client, approval file or external network is used in the fixture.
CI uses a prebuilt Python image on a hosted runner. This is not an
Openlink-GPU deployment or approval to run a live analysis.
