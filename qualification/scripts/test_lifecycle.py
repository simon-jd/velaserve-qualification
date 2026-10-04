#!/usr/bin/env python3
"""Real process/SIGTERM tests with simulated HTTP engines; no GPU claims.
Usage: python3 qualification/scripts/test_lifecycle.py --output /path/to/new-dir
"""
import argparse
import concurrent.futures
import hashlib
import http.server
import json
import os
from pathlib import Path
import platform
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
PAYLOAD = json.dumps(dict(model="test", messages=[dict(role="user", content="hello")], max_tokens=16, stream=True)).encode()
PARTIAL = b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
TAIL = b'data: {"choices":[],"usage":{"prompt_tokens":3,"completion_tokens":1}}\n\ndata: [DONE]\n\n'


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def request(url, data=None):
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}), timeout=8)
    except urllib.error.HTTPError as e:
        r = e
    with r:
        return r.status, dict(r.headers), r.read().decode()


def wait_for(fn, message):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        try:
            if fn():
                return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(.01)
    raise RuntimeError(message)


def run_case(binary, out, mode):
    out.mkdir()
    release = threading.Event()
    stopped = threading.Event()
    lock = threading.Lock()
    calls = []

    class Backend(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            with lock:
                calls.append(self.headers.get("X-Request-ID"))
            if mode == "graceful":
                require(release.wait(8), "backend release timed out")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(PARTIAL + TAIL)
                self.wfile.flush()
            else:
                if mode == "forced_partial":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(PARTIAL)
                    self.wfile.flush()
                self.connection.settimeout(8)
                if self.connection.recv(1) == b"":
                    stopped.set()

    backend = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Backend)
    thread = threading.Thread(target=backend.serve_forever, daemon=True)
    thread.start()
    # Reservation is released just before exec; a stolen port makes startup fail.
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    cmd = [str(binary), "-listen", f"127.0.0.1:{port}", "-backend", f"http://127.0.0.1:{backend.server_port}", "-model", "test", "-active", "1", "-queued", "1", "-timeout", "10s", "-drain-timeout", "1s", "-cleanup-timeout", "2s", "-trace", str(out / "gateway.jsonl")]
    proc = None
    raw = None
    try:
        with (out / "process.log").open("w") as log, concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            wait_for(lambda: request(url + "/readyz")[0] == 200, "readiness never became healthy")
            if mode == "slow_upload":
                raw = socket.create_connection(("127.0.0.1", port), timeout=8)
                raw.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nContent-Length: 200\r\nConnection: close\r\n\r\n{")
                wait_for(lambda: json.loads(request(url + "/debug/state")[2])["active"] == 1, "slow upload not admitted")
                futures = []
            else:
                futures = [pool.submit(request, url + "/v1/chat/completions", PAYLOAD)]
                wait_for(lambda: len(calls) == 1, "backend not entered")
                if mode == "forced_partial":
                    # State alone does not prove the first frame reached the gateway;
                    # terminal records below also require output_written.
                    time.sleep(.05)
                futures.append(pool.submit(request, url + "/v1/chat/completions", PAYLOAD))
                wait_for(lambda: json.loads(request(url + "/debug/state")[2])["queued"] == 1, "second request not queued")
            started = time.monotonic()
            proc.send_signal(signal.SIGTERM)
            wait_for(lambda: request(url + "/readyz")[0] == 503, "SIGTERM did not disable readiness")
            require(request(url + "/livez")[0] == 200, "draining process became unhealthy")
            status, headers, _ = request(url + "/v1/chat/completions", PAYLOAD)
            require(status == 503 and headers.get("Retry-After") == "1", "new work not rejected")
            (out / "draining.prom").write_text(request(url + "/metrics")[2])
            release.set()
            responses = [f.result(timeout=6) for f in futures]
            if raw:
                chunks = []
                while chunk := raw.recv(4096):
                    chunks.append(chunk)
                require(b"503" in b"".join(chunks).split(b"\r\n", 1)[0], "slow upload did not terminate with 503")
            require(proc.wait(timeout=5) == 0, "gateway process failed")
            elapsed = time.monotonic() - started
            rows = [json.loads(line) for line in (out / "gateway.jsonl").read_text().splitlines()]
            terminal = {name: sum(r["terminal"] == name for r in rows) for name in {r["terminal"] for r in rows}}
            expected = {"completed": 2, "draining": 1} if mode == "graceful" else {"shutdown": 1 if mode == "slow_upload" else 2, "draining": 1}
            require(terminal == expected, f"bad terminal accounting: {terminal}")
            require(len(calls) == (2 if mode == "graceful" else 0 if mode == "slow_upload" else 1), "unexpected/replayed backend request")
            if mode == "graceful":
                require(all(r[0] == 200 and "[DONE]" in r[2] for r in responses), "admitted streams not completed")
            else:
                require(all("[DONE]" not in r[2] for r in responses), "cancelled stream fabricated DONE")
                if mode != "slow_upload":
                    require(stopped.wait(1), "backend did not observe socket cancellation")
                if mode == "forced_partial":
                    require(any(r["output_written"] and r["terminal"] == "shutdown" for r in rows), "partial-output branch not exercised")
                    require("shutdown" in responses[0][2], "partial stream missing terminal shutdown event")
            require(elapsed < 5, "shutdown exceeded declared budgets plus harness tolerance")
            result = dict(mode=mode, status="passed", environment="local_process_simulated_http_backend", backend_calls=len(calls), terminal=terminal, elapsed_seconds=elapsed, command=cmd, physical_gpu_execution=False)
            (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
            return result
    finally:
        release.set()
        if raw:
            raw.close()
        if proc and proc.poll() is None:
            proc.kill()
            proc.wait()
        backend.shutdown()
        backend.server_close()
        thread.join(timeout=2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    binary = out / "qualgateway"
    subprocess.run(["go", "build", "-o", str(binary), "./cmd/qualgateway"], cwd=ROOT, check=True)
    results = [run_case(binary, out / mode, mode) for mode in ("graceful", "forced_before", "forced_partial", "slow_upload")]
    summary = dict(results=results, passed=len(results), failed=0, measured_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), platform=platform.platform(), python=platform.python_version(), go=subprocess.check_output(["go", "version"], text=True).strip(), binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(), limitations=["Simulated HTTP engine; no GPU cancellation/release or production rollout claim", "Elapsed times are lifecycle observations, not a speedup benchmark"])
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"passed": len(results), "output": str(out)}))


if __name__ == "__main__":
    main()
