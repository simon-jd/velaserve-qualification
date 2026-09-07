# Evidence-backed resume statements

Use the claims below only with the scope in the linked report. This is a personal
engineering experiment, not production deployment or employment experience.

- Extended a Go inference gateway with bounded admission, streaming
  backpressure, cancellation propagation and deadline/error classification;
  qualified a pinned vLLM/Qwen deployment on an RTX 4090 using 1,728 measured
  requests and 10 GPU fault scenarios.
- Built an auditable client–gateway–engine trace join that verifies actual KV
  block reclamation, retains failed/rejected requests, and computes SLO goodput
  across open-loop load, fixed concurrency and cache conditioning; caught and
  fixed three lifecycle/error-reporting defects, including a CI-only timeout race.

中文表述：为 Go 推理网关实现有界准入、SSE 背压、取消传播和错误分类，
在 RTX 4090 上使用固定版本 vLLM 与 Qwen 模型完成 1,728 次请求及 10 类
故障场景验证；将客户端、网关与引擎 KV 释放记录按请求关联，保留拒绝与失败，
报告预先定义的 SLO 有效吞吐，并修复超时分类、错误事件丢失等问题。

Interview evidence: [report](results/qualification-v1/REPORT.md),
[actual gateway](../internal/qualification/gateway.go),
[regressions](../internal/qualification/gateway_test.go),
[real fault driver](scripts/faults.py), [evidence verifier](scripts/report.py).

Do not claim a production SLA, a general vLLM speedup, a completed multi-GPU
fan-out Z0, KV tensor-content correctness, exact per-token GPU timing, or dollar
cost reduction. The observed SLO and throughput are for a small synthetic set,
one model, one shared desktop GPU and explicit eager-mode configuration.
