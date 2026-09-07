import unittest
from measure import summarize


class MeasurementContract(unittest.TestCase):
    def test_rejections_and_drain_remain_in_goodput_denominator(self):
        completed = dict(terminal="completed", status=200, usage={"prompt_tokens":100, "completion_tokens":10},
                         ttft_ms=20, tpot_ms=10, elapsed_ms=150, scheduler_lag_ms=0, sent_monotonic=1)
        rejected = dict(terminal="http_error", status=429, usage=None, elapsed_ms=2,
                        scheduler_lag_ms=50, sent_monotonic=1.2)
        result = summarize([completed, rejected], 2, dict(ttft_ms=50, tpot_ms=20, e2e_ms=500))
        self.assertEqual(result["goodput_rps"], .5)
        self.assertEqual(result["completion_rate"], .5)
        self.assertEqual(result["rejection_rate"], .5)
        self.assertEqual(result["output_tokens"], 10)
        self.assertEqual(result["input_tokens"], 100)
        self.assertEqual(result["scheduler_lag_ms"]["p95"], 50)

    def test_http_200_missing_usage_or_slo_failure_cannot_count_good(self):
        rows = [dict(terminal="completed", status=200, usage=None, elapsed_ms=1, sent_monotonic=1),
                dict(terminal="completed", status=200, usage={"prompt_tokens":1,"completion_tokens":2},
                     ttft_ms=1000,tpot_ms=1,elapsed_ms=1001,sent_monotonic=2)]
        result = summarize(rows, 2, dict(ttft_ms=50, tpot_ms=20, e2e_ms=2000))
        self.assertEqual(result["good"], 0)
        self.assertEqual(result["completed"], 1)
        self.assertIsNone(result["single_gpu_allocation_seconds_per_good_request"])


if __name__ == "__main__":
    unittest.main()
