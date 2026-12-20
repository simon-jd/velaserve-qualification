#!/usr/bin/env python3
"""Capture actual runtime identity and hash a finished evidence bundle."""
import argparse
import datetime
import hashlib
import json
import pathlib
import shutil
import subprocess


def digest(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        while block:=f.read(1<<20):h.update(block)
    return h.hexdigest()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("start","end","seal","verify"))
    parser.add_argument("--evidence",type=pathlib.Path,required=True)
    parser.add_argument("--hf-cache",type=pathlib.Path,default=pathlib.Path(".cache/huggingface"))
    args=parser.parse_args();p=args.evidence
    if args.action in ("seal","verify"):
        ledger=p/"SHA256SUMS.json"
        hashes={str(f.relative_to(p)):digest(f) for f in sorted(p.rglob("*")) if f.is_file() and f!=ledger and "__pycache__" not in f.parts}
        if args.action=="seal":
            if ledger.exists():raise FileExistsError("bundle already sealed; use a new run directory")
            ledger.write_text(json.dumps(hashes,indent=2)+"\n")
        else:
            if json.loads(ledger.read_text()) != hashes:
                raise ValueError("bundle changed after sealing (including added or removed files)")
        print(json.dumps({"action":args.action,"files":len(hashes),"valid":True}));return
    s=json.loads(subprocess.check_output(["docker","inspect","inference-a-vllm"]))[0]
    if s["Config"]["Labels"].get("inference.project")!="A":raise RuntimeError("not a project A container")
    runtime={"container_id":s["Id"],"container_started_at":s["State"]["StartedAt"],"container_image_id":s["Image"]}
    if args.action=="end":
        start=json.loads((p/"provenance-matrix.json").read_text())
        if not all(start[k] == v for k, v in runtime.items()):
            raise ValueError("model process identity changed during matrix")
        (p/"runtime-end.json").write_text(json.dumps(runtime,indent=2)+"\n")
        with (p/"vllm.log").open("w") as f:
            subprocess.run(["docker","logs","inference-a-vllm"],stdout=f,stderr=subprocess.STDOUT,check=True)
        print(json.dumps(runtime));return
    manifest=json.loads(pathlib.Path("qualification/workloads/matrix-v1.json").read_text())
    path=p/"provenance-matrix.json"
    if path.exists():raise FileExistsError("provenance already recorded")
    files=["qualification/workloads/matrix-v1.json","qualification/scripts/measure.py","qualification/scripts/faults.py",
           "qualification/observer/sitecustomize.py","internal/qualification/gateway.go","internal/openai/sse.go","cmd/qualgateway/main.go","bin/qualgateway"]
    for name in files:
        if name.startswith("bin/"):continue
        target=p/"measured-source"/(name+".txt");target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(name,target)
    model=args.hf_cache/"hub/models--Qwen--Qwen2.5-0.5B-Instruct/snapshots"/manifest["model_revision"]
    state={**runtime,"collected_at":datetime.datetime.now(datetime.timezone.utc).isoformat(),"evidence_kind":"gpu_model",
           "source_commit":subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
           "tracked_diff":subprocess.check_output(["git","diff","--name-only"],text=True).splitlines(),
           "files_sha256":{f:digest(pathlib.Path(f)) for f in files},"container_args":s["Args"],
           "container_environment":{e.split("=",1)[0]:e.split("=",1)[1] for e in s["Config"]["Env"] if e.startswith(("QUALIFICATION_","VLLM_SERVER_DEV_MODE=","VLLM_NO_USAGE_STATS=","HF_HUB_OFFLINE="))},
           "model_revision":manifest["model_revision"],"model_files_sha256":{f.name:digest(f) for f in sorted(model.iterdir()) if f.is_file()},
           "gpu":subprocess.check_output(["nvidia-smi","--query-gpu=name,driver_version,memory.total,compute_cap","--format=csv"],text=True),
           "gateway_build_info":subprocess.check_output(["go","version","-m","bin/qualgateway"],text=True),
           "go":subprocess.check_output(["go","version"],text=True),"python":subprocess.check_output(["python3","--version"],text=True),
           "observer_enabled":True,"desktop_shared":True}
    path.write_text(json.dumps(state,indent=2)+"\n")


if __name__=="__main__":main()
