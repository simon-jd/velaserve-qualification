# VelaServe Real-Backend Qualification

A Go streaming gateway and experiment suite that asks whether an actual vLLM
request terminates, releases its KV blocks, and meets a predefined latency SLO
under load and faults. This project extends the user's existing VelaServe source
at `07ecd335afb61f4c711b143b672f9ec7aeaed9eb`, reusing its SSE parser and preserving
its tests and history. The original fan-out Z0 study is a separate, still-unrun
experiment; see [the source README](docs/velaserve-source-readme.md).

**Local v1 qualification passed on a real RTX 4090.**
The [sealed report](qualification/results/qualification-v1/REPORT.md) contains
36 load cells / 1,728 attempts (1,286 completed, 442 rejected, 996 within the
frozen SLO), ten final GPU fault cases, full Go race tests, source/model/image
hashes, and independent client–gateway–engine joins. The verifier also rejected
a deliberately removed request. B–D have separate local v1 evidence; E remains CPU preparation only. See the portfolio README for their distinct boundaries.

The matrix is bound to measured commit `72e350e`; the subsequent deadline-race
fix has a separate complete GPU fault rerun. Read the version distinction and
shared-desktop limitations in the report before quoting performance numbers.

The September 13 maintenance update adds SIGTERM/SIGINT draining, `/readyz`,
`/livez`, isolated Prometheus metrics and cancellation-cause preservation.
Four real-process tests use simulated HTTP engines; this update has **not** rerun
GPU inference. Historical performance remains bound to the older measured sources.
See [maintenance evidence and runbook](docs/maintenance-2026-09-13.md).

The new code lives in `internal/qualification`, `cmd/qualgateway`, and
`qualification/`. The narrow v1 API is `/v1/chat/completions`, one text sequence,
one fixed model, explicit `max_tokens` in 1–2048, streamed or nonstreamed.

- At most four active backend requests and eight queued requests. Excess
  admission returns 429. Queue waiting is bounded but is not strict FIFO.
- Ten-second generation deadline includes queueing; terminal error notification has a separate bounded 250 ms grace. There is exactly one backend
  attempt, with no retry. Partial output errors produce an SSE error without DONE.
- Request bodies are capped at 256 KiB, events at 64 KiB, response streams at
  8 MiB, and accepted TCP send buffers request a 16 KiB OS limit. The OS can
  adjust socket buffer sizes. Downstream write/flush has a 250 ms deadline.
- Client disconnect cancels the outbound HTTP context. Actual engine `_free_blocks`
  and deferred-free draining are observed by source-hash-checked wrappers.
  Wrappers do not change scheduling, but their overhead remains in timings.
- JSONL joins client, gateway and engine records by request ID. Unknown usage
  on aborted requests must not be interpreted as zero generated tokens.

```bash
go test -race -timeout 120s ./...
python3 qualification/scripts/test_lifecycle.py --output "${TMPDIR:-/tmp}/qualgateway-lifecycle-new"
python3 -m unittest discover -s qualification/scripts -v
go build -o bin/qualgateway ./cmd/qualgateway
```

GPU experiments use vLLM 0.28.0, an immutable image digest, Qwen2.5-0.5B-Instruct
revision `7ae557604adf67be50417f59c2c2f167def9a775`, FP16, eager execution, TP=1,
a 4096-token context and 25% GPU memory allocation. They are a qualification of
this configuration, not an optimized throughput ceiling. All traffic is synthetic
and checked in. No API key or customer data is needed.

The frozen workload [matrix](qualification/workloads/matrix-v1.json) specifies
TTFT ≤250 ms, estimated mean TPOT ≤30 ms and end-to-end ≤10 s, before looking at
matrix results. Reports must keep failures, count drain time in goodput, distinguish
actual sent rate from requested rate, and report prefix-hit token counters. An SSE
content event can contain multiple tokens: event intervals are not called exact
inter-token latency. TPOT uses server-reported token counts and is an estimate.

[Acceptance and limitations](qualification/ACCEPTANCE.md) ·
[Runtime evidence](qualification/results/) · [Original MIT license](LICENSE)
