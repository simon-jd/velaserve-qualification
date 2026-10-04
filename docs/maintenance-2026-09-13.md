# Gateway lifecycle maintenance — 2026-09-13

Implemented locally; no new GPU, Kubernetes, AWS, production, throughput or latency
improvement is claimed. The original qualification archive is unchanged. New source
and evidence are uncommitted/local_only and have no GitHub implementation permalink.

## Why this change

The existing gateway bounded request work and propagated cancellation but the command
used `log.Fatal(server.Serve(...))`: SIGTERM could terminate admitted SSE streams
without a controlled drain or terminal evidence. Generic task queues and model
monitoring already exist in the experience bank. Streaming shutdown is a complementary
backend/ML infrastructure problem within this project's actual scope.

The parent [market research](../../MAINTENANCE-2026-09-13.md) records official JD
sources, dates, role fit and upstream migration costs. Go 1.26.6 -> 1.26.8 aligns
module, lock, CI and Docker builder on the installed supported patch series. It
includes the intervening net/http patch and runtime/OS fixes; no API migration or
performance gain is claimed. Dependencies remain unchanged. vLLM and Router stay
pinned because runner defaults, connectors and paired engine/sidecar upgrades require
fresh qualification, not a lockfile-only replacement.

## Contract and operating instructions

- `GET /livez`: process HTTP handler is alive. `GET /readyz`: local admission is open.
  Readiness does not probe the model, promise available slots or establish engine health.
- On SIGTERM/SIGINT, an atomic transition under the admission mutex disables readiness
  and closes admission. New requests, including keep-alive traffic, get 503 plus
  `Retry-After: 1`; ordinary capacity rejection remains 429.
- Already admitted active and queued requests keep their original total deadline.
  `-drain-timeout` (default 15s) is the grace budget; admission is bounded, not FIFO.
- At grace expiry, cancel outbound requests with an explicit shutdown cause. Queued
  work does not start a new backend request. Interrupt stalled inbound body reads
  with a read deadline and wait for that callback before returning the handler.
- `-cleanup-timeout` (default 2s) is shared by forced handler completion and HTTP
  shutdown. If cleanup cannot finish, close connections and return nonzero. An SSE
  already committed retains HTTP 200 but emits a shutdown error without fabricated
  `[DONE]`; the terminal JSONL record identifies failure.
- Wait for admitted terminal callbacks before considering drain complete. After HTTP
  shutdown, synchronize the append-only trace before closing it. Trace failures stop
  admission and cause a nonzero exit. An uninterruptible filesystem write can exceed
  the process's cleanup expectations; no power-loss or production durability guarantee.
- The listener remains available during grace so late traffic can receive explicit
  rejections and monitors can observe draining. The HTTP server shuts down afterward.

Example (trace parent must exist):

```sh
go build -o bin/qualgateway ./cmd/qualgateway
bin/qualgateway -backend http://127.0.0.1:18200 -trace /tmp/gateway.jsonl \
  -drain-timeout 15s -cleanup-timeout 2s
# From another shell, signal that exact process with SIGTERM.
```

For a future Kubernetes deployment, route readiness to `/readyz`, liveness to
`/livez`, and allow a termination budget greater than drain + cleanup + any preStop
and routing-propagation time. No Kubernetes manifest or rollout is verified here.
The gateway binds loopback by default; its diagnostics do not supply authentication.

## Observability

`/metrics` exposes seven families in a registry owned by each gateway:
`qualgateway_active`, `qualgateway_queued`, `qualgateway_draining`,
`qualgateway_requests_total{terminal}`, `qualgateway_request_duration_seconds`,
`qualgateway_queue_duration_seconds`, and `qualgateway_ttft_seconds`.
The terminal label is assigned only by bounded internal classifications. Request
IDs, model names, prompts, backend URLs and arbitrary error messages are not labels.
TTFT is observed only after an actual semantic event, including failed streams.
Queue histograms include admitted cancellations. The queued gauge includes the
short final-record interval after a worker releases; individual gauges are snapshots,
not one atomic multi-metric scrape. JSONL remains the per-request reconciliation source.

## Verification

Commands and exact results are in [verification.json](evidence/lifecycle-2026-09-13/verification.json).
The ordinary and race suites each pass 240 test events (including subtests), with
one optional Kind integration test skipped. Ten focused repetitions pass 60 events.
`go vet`, property tests repeated 20 times, schema checks and the two measurement
contract tests pass. Four real gateway process cases pass: graceful active/queued
completion, forced cancellation before output, forced cancellation after partial
output, and stalled request-body upload. Those use real local HTTP and SIGTERM but
simulated engines. They prove neither GPU block release nor production rollout safety.

The first process run exposed a shutdown/deadline misclassification: setting a read
deadline makes net/http cancel its incoming context. The correction uses cancellation
causes so that this induced cancellation is not recorded as a user disconnect.
Failed process and race-run evidence is retained alongside final passing evidence.

The process harness uses 1s grace and 2s cleanup, a 10s request deadline, active=1,
queued=1, and explicit backend/queue barriers. Recorded shutdown durations are
observations for these fixtures, not a before/after performance benchmark. It rejects
extra backend attempts, missing terminal records, fabricated DONE and missing socket
cancellation. Rerun to a new output directory:

```sh
python3 qualification/scripts/test_lifecycle.py --output /tmp/qualgateway-lifecycle-new
```

This host's `/tmp` user quota was exhausted; local checks used the portfolio's
`.refresh-work/tmp` via `TMPDIR`. The initial sandbox startup and Go temp failures
were environment failures; no shared files were deleted. Hosted CI, Docker image
build, vulnerability scan, actual backend integration, Kind and cloud runs were not
executed in this maintenance update. CI now includes the process harness on future runs.
