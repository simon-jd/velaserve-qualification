# Real GPU qualification report

Scope: one RTX 4090 shared with a desktop, Qwen2.5-0.5B-Instruct FP16, eager vLLM 0.28.0, one instance. This is synthetic qualification, not a production SLA or a throughput ceiling.

Verified 1,728 measured attempts across 36 cells; three repetitions of each pressure/cache condition. Independent client/gateway/engine joins passed. All ten final lifecycle fault cases passed. Earlier failed attempts remain in this directory.

The matrix measures source `72e350e`, retained in `measured-source/`. The later `34c01ec` change removes a competing response-header deadline timer; it passed 100 repeated CPU regressions and a separate complete GPU fault revalidation, retained under `v4-*` and `final-source/`. Performance numbers are not relabelled as measurements of the later binary.

![SLO goodput](slo-goodput.png)

| Mode | Pressure | Initial cache | Completion % | Rejection % | Mean SLO goodput /s | TTFT p95 ms | Mean TPOT p95 ms |
|---|---:|---|---:|---:|---:|---:|---:|
| closed | 1 | cold_start | 100.0 | 0.0 | 1.25 | 43.1 | 14.2 |
| closed | 1 | warm | 100.0 | 0.0 | 1.38 | 42.4 | 13.6 |
| closed | 4 | cold_start | 100.0 | 0.0 | 4.97 | 49.0 | 14.0 |
| closed | 4 | warm | 100.0 | 0.0 | 5.18 | 49.8 | 13.3 |
| closed | 16 | cold_start | 25.0 | 75.0 | 2.16 | 2050.8 | 16.0 |
| closed | 16 | warm | 25.0 | 75.0 | 1.65 | 1765.7 | 12.5 |
| open | 2 | cold_start | 100.0 | 0.0 | 1.90 | 64.1 | 15.0 |
| open | 2 | warm | 100.0 | 0.0 | 1.94 | 57.2 | 17.3 |
| open | 8 | cold_start | 83.3 | 16.7 | 2.22 | 1897.0 | 14.4 |
| open | 8 | warm | 85.4 | 14.6 | 1.13 | 1962.1 | 12.4 |
| open | 32 | cold_start | 38.2 | 61.8 | 1.14 | 1747.3 | 12.1 |
| open | 32 | warm | 36.1 | 63.9 | 1.08 | 1954.6 | 14.8 |

Each cell has 48 attempts. Its p99 is effectively a sample maximum; no strong tail guarantee is inferred. Closed-loop senders wait for replies; open-loop dispatch runs independently and its actual rate and scheduling lag are verified. Rejections and drain time remain in the denominator.

`cold_start` means the prefix cache was reset before the cell; it warms during the cell. `warm` means each of the four prompts was explicitly prefetched. Actual hit/query token deltas are retained per cell; cold_start must not be read as all requests being cache misses.

SSE semantic events can contain multiple tokens or be coalesced. Raw event intervals are client-observed; TPOT is a per-request mean estimate using actual server token usage, not per-token device timing. Aborted requests have no final API usage; engine records provide actual prompt/computed/output counts.

## Lifecycle and recovery

| Case | Gateway terminal | Engine terminal |
|---|---|---|
| v4-fault-normal-False | completed | FINISHED_LENGTH_CAPPED |
| v4-fault-normal-True | completed | FINISHED_LENGTH_CAPPED |
| v4-fault-before-2 | client_cancelled | FINISHED_ABORTED |
| v4-fault-before-5 | client_cancelled | FINISHED_ABORTED |
| v4-fault-before-10 | client_cancelled | FINISHED_ABORTED |
| v4-fault-cancel-event-4 | client_cancelled | FINISHED_ABORTED |
| v4-fault-cancel-event-31 | completed | FINISHED_LENGTH_CAPPED |
| v4-fault-slow-reader | slow_consumer | FINISHED_ABORTED |
| v4-fault-pause | deadline | FINISHED_ABORTED |
| v4-fault-kill | backend_protocol_error | process killed; fresh engine verified |

After SIGKILL, a new engine returned a complete response and free-block baseline in 31.34 seconds. No per-request release callback is possible after process death; the harness records the interrupted client and validates the fresh engine. Near-final closure legitimately raced normal model completion.

The source-checked observer confirms request removal and KV pool restoration after completion/cancellation, including pending asynchronous frees when present. It observes scheduler ownership, not tensor values; GPU cache-content equivalence belongs to project B.

## Regressions found

1. A socket write timeout also cancels Go's incoming request context. Classification initially reported user cancellation; a real zero-reader TCP regression now requires `slow_consumer`.
2. The expired generation deadline initially prevented the final SSE error from reaching the client. The gateway now permits a separate ≤250 ms terminal-notification grace after backend cancellation; the GPU pause test requires the actual deadline error event.
3. Fixed 2 ms cancellation could happen before the backend admitted the request. The before-token test now uses native keep-pause and waits for the actual backend ID; measured gateway and engine records prove its phase.

4. GitHub CI exposed a response-header timer racing the request context deadline, producing `backend_unavailable` instead of `deadline`. The redundant header timer was removed; 100 repeated cases passed without relaxing the assertion.

## Limits and reproduction

The GPU and CPUs were shared with other desktop/container work. Telemetry is retained; performance is descriptive for this environment. Read-only scheduler hooks and request logging are enabled and their overhead remains in measurements. The cache allocation can differ after a process restart; the measured matrix uses one observed engine lifetime.

Whole-GPU elapsed allocation seconds per good request is a conservative allocation proxy; it is not measured kernel time, attributable GPU energy, or a dollar cost. No live price conversion is made. Full generated content, token usage, input hashes, exact workload, source/model/image hashes and client/gateway/engine records are retained.

Run `python3 qualification/scripts/report.py --evidence qualification/results/qualification-v1 --verify-only` to rejoin and recompute the evidence. This does not rerun the hardware workload. See `qualification/RUNBOOK.md` for fresh execution. The original multi-replica VelaServe Z0 gate remains unrun.
