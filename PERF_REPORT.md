# Joining archived gateway and engine records

Indexing engine releases reduced median CPU-side verification latency from **647.6 to 123.6 ms** per complete archive. Aggregate verification throughput rose **5.26×**. These are repeated offline checks of one frozen workload.

| Source | P50 / P95 / P99 / P99.9 (ms) | Verified attempts/s | Wall ms per archive, mean ± batch SD | CPU ms per archive | Median peak RSS (MiB) |
|---|---:|---:|---:|---:|---:|
| `ddef61c16750326687cdf4c5f8b4f4e0a6ee7bd7` | 647.57 / 668.29 / 704.31 / 718.90 | 2,655.8 | 650.66 ± 6.20 | 649.62 | 103.86 |
| `156c42bef8b7db211f2dcbab4fe6c019a0d9ac8f` | 123.61 / 125.63 / 126.67 / 136.02 | 13,978.1 | 123.62 ± 0.77 | 123.61 | 102.31 |

12 of 12 paired batch means improved. Per-pair speedups ranged from 5.17× to 5.39×. The two-sided sign test gives p = 0.000488 under independent pair signs. P99 fell 82.0% and mean CPU time fell 81.0%. SD is the sample deviation of the 12 batch means. [All samples, digests and profiles](docs/evidence/verification/pairs.json) include warmup and cooldown records separately.

## What changed

The original verifier searched all 1,392 engine releases for each requested ID. It then scanned releases again, comparing each one with the set of measured IDs to find the last engine state. In the separate [pre-change profile](docs/evidence/verification/baseline.json), the two non-overlapping paths took 0.650 and 0.454 of 1.266 profiled seconds (87.2%). The profiler adds overhead to Python calls. Twelve unprofiled pilot verifications had a median of 644.9 ms. These observations are excluded from the comparison above.

A release can have a hyphenated request ID and a hyphenated engine suffix. Splitting on one delimiter loses valid matches. The [new index](qualification/scripts/report.py) sorts engine IDs once and uses binary search to locate the contiguous range for each exact prefix. It restores log order, retains every duplicate and records the union of the matrix matches. One pass over this union in original order preserves the first record on tied timestamps. Fault-only releases cannot decide the final idle state.

For E releases and R requests, the two original joins could each inspect R × E pairs. The index uses O(E) additional entries, O(E log E) construction and O(log E + k log k) per query with k matches. Duplicate-heavy inputs with long shared prefixes can still be expensive. Each verification builds its own index.

In the paired run's separate profiles, all 1,738 prefix searches combined fell from 608.3 to 4.5 ms. The old final scan alone took 442.9 ms. The new profile spends 87.2 of 158.4 ms in JSON decoding (`raw_decode`, 55.1%). If that cost remains fixed, even eliminating everything else would cap further speedup around 1.82× for this profile. The single worker consumed approximately one CPU core in both arms.

## Protocol

The timer encloses one call to `report.verify` on the [sealed archive](qualification/results/qualification-v1/REPORT.md). Every call rereads the files and checks provenance, summaries, scheduling, cache deltas, gateway attempts, engine records and final resource return. The 36 cells contain 1,728 attempts, including all 442 rejections. The same ten archived fault scenarios also run through the joins. The numerator counts measured attempts only. This CPU-side rate says nothing about live serving capacity or GPU release latency.

Each of 12 alternating AB/BA pairs used two fresh interpreters. Each process ran one warmup, 84 timed verifications and one cooldown, serially on a warm filesystem cache. A separate profiled process ran per revision. Each call hashed all returned fields after timing. Every digest matched `68abd7a4bf63ad403bf5c9a225a86b0f05dd856c379888bbaee35c104b3ce2f6`. Process startup, output hashing, plots and the separate 225-file seal check are outside the timer. Peak RSS includes the digest computation. All percentiles use nearest rank over 1,008 samples per revision, so P99.9 is the second slowest observation.

MacBook Pro Mac15,7, Apple M3 Pro (6 performance and 6 efficiency cores), 36 GB RAM, arm64, macOS 27.0.1 build 26A434, Darwin 27.0.0. CPython 3.11.16, Clang 21.0.0, child flags `-B -s -S`, assertions enabled and `PYTHONHASHSEED=0`. No CPU pinning. Other work, including a Go test build, shared the host. No outliers were removed.

## Reproduce

From the repository root in a full clone, choose a new output file. The launcher extracts both Git snapshots and checks that their archive and workload are unchanged. The timed candidate is fixed below. The only later edit to the verifier removed an unused import.

```sh
python3.11 -B qualification/scripts/replay_verifier.py --candidate 156c42bef8b7db211f2dcbab4fe6c019a0d9ac8f --pairs 12 --repeats 84 --out verifier-pairs.json
```

To repeat the pre-change pilot, omit `--candidate` and use `--pairs 2 --repeats 6 --out verifier-pilot.json`. For the correctness and lifecycle suite, run the following commands with Go 1.26.8 and Python 3.11 or later.

```sh
python3 -B qualification/scripts/capture.py verify --evidence qualification/results/qualification-v1
python3 -B qualification/scripts/report.py --verify-only --evidence qualification/results/qualification-v1
python3 -B -m unittest discover -s qualification/scripts -v
go vet ./... && go test ./... -count=1 && go test ./... -race -count=1
python3 qualification/scripts/test_lifecycle.py --output "$(mktemp -d)/gateway"
```

## Differential and failure checks

The [regression suite](qualification/scripts/test_report.py) compares every lookup against the original exhaustive rule on shuffled, overlapping and hyphenated IDs, including duplicates and timestamp ties. Removing or duplicating an actual release or leaving work in the final state fails archive verification. CPython `-O` originally accepted a corrupted cell with −1 completions and even reported a changed seal as valid. The reporter and fault runner now reject disabled assertions. Explicit seal and runtime identity checks remain active under `-O`.

The old and new versions also produced byte-identical Markdown, PNG and SVG with fixed plot metadata. Install the pinned plotting dependencies in a separate environment to repeat this optional rendering check.

```sh
python3.14 -m venv .cache/renderer
.cache/renderer/bin/python -m pip install -r qualification/report-requirements.txt
PYTHON=.cache/renderer/bin/python scripts/check-verifier-render.sh 156c42bef8b7db211f2dcbab4fe6c019a0d9ac8f
```

A [hosted run](https://github.com/simon-jd/velaserve-qualification/actions/runs/50561458876) exposed a simulator test race. After reading the final SSE event the client observed four scheduler records and only three access logs. The handler writes its access log on return. Holding all four handlers at their final flush reproduced four versus zero. The unit and integration tests now join the handlers before reading records. The original and forced orderings each passed 100 consecutive repetitions without relaxing any deadlines or counts.

```sh
go test ./internal/simfleet -run '^TestOpenAISimulatorExposesTargetsOnlyThroughSimulatorContract$' -count=100 -timeout=120s
gh workflow run qualification.yml --ref qualification
```

The [post-fix workflow](https://github.com/simon-jd/velaserve-qualification/actions/runs/50561771339) passed the Go and race suites, 20 property-test repetitions, ten Python checks and a live three-node Kind smoke through Envoy and the pinned router. Both the [earlier](docs/evidence/verification/before-join.json) and [post-fix](docs/evidence/verification/after-join.json) protocol jobs passed 40 real subprocess SIGTERMs each. In each job the expected outcomes were 20 completions, 50 shutdowns and 40 rejected arrivals. The local HTTP engine covered graceful completion, forced shutdown before or after partial output, and a slow upload. These controls use a one-second grace and do not repeat the earlier cloud workload or launch an inference GPU.
