# Reproduce the qualification

Requirements: Linux, Docker with NVIDIA CDI (`nvidia.com/gpu=0`), one supported
GPU with room for a 0.5B FP16 model and KV cache, Go from `go.mod`, Python 3.10+
for the stdlib experiment scripts. Charts use the exact versions in
`qualification/report-requirements.txt`. The reference host is a 24 GB RTX 4090.

Run from the repository root. All services bind to 127.0.0.1. Ports 18200 and
18201 and the container name `inference-a-vllm` must be unused. The backend helper
fails if the container already exists; it does not replace other services.

```bash
go vet ./...
go test -race -count=1 -timeout 120s ./...
python3 -m unittest discover -s qualification/scripts -v
mkdir -p bin
go build -o bin/qualgateway ./cmd/qualgateway
python3 qualification/scripts/backend.py \
  --evidence qualification/results/fresh-run \
  --hf-cache .cache/huggingface
```

The model is public and its exact revision is downloaded when missing. To reuse
an existing Hugging Face cache, pass the directory containing `hub/`. The image
is addressed by digest. It starts with prefix caching, eager FP16 execution and
the source-checked read-only scheduler observer. Developer endpoints are enabled
only to reset cache and pause the task-owned local engine.

In a second terminal, run the gateway:

```bash
./bin/qualgateway -trace qualification/results/fresh-run/gateway.jsonl
```

Then run the fault suite **before** collecting matrix identity, because it kills
and restarts the engine. It checks the container's ownership label before faults.
Do not run another load generator at the same time.

```bash
python3 qualification/scripts/faults.py \
  --evidence qualification/results/fresh-run --run-tag v3 \
  > qualification/results/fresh-run/fault-run.log 2>&1
python3 qualification/scripts/capture.py start \
  --evidence qualification/results/fresh-run --hf-cache .cache/huggingface
python3 qualification/scripts/measure.py \
  --output qualification/results/fresh-run/matrix \
  > qualification/results/fresh-run/matrix-run.log 2>&1
python3 qualification/scripts/capture.py end --evidence qualification/results/fresh-run
```

The 36-cell workload contains 1,728 measured requests plus conditioning requests.
Leave it running to completion. A tool observation timeout is not a failed job;
inspect the same process and `matrix/summary.json`. Failed runs are retained;
reruns need a new directory and distinct request IDs if using the same gateway.
The scripts never label an incomplete matrix as a pass.

Create an isolated plotting environment using `qualification/report-requirements.txt`,
then run the report script with that environment's Python:

```bash
python qualification/scripts/report.py --evidence qualification/results/fresh-run
python3 qualification/scripts/report.py --evidence qualification/results/fresh-run --verify-only
python3 qualification/scripts/capture.py seal --evidence qualification/results/fresh-run
python3 qualification/scripts/capture.py verify --evidence qualification/results/fresh-run
```

Stop any telemetry writer before sealing. A seal hashes all files including raw
failures, source snapshots and plots. It detects added, removed or edited evidence;
it is not an independent signature or proof that a third party ran the experiment.
To inspect committed evidence use `--verify-only`, since regenerating plots can
change metadata and invalidate the seal.

Shutdown after requests have drained: stop the gateway with Ctrl-C, then
`docker stop inference-a-vllm` and `docker rm inference-a-vllm`. Do not remove the
model cache or evidence. The normal response deadline is 10 seconds; terminal
error notification has a separate bounded 250 ms grace after backend cancellation.

The published matrix is bound to its measured source snapshots and binary hash.
Subsequent fixes must identify their own validation; old measurements do not
silently become measurements of a later binary. The original multi-replica
VelaServe Z0 experiment is outside this single-instance runbook.
