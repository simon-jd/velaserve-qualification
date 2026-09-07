# Acceptance ledger

Completion requires evidence for each row; checkboxes alone are not evidence.

| Requirement | Implementation / authoritative evidence | State |
|---|---|---|
| Reuse existing Go VelaServe | Git ancestry, existing `internal/openai` parser; original tests | Implemented |
| Pinned real model/backend | Image digest, model revision and startup log; actual CUDA FLASH_ATTN path | Observed; final provenance pending |
| Stream/nonstream protocol, split SSE and errors | Go TCP tests, real response JSONL | Initial tests pass |
| Before-first, mid-stream, final-boundary cancellation | Client/gateway/engine ID joins; FINISHED_ABORTED or documented completion race | GPU suite in progress |
| Engine cancellation / actual resource return | Source-pinned `_free_blocks` observer; empty live requests/deferred frees; free blocks = usable blocks | Normal completions observed; full suite pending |
| Slow reader / bounded buffering | Real TCP zero-reader test catches write timeout, backend cancellation; GPU test | CPU transport regression passes; GPU pending |
| Queue, burst, mixed lengths, deadlines, no replay | Capacity test, load matrix and interrupted stream tests | CPU tests pass; matrix pending |
| Backend pause and restart recovery | Scoped container kill/pause test with error and recovery trace | Pending |
| Open-loop and closed-loop workloads | `measure.py`, all attempts retained, independent dispatcher, lag and actual arrival rate | Implemented, pending execution |
| SLO goodput and distributions | Fixed matrix, raw JSONL, p50/p95/p99 TTFT/TPOT/E2E, failure fractions | Pending |
| Cache state / input-output token accounting | Reset then warm conditioning; before/after actual cache metrics, usage records | Pending |
| Resource/cost reporting | GPU telemetry and whole-GPU allocation seconds/good request, no dollar conversion | Pending |
| Reproducibility and resume statements | Instructions, locked dependencies, verifiable checksums, measured report | Pending |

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
