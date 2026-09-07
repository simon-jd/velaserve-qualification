# Acceptance ledger

Local v1 acceptance is supported by the sealed `results/qualification-v1/` bundle. The original multi-replica Z0 and projects B–E remain separate.

| Requirement | Implementation / authoritative evidence | State |
|---|---|---|
| Reuse existing Go VelaServe | Git ancestry, existing `internal/openai` parser; original tests | Implemented and executed |
| Pinned real model/backend | Image digest, model revision and startup log; actual CUDA FLASH_ATTN path | `provenance-matrix.json`, `runtime-end.json`, source/model hashes and actual GPU logs verified |
| Stream/nonstream protocol, split SSE and errors | Go TCP tests, real response JSONL | CPU tests and final v4 GPU normal calls pass |
| Before-first, mid-stream, final-boundary cancellation | Client/gateway/engine ID joins; FINISHED_ABORTED or documented completion race | v4 before/mid/near-final records verified |
| Engine cancellation / actual resource return | Source-pinned `_free_blocks` observer; empty live requests/deferred frees; free blocks = usable blocks | v4 request/engine joins and idle block baselines verified |
| Slow reader / bounded buffering | Real TCP zero-reader test catches write timeout, backend cancellation; GPU test | CPU zero-reader regression and v4 GPU slow reader pass |
| Queue, burst, mixed lengths, deadlines, no replay | Capacity test, load matrix and interrupted stream tests | 36-cell matrix plus CPU lifecycle tests pass |
| Backend pause and restart recovery | Scoped container kill/pause test with error and recovery trace | Passed; see raw evidence and report |
| Open-loop and closed-loop workloads | `measure.py`, all attempts retained, independent dispatcher, lag and actual arrival rate | Executed: all 1,728 measured attempts retained |
| SLO goodput and distributions | Fixed matrix, raw JSONL, p50/p95/p99 TTFT/TPOT/E2E, failure fractions | Passed; see raw evidence and report |
| Cache state / input-output token accounting | Reset then warm conditioning; before/after actual cache metrics, usage records | Passed; see raw evidence and report |
| Resource/cost reporting | GPU telemetry and whole-GPU allocation seconds/good request, no dollar conversion | Passed; see raw evidence and report |
| Reproducibility and resume statements | Instructions, locked dependencies, verifiable checksums, measured report | Passed; see raw evidence and report |

The original VelaServe fan-out/preregistered Z0 study requires six-to-eight real
replicas and is not satisfied by this single-GPU qualification. None of its prior
simulation results are reclassified here. Terraform/AWS assets are inherited
reference material and are not applied by these experiments.

Known observations: the v0.28.0 API server logs cancellation but the exported
`request_success_total{finished_reason="abort"}` counter stayed at zero in an
initial cancellation test. The engine observer supplies stronger evidence; this
is an observed instrumentation limitation, not an upstream root-cause claim.
The cache reset endpoint is registered only with `VLLM_SERVER_DEV_MODE=1` in this
image; it is enabled exclusively on the local, task-owned instance.

Sources: [vLLM source](https://github.com/vllm-project/vllm),
[Qwen model card](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct),
[VelaServe source](https://github.com/JDinSeattle/velaserve/tree/07ecd335afb61f4c711b143b672f9ec7aeaed9eb).
Installed source hashes, rather than an unpinned documentation page, govern
observer compatibility. The observer exits on a mismatched scheduler source.
