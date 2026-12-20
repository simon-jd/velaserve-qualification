"""Replay the complete archived verifier on isolated Git snapshots."""
import argparse
import cProfile
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import pstats
import resource
import statistics
import subprocess
import sys
import tempfile
import time

ARCHIVE = Path("qualification/results/qualification-v1")
WORKLOAD = Path("qualification/workloads/matrix-v1.json")
BASE = "ddef61c16750326687cdf4c5f8b4f4e0a6ee7bd7"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def measure(profile):
    # The caller starts a fresh stdlib-only interpreter on each snapshot.
    sys.path.insert(0, str(Path("qualification/scripts").resolve()))
    from report import verify

    check(__debug__, "verification requires assertions")
    profiler = cProfile.Profile() if profile else None
    if profiler:
        profiler.enable()
    cpu = time.process_time_ns()
    start = time.perf_counter_ns()
    result = verify(ARCHIVE)
    wall = time.perf_counter_ns() - start
    cpu = time.process_time_ns() - cpu
    if profiler:
        profiler.disable()
    _, cells, rows, faults = result
    check((len(cells), len(rows), len(faults)) == (36, 1728, 10), "incomplete archive")
    # Include every field, row and array position in the untimed sink.
    digest = hashlib.sha256(json.dumps(result, sort_keys=True, allow_nan=False,
                                       separators=(",", ":")).encode()).hexdigest()
    sample = {"wall_ns": wall, "cpu_ns": cpu, "sha256": digest}
    if profiler:
        stats = pstats.Stats(profiler)
        # Self times sum without double-counting child frames.
        top = sorted(stats.stats.items(), key=lambda item: item[1][2], reverse=True)
        sample["self_seconds"] = [
            [Path(path).name, line, name, calls, own, total]
            for (path, line, name), (_, calls, own, total, _) in top[:30]
        ]
        sample["profile_seconds"] = stats.total_tt
    return sample


def worker(repeats):
    warmup = measure(False)
    timed = [measure(False) for _ in range(repeats)]
    cooldown = measure(False)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(warmup=warmup, timed=timed, cooldown=cooldown,
                peak_kib=rss // 1024 if sys.platform == "darwin" else rss)


def git(*args):
    return subprocess.check_output(["git", *args])


def snapshot(revision, dest):
    check(not git("diff", "--name-only", BASE, revision, "--", ARCHIVE, WORKLOAD),
          "both revisions must use the original frozen data and workload")
    dest.mkdir()
    source = git("archive", "--format=tar", revision, "--", ARCHIVE, WORKLOAD,
                 "qualification/scripts/report.py", "qualification/scripts/measure.py")
    subprocess.run(["tar", "-xf", "-", "-C", dest], input=source, check=True)


def run(root, repeats):
    data = subprocess.check_output(
        [sys.executable, "-B", "-s", "-S", str(Path(__file__).resolve()), "--child", str(repeats)],
        cwd=root, env={"PATH": os.environ["PATH"], "PYTHONHASHSEED": "0"})
    return json.loads(data)


def summary(runs):
    times = sorted(row["wall_ns"] / 1e6 for batch in runs for row in batch["timed"])
    cpu = [row["cpu_ns"] / 1e6 for batch in runs for row in batch["timed"]]
    # One measurement is a full archive verification, independent of row count.
    means = [statistics.mean(row["wall_ns"] / 1e6 for row in x["timed"]) for x in runs]
    return dict(samples=len(times), p_ms=[times[math.ceil(len(times) * q) - 1]
                                        for q in (.5, .95, .99, .999)],
                attempts_per_second=len(times) * 1728 * 1000 / sum(times),
                mean_cpu_ms=statistics.mean(cpu), median_peak_kib=statistics.median(
                    x["peak_kib"] for x in runs), mean_ms=statistics.mean(times),
                batch_sd_ms=statistics.stdev(means), batch_mean_ms=means)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--candidate")
    parser.add_argument("--pairs", type=int, default=10)
    parser.add_argument("--repeats", type=int, default=12)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.child is not None:
        print(json.dumps(worker(args.child) if args.child else measure(True)))
        return
    check(args.out and not args.out.exists(), "choose a fresh output path")
    check(args.pairs >= 2 and args.pairs % 2 == 0 and args.repeats > 0, "use balanced pairs")
    revisions = [BASE]
    if args.candidate:
        revisions.append(git("rev-parse", "--verify", "--end-of-options",
                             args.candidate + "^{commit}").decode().strip())
        check(len(set(revisions)) == 2, "identical revisions")
    evidence = dict(python=sys.version, system=platform.system(), kernel=platform.release(),
                    machine=platform.machine(), macos=platform.mac_ver()[0], revisions=revisions,
                    data_tree=git("rev-parse", f"{BASE}:{ARCHIVE}").decode().strip(),
                    harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                    profiles=[], batches=[])
    with tempfile.TemporaryDirectory() as tmp:
        paths = [Path(tmp) / str(i) for i in range(len(revisions))]
        for i, rev in enumerate(revisions):
            snapshot(rev, paths[i])
            evidence["profiles"].append(run(paths[i], 0))
        reference = evidence["profiles"][0]["sha256"]
        check(all(r["sha256"] == reference for r in evidence["profiles"]), "profile result differs")
        for pair in range(args.pairs):
            arms = list(range(len(paths)))
            for arm in (arms[::-1] if pair % 2 else arms):
                batch = run(paths[arm], args.repeats)
                for row in [batch["warmup"], *batch["timed"], batch["cooldown"]]:
                    check(row["sha256"] == reference, "verification result differs")
                evidence["batches"].append(dict(pair=pair, arm=arm, **batch))
            print(f"batch {pair+1}/{args.pairs}", file=sys.stderr, flush=True)
    results = [summary([x for x in evidence["batches"] if x["arm"] == i])
               for i in range(len(revisions))]
    evidence["summary"] = results
    if len(results) == 2:
        a, b = [r["batch_mean_ms"] for r in results]
        wins = sum(x > y for x, y in zip(a, b))
        n = sum(x != y for x, y in zip(a, b))
        p = 2 * sum(math.comb(n, i) for i in range(min(wins, n-wins) + 1)) / 2**n
        evidence["paired"] = dict(wins=wins, untied=n, two_sided_sign_p=min(1, p))
    with args.out.open("x") as file:
        json.dump(evidence, file, indent=2)
        file.write("\n")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
