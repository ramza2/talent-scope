# V49 E3D isolated analysis adapter (development only)

The E2 wrapper and its private document identifiers stay outside git. The
integration point is the original runner.py heredoc, checked byte-for-byte
including the trailing LF. The unchanged E2 wrapper alone does not enable E3D.
Never persist a rendered runner or send control frames to tee.

1. Under the existing exclusive E2 lock, independently verify deployed sources,
   service and route identity, the exact Client key hash from the applied policy
   receipt, and all existing R3/E2 evidence. Preserve the original early guard,
   workload checks, R4 final checks, object hashes, isolation and cleanup.
2. In the same host supervisor, construct one Run(receipt_key_sha256). Feed
   run.render(original_runner_bytes) to the existing private tmpfs bootstrap
   in place of runner.py. Preserve prepare mode. Use neither a bind mount nor
   a Docker socket inside the runner. The fresh random secret lives only in
   the supervisor and the private rendered runner. Treat both as trusted.
3. Only in a separately authorized execution after the existing exclusive
   marker creation and sync, call run.bind(fast, r5, r4, io, source,
   preflight_identity, worker_key, consumed_sha). Never derive identity
   or consumed_sha from the first incoming chat. No live approval here.
4. The external E2 supervisor must enforce the original launch freshness,
   one docker exec with stdin open, no TTY, same monotonic clock namespace,
   1800s external timeout, separate stderr and unconditional cleanup.
   Route binary stdout/stdin to run.serve(observer, stdout, stdin, evidence).
   The evidence callback writes only normal E2 lines, failing on short writes.
   Preserve separate host guard observations. Hold on any exception, failed
   runner exit, incomplete receipt, stderr, or quality/cleanup failure. No
   relaunch or marker reset. There is no launch command in this change.

Authenticated, serial ASK / GO / DONE / ACK frames carry alias, digest,
deadline or status. No raw messages or Client keys. The synchronous E2
HttpGate keeps its allowlist, duplicate and budget checks. One E3B session
spans both aliases. Revalidate request and deadline in the child. A busy
client, stale sample or racing 429 cannot trigger a second send. Grants
reserve no GPU capacity. Auxiliary E2 capabilities and token counts keep
their original gates. Historical R3 observations cannot authorize dispatch.

Offline: from scripts run python3 -B -m unittest test_v49e3d_isolated_gate.
Real Docker pipe behavior, cross-process timing and actual analysis remain
unverified. No deployment, model action, policy mutation or inference.
