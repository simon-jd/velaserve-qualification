"""Contract checks for the release join and the complete sealed archive."""
import hashlib
import json
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import capture
from report import ReleaseIndex, verify

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / "qualification/results/qualification-v1"


class JoinTests(unittest.TestCase):
    def test_index_agrees_with_ordered_exhaustive_join(self):
        rng = random.Random(2731)
        requests = ["", "a", "a-", "a-b", "a-b-c", "9", "90", "x-y", "汉字", "unseen"]
        requests += [f"r{n % 3}-closed-4-warm-{n}" for n in range(1728)]
        records = [
            {"request_id": key, "wall_ns": rng.randrange(5)}
            for rid in requests[:-1]
            for key in ("chatcmpl-" + rid + "-z", "chatcmpl-" + rid + "-a", "other-" + rid + "-")
        ]
        records.extend([{"request_id": "chatcmpl-a-b", "wall_ns": 91},
                        {"request_id": "chatcmpl-fault-id", "wall_ns": 99},
                        {"request_id": "chatcmpl-a-b", "wall_ns": 91}])
        rng.shuffle(records)
        index = ReleaseIndex(records)
        self.assertEqual(index.match("fault"), [r for r in records if r["wall_ns"] == 99])
        with self.assertRaises(ValueError):
            index.last_matrix_release()
        for rid in requests:
            prefix = "chatcmpl-" + rid + "-"
            expected = [r for r in records if r["request_id"].startswith(prefix)]
            self.assertEqual(index.match(rid, matrix=True), expected)
        prefixes = tuple("chatcmpl-" + rid + "-" for rid in requests)
        last = max((r for r in records if r["request_id"].startswith(prefixes)),
                   key=lambda r: r["wall_ns"])
        self.assertIs(index.last_matrix_release(), last)
        self.assertEqual(index.match("absent"), [])

    def test_reject_malformed_ids(self):
        for bad in [None, 2, {}, []]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ReleaseIndex([{"request_id": bad}])


class ArchiveTests(unittest.TestCase):
    def test_full_archive_matches_original_digest(self):
        data = json.dumps(verify(ARCHIVE), sort_keys=True, allow_nan=False, separators=(",", ":"))
        self.assertEqual(hashlib.sha256(data.encode()).hexdigest(),
                         "68abd7a4bf63ad403bf5c9a225a86b0f05dd856c379888bbaee35c104b3ce2f6")

    def test_no_unchecked_success_under_optimized_python(self):
        result = subprocess.run(
            [sys.executable, "-O", "-B", "qualification/scripts/report.py",
             "--evidence", str(ARCHIVE), "--verify-only"],
            cwd=ROOT, check=False, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("assertions", result.stderr)
        self.assertNotIn('"verified": true', result.stdout)

    def test_seal_verification_cannot_ignore_added_files_in_optimized_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "SHA256SUMS.json").write_text("{}")
            (root / "unexpected").write_text("corrupt")
            for flags in ([], ["-O"]):
                with self.subTest(flags=flags):
                    result = subprocess.run(
                        [sys.executable, "-B", *flags, "qualification/scripts/capture.py",
                         "verify", "--evidence", str(root)],
                        cwd=ROOT, check=False, text=True, capture_output=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("bundle changed after sealing", result.stderr)
                    self.assertNotIn('"valid": true', result.stdout)

    def test_runtime_change_does_not_write_end_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "provenance-matrix.json").write_text(json.dumps({"container_id": "old"}))
            simulated = [{"Id": "new", "Image": "same", "State": {"StartedAt": "later"},
                          "Config": {"Labels": {"inference.project": "A"}}}]
            with (
                mock.patch.object(sys, "argv", ["capture.py", "end", "--evidence", tmp]),
                mock.patch.object(capture.subprocess, "check_output", return_value=json.dumps(simulated)),
                mock.patch.object(capture.subprocess, "run") as log_call,
                self.assertRaisesRegex(ValueError, "identity changed"),
            ):
                capture.main()
            log_call.assert_not_called()
            self.assertFalse((root / "runtime-end.json").exists())

    def test_disabled_fault_checks_stop_before_processing_any_arguments(self):
        result = subprocess.run(
            [sys.executable, "-B", "-O", "qualification/scripts/faults.py", "--help"],
            cwd=ROOT, check=False, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("assertions", result.stderr)

    def test_archive_rejects_missing_duplicate_and_unreleased_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "archive"
            shutil.copytree(ARCHIVE, copy)
            log = copy / "engine.jsonl"
            lines = log.read_text().splitlines(keepends=True)
            rows = [json.loads(line) for line in lines]
            matrix = [i for i, r in enumerate(rows)
                      if r["event"] == "request_freed" and r["request_id"].startswith(
                          ("chatcmpl-r0-", "chatcmpl-r1-", "chatcmpl-r2-"))]
            first = matrix[0]
            last = max(matrix, key=lambda i: rows[i]["wall_ns"])
            rows[last]["after"]["live_requests"] = 1
            for corruption, events in [
                ("missing", lines[:first] + lines[first+1:]),
                ("duplicate", lines + [lines[first]]),
                ("failed release", lines[:last] + [json.dumps(rows[last]) + "\n"] + lines[last+1:]),
            ]:
                with self.subTest(corruption=corruption):
                    log.write_text("".join(events))
                    with self.assertRaises(AssertionError):
                        verify(copy)


if __name__ == "__main__":
    unittest.main()
