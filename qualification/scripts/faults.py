#!/usr/bin/env python3
"""Serial, destructive-to-owned-container-only GPU lifecycle qualification."""
import argparse
import concurrent.futures
import json
import pathlib
import socket
import subprocess
import time
from measure import fetch, make_payload, observe


def rows(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def wait_for(predicate, timeout=15):
    until = time.monotonic()+timeout
    while time.monotonic() < until:
        value = predicate()
        if value:
            return value
        time.sleep(.05)
    raise AssertionError("timed out waiting for observed condition")


def main():
    if not __debug__:
        raise RuntimeError("fault qualification requires assertions enabled")
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=pathlib.Path, required=True)
    parser.add_argument("--container", default="inference-a-vllm")
    parser.add_argument("--run-tag", required=True)
    args = parser.parse_args()
    manifest = json.load(open("qualification/workloads/matrix-v1.json"))
    label = subprocess.check_output(["docker", "inspect", args.container, "--format", '{{index .Config.Labels "inference.project"}}'], text=True).strip()
    if label != "A" or args.container != "inference-a-vllm":
        raise RuntimeError("refusing to inject faults into a container not owned by project A")
    gateway = args.evidence/"gateway.jsonl"
    engine = args.evidence/"engine.jsonl"
    endpoint = "http://127.0.0.1:18201/v1/chat/completions"
    results = []
    def retain(case):
        results.append(case)
        (args.evidence/(args.run_tag+"-faults.json")).write_text(json.dumps(results, indent=2)+"\n")
        print(json.dumps(case), flush=True)
    def terminal(rid):
        return wait_for(lambda: next((r for r in rows(gateway) if r["request_id"] == rid), None))
    def freed(rid):
        return wait_for(lambda: next((r for r in rows(engine) if r.get("event") == "request_freed"
                                     and r.get("request_id", "").startswith("chatcmpl-"+rid+"-")), None))
    def quiescent():
        state = json.loads(fetch("http://127.0.0.1:18201/debug/state"))
        if state["admitted"] != 0:
            return False
        events = [r for r in rows(engine) if "after" in r]
        if not events:
            return False
        last = events[-1]["after"]
        return last if last["live_requests"] == 0 and last["deferred_groups"] == 0 and last["free_blocks"] == last["usable_blocks"] else False
    def raw_socket(rid, payload):
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        sock.settimeout(3)
        sock.connect(("127.0.0.1", 18201))
        data = json.dumps(payload).encode()
        headers = f"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nX-Request-ID: {rid}\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n"
        sock.sendall(headers.encode()+data)
        return sock

    p = make_payload(manifest, manifest["requests"][0], max_tokens=16, ignore_eos=False)
    for streaming in (False, True):
        rid = args.run_tag + f"-fault-normal-{streaming}"
        payload = dict(p, stream=streaming)
        if not streaming:
            payload.pop("stream_options")
        client = observe(endpoint, payload, rid)
        row = terminal(rid)
        assert client["terminal"] == row["terminal"] == "completed", (client, row)
        release = freed(rid)
        retain(dict(case=rid, client=client, gateway=row, engine=release, idle=wait_for(quiescent), passed=True))

    # Native keep-pause admits requests but freezes scheduling. Wait for the
    # actual backend ID before disconnecting, so this is not an API-only cancel.
    for delay_ms in (2, 5, 10):
        fetch("http://127.0.0.1:18200/reset_prefix_cache", "POST")
        rid = args.run_tag + f"-fault-before-{delay_ms}"
        payload = make_payload(manifest, {"prompt": "Cancellation boundary. "*800, "max_tokens":512})
        fetch("http://127.0.0.1:18200/pause?mode=keep", "POST")
        sock = None
        try:
            sock = raw_socket(rid, payload)
            wait_for(lambda: ("Added request chatcmpl-"+rid+"-") in subprocess.check_output(
                ["docker", "logs", "--since", "15s", args.container], stderr=subprocess.STDOUT, text=True))
            time.sleep(delay_ms/1000)
            sock.shutdown(socket.SHUT_RDWR)
            sock.close()
        finally:
            if sock is not None:
                sock.close()
            fetch("http://127.0.0.1:18200/resume", "POST")
        row = terminal(rid)
        release = freed(rid)
        passed = row["terminal"] == "client_cancelled" and row["ttft_ms"] is None and release["status"] == "FINISHED_ABORTED"
        retain(dict(case=rid, delay_ms=delay_ms, gateway=row, engine=release, idle=wait_for(quiescent), passed=passed))
        assert passed

    for event_count, length in ((4, 512), (31, 32)):
        rid = args.run_tag + f"-fault-cancel-event-{event_count}"
        client = observe(endpoint, make_payload(manifest, manifest["requests"][1], max_tokens=length), rid, cancel_events=event_count)
        row = terminal(rid)
        release = freed(rid)
        passed = row["terminal"] in ("completed", "client_cancelled", "client_write_error") and not release["request_present_after"]
        if event_count == 4:
            passed &= release["status"] == "FINISHED_ABORTED" and release["output_tokens"] < length
        retain(dict(case=rid, client=client, gateway=row, engine=release, idle=wait_for(quiescent), passed=passed,
                    note="near-final client closure can race normal engine completion; retain both observations"))
        assert passed

    rid = args.run_tag + "-fault-slow-reader"
    sock = raw_socket(rid, make_payload(manifest, manifest["requests"][1], max_tokens=1024))
    try:
        row = terminal(rid)
        release = freed(rid)
        passed = row["terminal"] == "slow_consumer" and release["status"] == "FINISHED_ABORTED"
        retain(dict(case=rid, gateway=row, engine=release, idle=wait_for(quiescent), passed=passed))
        assert passed
    finally:
        sock.close()

    rid = args.run_tag + "-fault-pause"
    def pause_after(n):
        if n == 4:
            subprocess.run(["docker", "pause", args.container], check=True, capture_output=True)
    try:
        client = observe(endpoint, make_payload(manifest, manifest["requests"][1], max_tokens=1024), rid, on_semantic=pause_after)
        row = terminal(rid)
        assert row["terminal"] == "deadline" and client["terminal"] == "stream_error" and client["error"]["type"] == "deadline", (row, client)
    finally:
        subprocess.run(["docker", "unpause", args.container], check=True, capture_output=True)
    release = freed(rid)
    retain(dict(case=rid, client=client, gateway=row, engine=release, idle=wait_for(quiescent), passed=True))

    rid = args.run_tag + "-fault-kill"
    def kill_after(n):
        if n == 4:
            subprocess.run(["docker", "kill", "--signal=KILL", args.container], check=True, capture_output=True)
    client = observe(endpoint, make_payload(manifest, manifest["requests"][1], max_tokens=1024), rid, on_semantic=kill_after)
    row = terminal(rid)
    assert row["terminal"] == "backend_protocol_error" and row["attempts"] == 1 and client["terminal"] == "stream_error", (row, client)
    started = time.monotonic()
    subprocess.run(["docker", "start", args.container], check=True, capture_output=True)
    def ready():
        try:
            fetch("http://127.0.0.1:18200/health")
            return True
        except Exception:
            return False
    wait_for(ready, 180)
    recover = observe(endpoint, make_payload(manifest, manifest["requests"][0], max_tokens=16), args.run_tag+"-fault-recovered")
    assert recover["terminal"] == "completed", recover
    release = freed(args.run_tag+"-fault-recovered")
    retain(dict(case=rid, client=client, gateway=row, passed=True, recovery= recover,
                recovery_seconds=time.monotonic()-started, idle=wait_for(quiescent),
                note="Killed process has no terminal free callback. CUDA resources die with process; fresh engine returns to baseline."))


if __name__ == "__main__":
    main()
