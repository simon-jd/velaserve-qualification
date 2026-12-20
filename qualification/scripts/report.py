#!/usr/bin/env python3
"""Recompute results and join independent client, gateway and engine evidence."""
import argparse
from bisect import bisect_left
import collections
import hashlib
import json
import math
import pathlib
import statistics
from measure import summarize, quantile, metric


def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


class ReleaseIndex:
    """Find every release with the original prefix rule, in engine log order."""

    def __init__(self, records: list[dict]):
        self._records = records
        self._matrix_positions: set[int] = set()
        if any(not isinstance(r["request_id"], str) for r in records):
            raise ValueError("invalid engine request identifier")
        self._keys = sorted((r["request_id"], i) for i, r in enumerate(records))

    def match(self, request_id: str, *, matrix: bool = False) -> list[dict]:
        # Both IDs and backend suffixes can contain hyphens. Lexicographic
        # prefix ranges preserve ambiguous matches, including duplicates.
        prefix = "chatcmpl-" + request_id + "-"
        cursor = bisect_left(self._keys, (prefix, -1))
        positions = []
        while cursor < len(self._keys):
            key, pos = self._keys[cursor]
            if not key.startswith(prefix):
                break
            positions.append(pos)
            cursor += 1
        if matrix:
            self._matrix_positions.update(positions)
        return [self._records[pos] for pos in sorted(positions)]

    def last_matrix_release(self) -> dict:
        # Use the first log entry on equal timestamps, exactly as max() did
        # over the original scan. Exclude fault-only and conditioning IDs.
        matched = (r for i, r in enumerate(self._records) if i in self._matrix_positions)
        return max(matched, key=lambda r: r["wall_ns"])


def verify(evidence):
    if not __debug__:
        raise RuntimeError("archive verification requires assertions enabled")
    matrix = evidence/"matrix"
    manifest = json.loads((matrix/"manifest.json").read_text())
    expected_manifest = pathlib.Path("qualification/workloads/matrix-v1.json").read_bytes()
    assert (matrix/"manifest.json").read_bytes() == expected_manifest, "workload changed after freeze"
    provenance = json.loads((evidence/"provenance-matrix.json").read_text())
    assert provenance["container_image_id"] == manifest["image"].split("@",1)[1]
    assert provenance["model_revision"] == manifest["model_revision"]
    assert provenance["evidence_kind"] == "gpu_model" and provenance["observer_enabled"]
    final_runtime=json.loads((evidence/"runtime-end.json").read_text())
    assert all(provenance[k]==v for k,v in final_runtime.items()), "matrix runtime identity changed"
    for file, digest in provenance["files_sha256"].items():
        if file == "bin/qualgateway":  # Not distributed; its digest remains recorded.
            continue
        snapshot = evidence/"measured-source"/(file+".txt")
        assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == digest, f"measured source changed: {file}"
    gateway = collections.defaultdict(list)
    for row in read_rows(evidence/"gateway.jsonl"):
        gateway[row["request_id"]].append(row)
    engine = [r for r in read_rows(evidence/"engine.jsonl") if r["event"] == "request_freed"]
    releases = ReleaseIndex(engine)
    tag="v4" if (evidence/"final-revalidation.json").exists() else "v3"
    if tag=="v4":
        revalidation=json.loads((evidence/"final-revalidation.json").read_text())
        for file,sha in revalidation["files_sha256"].items():
            assert hashlib.sha256((evidence/"final-source"/(file+".txt")).read_bytes()).hexdigest()==sha
    faults = json.loads((evidence/(tag+"-faults.json")).read_text())
    names = {"normal-False", "normal-True", "before-2", "before-5", "before-10", "cancel-event-4", "cancel-event-31", "slow-reader", "pause", "kill"}
    assert {r["case"].removeprefix(tag+"-fault-") for r in faults} == names
    for case in faults:
        assert case["passed"] and len(gateway[case["case"]]) == 1
        assert case["gateway"] == gateway[case["case"]][0], "embedded gateway evidence disagrees with raw log"
        assert case["gateway"]["attempts"] == 1
        idle = case["idle"]
        assert idle["live_requests"] == idle["deferred_groups"] == 0
        assert idle["free_blocks"] == idle["usable_blocks"]
        if "engine" in case:
            assert releases.match(case["case"]) == [case["engine"]], "engine record missing or duplicated"
            assert not case["engine"]["request_present_after"]
            assert case["engine"]["prompt_tokens"] > 0
        suffix = case["case"].removeprefix(tag+"-fault-")
        if suffix.startswith("before-"):
            assert case["gateway"]["ttft_ms"] is None and case["engine"]["output_tokens"] == 0
            assert case["engine"]["status"] == "FINISHED_ABORTED"
        if suffix in ("cancel-event-4", "slow-reader", "pause"):
            assert case["engine"]["status"] == "FINISHED_ABORTED"
            assert case["engine"]["output_tokens"] < case["gateway"]["requested_tokens"]
        if suffix == "slow-reader":
            assert case["gateway"]["terminal"] == "slow_consumer"
        if suffix == "pause":
            assert case["gateway"]["terminal"] == "deadline"
            assert case["client"]["terminal"] == "stream_error" and case["client"]["error"]["type"] == "deadline"
        if suffix == "kill":
            assert case["gateway"]["terminal"] == "backend_protocol_error"
            assert case["client"]["terminal"] == "stream_error" and case["recovery"]["terminal"] == "completed"
            restored = releases.match(case["recovery"]["request_id"])
            assert len(restored)==1 and restored[0]["after"]==idle
    summaries = json.loads((matrix/"summary.json").read_text())
    expected_cells = {f"r{r}-{mode}-{p}-{cache}" for r in range(manifest["repetitions"])
                      for mode, pressures in (("closed", manifest["closed_concurrency"]), ("open", manifest["open_rates_rps"]))
                      for p in pressures for cache in manifest["cache_conditions"]}
    assert len(summaries) == len(expected_cells) and {s["cell"] for s in summaries} == expected_cells, "incomplete matrix"
    all_rows, identifiers, engine_pids = [], set(), set()
    for cell in summaries:
        rows = read_rows(matrix/(cell["cell"]+".jsonl"))
        assert len(rows) == manifest["requests_per_cell"]
        recomputed = summarize(rows, cell["wall_seconds_including_drain"], manifest["slo"])
        for key, value in recomputed.items():
            assert cell[key] == value, f"summary does not match raw data: {cell['cell']} {key}"
        observed_span = max(r["sent_monotonic"]+r["elapsed_ms"]/1000 for r in rows)-min(
            r["scheduled_monotonic"] or r["sent_monotonic"] for r in rows)
        assert observed_span <= cell["wall_seconds_including_drain"] <= observed_span+.5, "invalid goodput denominator"
        samples = json.loads((matrix/(cell["cell"]+"-state.json")).read_text())
        assert samples and all("monitor_error" not in s and 0<=s["active"]<=4 and 0<=s["queued"]<=8 and s["admitted"]<=12 for s in samples)
        before=(matrix/(cell["cell"]+"-before.prom")).read_text()
        after=(matrix/(cell["cell"]+"-after.prom")).read_text()
        for field,name in (("prefix_query_tokens","vllm:prefix_cache_queries_total"),("prefix_hit_tokens","vllm:prefix_cache_hits_total")):
            assert name+"{" in before and name+"{" in after, "missing backend cache metric"
            assert cell[field]==metric(after,name)-metric(before,name)
        assert 0<=cell["prefix_hit_tokens"]<=cell["prefix_query_tokens"]
        if cell["mode"] == "open":
            assert abs(cell["observed_dispatch_rps"]/cell["pressure"]-1)<.05, "offered pressure was not delivered"
            assert cell["scheduler_lag_ms"]["p95"] < max(20,100/cell["pressure"]), "sender lag invalidates open-loop pressure"
        for row in rows:
            rid = row["request_id"]
            assert rid not in identifiers and len(gateway[rid]) == 1
            identifiers.add(rid)
            g = gateway[rid][0]
            assert g["http_status"] == row["status"] and g["attempts"] in (0,1)
            if g["attempts"]:
                assert g["payload_sha256"] == row["payload_sha256"]
            freed = releases.match(rid, matrix=True)
            if row["terminal"] == "completed":
                assert g["terminal"] == "completed" and g["usage_observed"] and len(freed) == 1
                assert not freed[0]["request_present_after"]
                assert freed[0]["output_tokens"] == g["output_tokens"] == row["usage"]["completion_tokens"]
                assert freed[0]["prompt_tokens"] == g["prompt_tokens"] == row["usage"]["prompt_tokens"]
                engine_pids.add(freed[0]["pid"])
            elif row["status"] == 429:
                assert g["terminal"] == "rejected" and g["attempts"] == 0 and not freed
            else:
                assert g["terminal"] != "completed", "failed client silently counted as completion"
        all_rows.extend(rows)
    assert len(engine_pids) == 1, "matrix crossed engine process lifetimes"
    final = releases.last_matrix_release()["after"]
    assert final["live_requests"] == final["deferred_groups"] == 0 and final["free_blocks"] == final["usable_blocks"]
    return manifest, summaries, all_rows, faults


def write_report(evidence, manifest, summaries, rows, faults):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    provenance=json.loads((evidence/"provenance-matrix.json").read_text())
    version_note=f"The matrix measures source `{provenance['source_commit'][:7]}`, retained in `measured-source/`."
    if (evidence/"final-revalidation.json").exists():
        later=json.loads((evidence/"final-revalidation.json").read_text())
        version_note+=f" The later `{later['source_commit'][:7]}` change removes a competing response-header deadline timer; it passed 100 repeated CPU regressions and a separate complete GPU fault revalidation, retained under `v4-*` and `final-source/`. Performance numbers are not relabelled as measurements of the later binary."
    grouped = collections.defaultdict(list)
    for cell in summaries:
        grouped[cell["mode"],cell["pressure"],cell["cache"]].append(cell)
    fig, axes = plt.subplots(1,2,figsize=(11,4), constrained_layout=True)
    for ax, mode in zip(axes,("closed","open")):
        for cache, color in (("cold_start","#1e6091"),("warm","#dc6b26")):
            pressures = sorted(p for m,p,c in grouped if m==mode and c==cache)
            values = [[r["goodput_rps"] for r in grouped[mode,p,cache]] for p in pressures]
            means = [statistics.mean(v) for v in values]
            ax.errorbar(pressures, means, yerr=[[m-min(v) for m,v in zip(means,values)], [max(v)-m for m,v in zip(means,values)]],
                        marker="o",capsize=4,label=cache,color=color)
        ax.set(xlabel="Concurrency" if mode=="closed" else "Offered requests/s",ylabel="SLO goodput (requests/s)",title=f"{mode.title()} loop · three repetitions")
        ax.grid(alpha=.2);ax.legend()
    fig.suptitle("Qwen2.5-0.5B · vLLM 0.28.0 · RTX 4090 · shared desktop\nTTFT ≤250 ms, estimated TPOT ≤30 ms, E2E ≤10 s; bars show min–max, not confidence intervals", fontsize=11)
    fig.savefig(evidence/"slo-goodput.png",dpi=170)
    fig.savefig(evidence/"slo-goodput.svg")
    lines = ["# Real GPU qualification report", "", "Scope: one RTX 4090 shared with a desktop, Qwen2.5-0.5B-Instruct FP16, eager vLLM 0.28.0, one instance. This is synthetic qualification, not a production SLA or a throughput ceiling.", "",
             f"Verified {len(rows):,} measured attempts across {len(summaries)} cells; three repetitions of each pressure/cache condition. Independent client/gateway/engine joins passed. All ten final lifecycle fault cases passed. Earlier failed attempts remain in this directory.", "",
             version_note, "",
             "![SLO goodput](slo-goodput.png)", "",
             "| Mode | Pressure | Initial cache | Completion % | Rejection % | Mean SLO goodput /s | TTFT p95 ms | Mean TPOT p95 ms |", "|---|---:|---|---:|---:|---:|---:|---:|"]
    for (mode,pressure,cache), cells in sorted(grouped.items()):
        ids = {c["cell"] for c in cells}
        successful = [r for r in rows if r["cell"] in ids and r["terminal"]=="completed"]
        lines.append(f"| {mode} | {pressure} | {cache} | {100*statistics.mean(c['completion_rate'] for c in cells):.1f} | {100*statistics.mean(c['rejection_rate'] for c in cells):.1f} | {statistics.mean(c['goodput_rps'] for c in cells):.2f} | {quantile([r['ttft_ms'] for r in successful],.95):.1f} | {quantile([r['tpot_ms'] for r in successful],.95):.1f} |")
    lines += ["", "Each cell has 48 attempts. Its p99 is effectively a sample maximum; no strong tail guarantee is inferred. Closed-loop senders wait for replies; open-loop dispatch runs independently and its actual rate and scheduling lag are verified. Rejections and drain time remain in the denominator.", "",
              "`cold_start` means the prefix cache was reset before the cell; it warms during the cell. `warm` means each of the four prompts was explicitly prefetched. Actual hit/query token deltas are retained per cell; cold_start must not be read as all requests being cache misses.", "",
              "SSE semantic events can contain multiple tokens or be coalesced. Raw event intervals are client-observed; TPOT is a per-request mean estimate using actual server token usage, not per-token device timing. Aborted requests have no final API usage; engine records provide actual prompt/computed/output counts.", "", "## Lifecycle and recovery", "",
              "| Case | Gateway terminal | Engine terminal |", "|---|---|---|"]
    for case in faults:
        lines.append(f"| {case['case']} | {case['gateway']['terminal']} | {case.get('engine',{}).get('status','process killed; fresh engine verified')} |")
    killed = next(c for c in faults if c["case"].endswith("-kill"))
    lines += ["", f"After SIGKILL, a new engine returned a complete response and free-block baseline in {killed['recovery_seconds']:.2f} seconds. No per-request release callback is possible after process death; the harness records the interrupted client and validates the fresh engine. Near-final closure legitimately raced normal model completion.", "",
              "The source-checked observer confirms request removal and KV pool restoration after completion/cancellation, including pending asynchronous frees when present. It observes scheduler ownership, not tensor values; GPU cache-content equivalence belongs to project B.", "",
              "## Regressions found", "", "1. A socket write timeout also cancels Go's incoming request context. Classification initially reported user cancellation; a real zero-reader TCP regression now requires `slow_consumer`.",
              "2. The expired generation deadline initially prevented the final SSE error from reaching the client. The gateway now permits a separate ≤250 ms terminal-notification grace after backend cancellation; the GPU pause test requires the actual deadline error event.",
              "3. Fixed 2 ms cancellation could happen before the backend admitted the request. The before-token test now uses native keep-pause and waits for the actual backend ID; measured gateway and engine records prove its phase.", "",
              "4. GitHub CI exposed a response-header timer racing the request context deadline, producing `backend_unavailable` instead of `deadline`. The redundant header timer was removed; 100 repeated cases passed without relaxing the assertion.", "",
              "## Limits and reproduction", "", "The GPU and CPUs were shared with other desktop/container work. Telemetry is retained; performance is descriptive for this environment. Read-only scheduler hooks and request logging are enabled and their overhead remains in measurements. The cache allocation can differ after a process restart; the measured matrix uses one observed engine lifetime.", "",
              "Whole-GPU elapsed allocation seconds per good request is a conservative allocation proxy; it is not measured kernel time, attributable GPU energy, or a dollar cost. No live price conversion is made. Full generated content, token usage, input hashes, exact workload, source/model/image hashes and client/gateway/engine records are retained.", "",
              "Run `python3 qualification/scripts/report.py --evidence qualification/results/qualification-v1 --verify-only` to rejoin and recompute the evidence. This does not rerun the hardware workload. See `qualification/RUNBOOK.md` for fresh execution. The original multi-replica VelaServe Z0 gate remains unrun.", ""]
    (evidence/"REPORT.md").write_text("\n".join(lines))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence",type=pathlib.Path,required=True)
    parser.add_argument("--verify-only",action="store_true")
    args=parser.parse_args()
    manifest,summaries,rows,faults=verify(args.evidence)
    if not args.verify_only:
        write_report(args.evidence,manifest,summaries,rows,faults)
    print(json.dumps({"verified":True,"measured_requests":len(rows),"matrix_cells":len(summaries),"fault_cases":len(faults)}))


if __name__=="__main__":
    main()
