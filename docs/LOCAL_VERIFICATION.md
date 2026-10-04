# Local verification

These are local CPU checks for this repository refresh, separate from the owner-confirmed cloud result round in [experience-bank-results.json](experience-bank-results.json).

All commands below returned exit code 0. Exact command arrays, output, durations and source hashes are in [the verification record](local-verification.json).

| Command | Outcome | Seconds |
|---|---|---|
| `go test ./... -count=1 -timeout 120s` | exit 0 | 5.62 |
| `python3 qualification/scripts/test_lifecycle.py --output /tmp/ml-qualgateway-lifecycle` | "passed": 4 | 5.89 |
| `python3 -m unittest discover -s qualification/scripts -v` | Ran 2 tests in 0.000s | 0.13 |

Changes: Includes the existing graceful-drain implementation and subprocess lifecycle tests from the working tree.

The repository keeps earlier artifacts unchanged unless the corresponding current verifier explicitly regenerates its own attestations. Historical timing records are not new local measurements.

Four actual subprocess SIGTERM scenarios passed locally. They are four additional CPU checks; they do not replace the cloud report’s 40 lifecycle drills or its historical GPU workload denominator.
