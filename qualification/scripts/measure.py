#!/usr/bin/env python3
"""Independent stdlib HTTP observer. Event spacing is not assumed to be token spacing."""
import argparse
import concurrent.futures
import hashlib
import http.client
import json
import math
import pathlib
import queue
import statistics
import threading
import time
import urllib.parse
import urllib.request


def fetch(url, method="GET", payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method,
            headers={"Content-Type": "application/json"}), timeout=15) as r:
        return r.read().decode()


def metric(text, name, labels=None):
    return sum(float(line.rsplit(" ", 1)[1]) for line in text.splitlines()
               if line.startswith(name + "{") and all(f'{k}="{v}"' in line for k, v in (labels or {}).items()))


def observe(endpoint, payload, request_id, scheduled=None, cancel_events=None, slow_read=0, on_semantic=None):
    parsed = urllib.parse.urlsplit(endpoint)
    connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=15)
    started = time.monotonic()
    row = {"request_id": request_id, "sent_monotonic": started,
           "scheduled_monotonic": scheduled, "scheduler_lag_ms": (started-scheduled)*1000 if scheduled else 0,
           "payload_sha256": hashlib.sha256(json.dumps(payload).encode()).hexdigest(),
           "status": None, "terminal": "client_error", "events": [], "usage": None}
    response = None
    try:
        connection.request("POST", parsed.path, body=json.dumps(payload),
                           headers={"Content-Type": "application/json", "X-Request-ID": request_id})
        response = connection.getresponse()
        row["status"] = response.status
        row["header_ms"] = (time.monotonic()-started)*1000
        if response.status != 200:
            row.update(terminal="http_error", error=response.read().decode())
            return row
        if not payload.get("stream"):
            result = json.loads(response.read())
            row.update(terminal="completed", response=result, usage=result.get("usage"))
            return row
        if "text/event-stream" not in response.getheader("Content-Type", ""):
            raise ValueError("unexpected content type")
        lines = []
        semantic_count = 0
        while True:
            if slow_read:
                time.sleep(slow_read)
            line = response.readline(65537)
            if len(line) > 65536:
                raise ValueError("event line too large")
            if not line:
                raise ValueError("EOF before DONE")
            line = line.rstrip(b"\r\n")
            if line.startswith(b"data:"):
                value = line[5:]
                lines.append(value[1:] if value.startswith(b" ") else value)
            elif not line and lines:
                raw = b"\n".join(lines)
                lines = []
                elapsed = (time.monotonic()-started)*1000
                if raw == b"[DONE]":
                    if not semantic_count:
                        raise ValueError("DONE without semantic content")
                    row["terminal"] = "completed"
                    row["done_ms"] = elapsed
                    break
                frame = json.loads(raw)
                if "error" in frame:
                    row.update(terminal="stream_error", error=frame["error"])
                    break
                content = "".join(c.get("delta", {}).get("content") or "" for c in frame.get("choices", []))
                if frame.get("usage") is not None:
                    row["usage"] = frame["usage"]
                if content:
                    semantic_count += 1
                    row["events"].append({"elapsed_ms": elapsed, "content": content})
                    if on_semantic:
                        on_semantic(semantic_count)
                for choice in frame.get("choices", []):
                    if choice.get("finish_reason"):
                        row["finish_reason"] = choice["finish_reason"]
                if cancel_events and semantic_count >= cancel_events:
                    row["terminal"] = "client_cancelled"
                    break
    except Exception as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if response is not None:
            response.close()
        connection.close()
        row["elapsed_ms"] = (time.monotonic()-started)*1000
        if row["events"]:
            row["ttft_ms"] = row["events"][0]["elapsed_ms"]
            row["event_intervals_ms"] = [b["elapsed_ms"]-a["elapsed_ms"] for a, b in zip(row["events"], row["events"][1:])]
            tokens = (row["usage"] or {}).get("completion_tokens", 0)
            if tokens > 1:
                row["tpot_ms"] = (row["events"][-1]["elapsed_ms"]-row["ttft_ms"])/(tokens-1)
    return row


def make_payload(manifest, item, **overrides):
    return {"model": manifest["model"], "messages": [{"role": "user", "content": item["prompt"]}],
            "max_tokens": item["max_tokens"], "stream": True, "stream_options": {"include_usage": True},
            **manifest["sampling"], **overrides}


def quantile(values, p):
    if not values:
        return None
    values = sorted(values)
    return values[max(0, math.ceil(len(values)*p)-1)]


def summarize(rows, duration, slo):
    success = [r for r in rows if r["terminal"] == "completed" and r["usage"] is not None]
    good = [r for r in success if r.get("ttft_ms", math.inf) <= slo["ttft_ms"]
            and r.get("tpot_ms", math.inf) <= slo["tpot_ms"] and r["elapsed_ms"] <= slo["e2e_ms"]]
    result = {"attempted": len(rows), "completed": len(success), "good": len(good),
              "rejected": sum(r["status"] == 429 for r in rows),
              "cancelled": sum(r["terminal"] == "client_cancelled" for r in rows),
              "failed": len(rows)-len(success), "wall_seconds_including_drain": duration,
              "goodput_rps": len(good)/duration, "completion_rate": len(success)/len(rows),
              "rejection_rate": sum(r["status"] == 429 for r in rows)/len(rows),
              "input_tokens": sum(r["usage"]["prompt_tokens"] for r in success),
              "output_tokens": sum(r["usage"]["completion_tokens"] for r in success),
              "single_gpu_allocation_seconds_per_good_request": duration/len(good) if good else None,
              "cost_note": "whole-GPU elapsed allocation proxy on shared desktop; not device kernel time or dollar cost"}
    for field in ("ttft_ms", "tpot_ms", "elapsed_ms", "scheduler_lag_ms"):
        vals = [r[field] for r in (rows if field == "scheduler_lag_ms" else success) if field in r]
        result[field] = {"p50": quantile(vals, .5), "p95": quantile(vals, .95), "p99": quantile(vals, .99), "n": len(vals)}
    sent = [r["sent_monotonic"] for r in rows]
    result["dispatch_span_seconds"] = max(sent)-min(sent)
    result["observed_dispatch_rps"] = (len(sent)-1)/(max(sent)-min(sent)) if len(sent)>1 else None
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", default="http://127.0.0.1:18201/v1/chat/completions")
    parser.add_argument("--backend", default="http://127.0.0.1:18200")
    parser.add_argument("--manifest", type=pathlib.Path, default=pathlib.Path("qualification/workloads/matrix-v1.json"))
    parser.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    manifest = json.loads(args.manifest.read_text())
    (args.output/"manifest.json").write_bytes(args.manifest.read_bytes())
    summaries = []
    for repetition in range(manifest["repetitions"]):
        # Reverse adjacent repetitions to expose, rather than hide, drift.
        cells = [(mode, pressure, cache) for mode, values in (("closed", manifest["closed_concurrency"]), ("open", manifest["open_rates_rps"]))
                 for pressure in values for cache in manifest["cache_conditions"]]
        if repetition % 2:
            cells.reverse()
        for mode, pressure, cache in cells:
            cell = f"r{repetition}-{mode}-{pressure}-{cache}"
            fetch(args.backend+"/reset_prefix_cache", "POST")
            conditioning = []
            if cache == "warm":
                for i, item in enumerate(manifest["requests"]):
                    row = observe(args.endpoint, make_payload(manifest, item, max_tokens=1), f"{cell}-warm-{i}")
                    conditioning.append(row)
                    if row["terminal"] != "completed":
                        raise RuntimeError(f"warm conditioning failed: {row}")
            before = fetch(args.backend+"/metrics")
            (args.output/f"{cell}-before.prom").write_text(before)
            rows = []
            lock = threading.Lock()
            started = time.monotonic()
            count = manifest["requests_per_cell"]
            monitor_stop = threading.Event()
            samples = []
            state_url = args.endpoint.rsplit("/v1/", 1)[0]+"/debug/state"
            def monitor():
                while not monitor_stop.is_set():
                    try:
                        state = json.loads(fetch(state_url))
                        state["monotonic"] = time.monotonic()
                    except Exception as error:
                        state = {"monitor_error": str(error), "monotonic": time.monotonic()}
                    samples.append(state)
                    monitor_stop.wait(.05)
            monitor_thread = threading.Thread(target=monitor)
            monitor_thread.start()
            with (args.output/f"{cell}.jsonl").open("w") as output:
                def run(i, scheduled=None):
                    item = manifest["requests"][i % len(manifest["requests"])]
                    row = observe(args.endpoint, make_payload(manifest, item), f"{cell}-{i}", scheduled)
                    row.update(cell=cell, workload_id=item["id"], repetition=repetition, evidence_kind=manifest["evidence_kind"])
                    with lock:
                        output.write(json.dumps(row)+"\n")
                        output.flush()
                        rows.append(row)
                with concurrent.futures.ThreadPoolExecutor(max_workers=count if mode == "open" else pressure) as pool:
                    futures = []
                    for i in range(count):
                        scheduled = started+i/pressure if mode == "open" else None
                        if scheduled is not None:
                            time.sleep(max(0, scheduled-time.monotonic()))
                        futures.append(pool.submit(run, i, scheduled))
                    for future in futures:
                        future.result()
            duration = time.monotonic()-started
            monitor_stop.set()
            monitor_thread.join()
            (args.output/f"{cell}-state.json").write_text(json.dumps(samples, indent=2)+"\n")
            after = fetch(args.backend+"/metrics")
            (args.output/f"{cell}-after.prom").write_text(after)
            queries = metric(after, "vllm:prefix_cache_queries_total")-metric(before, "vllm:prefix_cache_queries_total")
            hits = metric(after, "vllm:prefix_cache_hits_total")-metric(before, "vllm:prefix_cache_hits_total")
            result = dict(cell=cell, mode=mode, pressure=pressure, cache=cache, repetition=repetition,
                          prefix_query_tokens=queries, prefix_hit_tokens=hits,
                          prefix_hit_fraction=hits/queries if queries else None,
                          **summarize(rows, duration, manifest["slo"]))
            summaries.append(result)
            (args.output/f"{cell}-conditioning.json").write_text(json.dumps(conditioning, indent=2)+"\n")
            (args.output/"summary.json").write_text(json.dumps(summaries, indent=2)+"\n")
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
