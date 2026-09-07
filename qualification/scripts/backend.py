#!/usr/bin/env python3
"""Start the exact local backend; never replace an existing container implicitly."""
import argparse
import json
import os
import pathlib
import subprocess
import time
from measure import fetch


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hf-cache", type=pathlib.Path, default=pathlib.Path(".cache/huggingface"))
    parser.add_argument("--evidence", type=pathlib.Path, required=True)
    args = parser.parse_args()
    root = pathlib.Path(__file__).resolve().parents[2]
    manifest = json.loads((root/"qualification/workloads/matrix-v1.json").read_text())
    cache = args.hf_cache.resolve()
    cache.mkdir(parents=True, exist_ok=True)
    args.evidence.mkdir(parents=True, exist_ok=False)
    evidence = args.evidence.resolve()
    # The image runs as root. Files remain readable; only this experiment
    # directory is writable inside it, alongside the image's /tmp cache.
    model = f'hub/models--Qwen--Qwen2.5-0.5B-Instruct/snapshots/{manifest["model_revision"]}'
    if not (cache/model/"config.json").exists():
        code = "from huggingface_hub import snapshot_download; snapshot_download(repo_id='"+manifest["model"]+"', revision='"+manifest["model_revision"]+"', cache_dir='/models/hub')"
        subprocess.run(["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
                        "-e", "HF_HOME=/models", "-v", f"{cache}:/models", "--entrypoint", "python3", manifest["image"], "-c", code], check=True)
    command = ["docker", "run", "-d", "--name", "inference-a-vllm", "--label", "inference.project=A",
               "--device", "nvidia.com/gpu=0", "--shm-size", "2g", "-p", "127.0.0.1:18200:8000",
               "-v", f"{cache}:/models:ro", "-v", f"{root}/qualification/observer:/observer:ro",
               "-v", f"{evidence}:/evidence", "-e", "PYTHONPATH=/observer", "-e", "QUALIFICATION_OBSERVE=1",
               "-e", "QUALIFICATION_ENGINE_LOG=/evidence/engine.jsonl", "-e", "HF_HUB_OFFLINE=1",
               "-e", "VLLM_NO_USAGE_STATS=1", "-e", "VLLM_SERVER_DEV_MODE=1", manifest["image"], f"/models/{model}",
               "--served-model-name", manifest["model"], "--dtype", "float16", "--max-model-len", "4096",
               "--max-num-seqs", "32", "--gpu-memory-utilization", "0.25", "--enforce-eager",
               "--enable-prefix-caching", "--enable-request-id-headers", "--enable-log-requests"]
    (evidence/"launch.json").write_text(json.dumps(command, indent=2)+"\n")
    subprocess.run(command, check=True)
    deadline = time.monotonic()+180
    while time.monotonic() < deadline:
        state = subprocess.check_output(["docker", "inspect", "inference-a-vllm", "--format", "{{.State.Status}}"], text=True).strip()
        if state != "running":
            raise RuntimeError(f"vLLM exited: {state}; inspect docker logs inference-a-vllm")
        try:
            fetch("http://127.0.0.1:18200/health")
            print("Ready; run the gateway and qualification scripts.")
            return
        except Exception:
            time.sleep(1)
    raise TimeoutError("Startup observation timed out; container is retained for inspection, not restarted")


if __name__ == "__main__":
    main()
