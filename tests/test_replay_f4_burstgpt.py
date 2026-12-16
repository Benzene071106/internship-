from types import SimpleNamespace
import unittest

from scripts.replay_f4_burstgpt import compute_slo_targets, filter_burstgpt_rows


class TestReplayF4BurstGPT(unittest.TestCase):
    def test_filter_burstgpt_rows(self):
        cfg = {
            "fit": [100, 200],
            "exclude_from_load": {"response_tokens_equals": 0, "total_tokens_gt": 500},
            "group": "{Model} {Log Type}",
        }
        rows = [
            {"Timestamp": "", "Model": "GPT-4", "Log Type": "API log", "Request tokens": "10", "Response tokens": "20", "Total tokens": "30"},
            {"Timestamp": "150", "Model": "GPT-4", "Log Type": "API log", "Request tokens": "10", "Response tokens": "0", "Total tokens": "10"},
            {"Timestamp": "150", "Model": "GPT-4", "Log Type": "API log", "Request tokens": "400", "Response tokens": "200", "Total tokens": "600"},
            {"Timestamp": "200", "Model": "GPT-4", "Log Type": "API log", "Request tokens": "10", "Response tokens": "20", "Total tokens": "30"},
            {"Timestamp": "120", "Model": "GPT-4", "Log Type": "API log", "Request tokens": "12", "Response tokens": "18", "Total tokens": "30"},
        ]
        kept = filter_burstgpt_rows(rows, cfg)
        self.assertEqual(
            kept,
            [{"timestamp": 120, "group": "GPT-4 API log", "request_tokens": 12, "response_tokens": 18, "total_tokens": 30}],
        )

    def test_compute_slo_targets(self):
        series = {
            "g1": [SimpleNamespace(ttft_p95_s=1.0), SimpleNamespace(ttft_p95_s=3.0), SimpleNamespace(ttft_p95_s=2.0)],
            "g2": [],
        }
        targets = compute_slo_targets(series, groups=("g1", "g2"), quantile=0.99)
        self.assertEqual(targets, {"g1": 3.0, "g2": 0.0})


if __name__ == "__main__":
    unittest.main()
