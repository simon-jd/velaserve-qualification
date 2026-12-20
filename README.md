# VelaServe Real-Backend Qualification — Bounded Streaming Lifecycle

Implemented two-phase SIGTERM draining for a bounded Go 1.26.8 streaming gateway on an 8-core CPU setup: SIGTERM atomically closes admission and fails readiness, new requests get 503 with Retry-After, admitted streams keep running through the 2-second grace period, and the remainder is cancelled with terminal callbacks and trace sync before exit. Validation used 40 real subprocess SIGTERMs across four scenarios with an independent terminal-state oracle, a 60-second open-arrival cell where 38 of 48 attempts met both TTFT ≤ 300 ms and TPOT ≤ 40 ms (0.633 requests/s, 79.17% attainment), and a separately retained historical single shared RTX4090 archive of 36 load cells, 1,728 attempts and ten backend faults.

The [archive verification benchmark](PERF_REPORT.md) measures the CPU cost of recomputing this evidence and joining all three sets of logs. It also includes report parity checks and the latest simulator regressions.

## Latest reported results

These results are the owner-confirmed test round from a separate cloud environment, recorded in the experience bank. Hardware, dataset, fault-injection, timing and denominator boundaries below belong to that round. This repository refresh runs local regression checks separately; it does not relabel them as a rerun of the reported experiment.

1. Closed new admission atomically on SIGTERM and failed readiness so new requests got 503 with Retry-After, let admitted streams run to the end of the 2-second grace period, then cancelled what remained and waited for terminal callbacks and trace sync before exit; cancellation causes distinguish user disconnect, deadline and shutdown instead of collapsing into context canceled.
2. Exercised four real-subprocess scenarios — no in-flight work, completion within grace, stuck beyond grace, and the client-disconnect/SIGTERM race — with ten real SIGTERMs each (40 total); in the candidate every admitted request reached exactly one terminal state and all 80 streams that could complete within grace did, while the immediate-cancel baseline aborted those same 80.
3. Built the terminal-state oracle from the simulated engine's own receive log joined with the client event sequence instead of the gateway's summarized completed field, kept client, gateway and engine request IDs connected, and retained every attempt.
4. Measured a 60-second open-arrival cell on the CPU setup: 48 attempts — 40 completed, 4 rejected, 4 timed out — with 38 meeting both TTFT ≤ 300 ms and TPOT ≤ 40 ms, giving SLO goodput 38/60 = 0.633 requests/s and 38/48 = 79.17% attainment over a window that runs from the first scheduled arrival to the last terminal state and includes drain; rejections and failures stay in the denominator, pre-failure token observations are kept, time uses a monotonic clock and failed requests are not zero-filled for TTFT.
5. Retained the historical single shared RTX4090 archive — Qwen2.5-0.5B FP16, 128 in/64 out, vLLM 0.28.0 V1/eager — as its own rounds: 36 load cells, 1,728 attempts (36 × 48) and ten backend faults; the 40 CPU lifecycle runs are not added to that GPU denominator.
6. Kept local HTTP termination and GPU resource evidence separate: closing the socket proves local HTTP termination, while GPU KV block release requires the engine's own request resource records, and no CPU simulated-engine result is presented as a real GPU fault outcome.

The complete reported result and limitation text is preserved in [the machine-readable result record](docs/experience-bank-results.json). Earlier checked-in measurements remain separate in [the previous README](README.previous.md) and the original evidence directories.

## Implementation and verification

Includes the existing graceful-drain implementation and subprocess lifecycle tests from the working tree.

| Reported bullet | Implementation | Executable checks |
|---|---|---|
| 1–3 | [internal/qualification/lifecycle.go](internal/qualification/lifecycle.go) | [internal/qualification/lifecycle_test.go](internal/qualification/lifecycle_test.go) |
| 2, 3 | [qualification/scripts/test_lifecycle.py](qualification/scripts/test_lifecycle.py) | [qualification/scripts/test_lifecycle.py](qualification/scripts/test_lifecycle.py) |
| 4–6 | [qualification](qualification) | [qualification/scripts/test_measure.py](qualification/scripts/test_measure.py) |

These links identify the corresponding contracts, not an assertion that the current local suite reruns every cloud benchmark size, timing cell or hardware configuration. See [local verification](docs/LOCAL_VERIFICATION.md) for the exact commands and outcomes from this refresh.

## Reproduce the checks

Run from the repository root using the pinned Python/Go version in the project configuration.

```bash
go test ./... -count=1
python3 qualification/scripts/test_lifecycle.py --output /tmp/qualgateway-lifecycle
```

Full experiment setup, service dependencies, archived artifacts and longer-running commands are retained in [the previous README](README.previous.md).

## Scope and interpretation

- The 240 + 240 figures are passing events in the ordinary and race suites, subtests included; they are not 480 independent test cases and must not be doubled.
- The current lifecycle work validates the CPU exit contract only, on an 8-core CPU with a controllable HTTP engine; real GPU resource observation is a separate, independently archived track, and this update adds no real GPU integration.
- The 60-second open-arrival cell and its 38/60 = 0.633 requests/s goodput and 38/48 = 79.17% attainment belong to the current CPU setup and that single cell, not to the historical GPU runs.
- Historical GPU evidence stays on its own denominator: one shared RTX4090, Qwen2.5-0.5B FP16, 128 in/64 out, vLLM 0.28.0 V1/eager, 36 load cells, 1,728 attempts and ten backend faults; the 40 CPU lifecycle runs must not be added to it.
- Graceful exit waits for terminal callbacks and trace sync, but SIGKILL and a stuck filesystem can interrupt the process; complete terminal-state records under arbitrary crashes are not promised.
- Readiness failure means only that local admission stopped; it is not a full backend health check, and gateway drain and engine health are different states.
- Closing the socket proves local HTTP termination, not GPU KV block release; GPU block release requires the engine's own request resource records, and the two tests are executed and archived separately so a CPU simulated engine never stands in for a real GPU fault result.
- Failures are not deleted from the denominator and token observations received before a failure are kept; TTFT covers only the actually observed subset and is never zero-filled.
