import unittest

import pytest

pytest.importorskip("river")  # installed by the `online` extra; CI installs it

from twin.f4_online import DEFAULT_GROUPS, MIN_WINDOWS, OnlineTrend, OnlineWindowSample, build_online_trend_payload, run_online_stream
class F4OnlineTrendTests(unittest.TestCase):
    def test_no_lookahead_when_fed_one_window_at_a_time(self):
        wins = [OnlineWindowSample(t_s=i * 10.0, req_per_s=4.0 + 0.1 * i, ttft_p95_s=1.0 + 0.05 * i) for i in range(6)]
        t_step = OnlineTrend(group="ChatGPT-API log")
        t_full = OnlineTrend(group="ChatGPT-API log")
        for w in wins: t_full.learn_one(w)
        snap4 = None
        for idx, w in enumerate(wins[:5]):
            t_step.learn_one(w)
            if idx == 3: snap4 = build_online_trend_payload({"ChatGPT-API log": t_step}, {"ChatGPT-API log": 3.0}, min_windows=3)
        self.assertIsNotNone(snap4)
        s4 = snap4["trend"]["per_group"]["ChatGPT-API log"]["ttft_slope_ms_per_min"]
        s5 = t_step.group_summary()["ttft_slope_ms_per_min"]
        s6 = t_full.group_summary()["ttft_slope_ms_per_min"]
        self.assertNotEqual(s4, s5)
        self.assertNotEqual(s5, s6)
    def test_ramp_eta_within_15_percent_after_20_windows(self):
        series = {g: [OnlineWindowSample(t_s=i * 10.0, req_per_s=3.0, ttft_p95_s=1.1) for i in range(20)] for g in DEFAULT_GROUPS}
        series["ChatGPT-API log"] = [OnlineWindowSample(t_s=i * 10.0, req_per_s=5.0 + 0.1 * i, ttft_p95_s=round(1.0 + 0.05 * i, 4)) for i in range(20)]
        payload = run_online_stream(series, slo_targets={"ChatGPT-API log": 3.0}, min_windows=MIN_WINDOWS)
        trend = payload["trend"]
        self.assertIsNotNone(trend["slo_breach_eta_s"])
        true_eta = (3.0 - 1.95) / 0.005
        self.assertLessEqual(abs(trend["slo_breach_eta_s"] - true_eta) / true_eta, 0.15)
        self.assertEqual(set(trend["per_group"].keys()), set(DEFAULT_GROUPS))
    def test_step_change_flagged_within_3_windows(self):
        rows = [OnlineWindowSample(t_s=i * 10.0, req_per_s=3.0, ttft_p95_s=1.0) for i in range(6)] + [OnlineWindowSample(t_s=i * 10.0, req_per_s=6.0, ttft_p95_s=2.6) for i in range(6, 10)]
        series = {g: [OnlineWindowSample(t_s=i * 10.0, req_per_s=2.0, ttft_p95_s=1.0) for i in range(10)] for g in DEFAULT_GROUPS}
        series["GPT-4-API log"] = rows
        payload = run_online_stream(series, min_windows=MIN_WINDOWS)
        cps = payload["trend"]["per_group"]["GPT-4-API log"]["change_points"]
        self.assertTrue(len(cps) > 0)
        self.assertLessEqual(min(float(c["t"].rstrip("s")) for c in cps), 90.0)
    def test_deterministic_same_input_twice(self):
        series = {g: [OnlineWindowSample(t_s=i * 10.0, req_per_s=3.5 + 0.05 * i, ttft_p95_s=1.2 + 0.02 * i) for i in range(10)] for g in DEFAULT_GROUPS}
        self.assertEqual(run_online_stream(series, min_windows=MIN_WINDOWS), run_online_stream(series, min_windows=MIN_WINDOWS))
if __name__ == "__main__":
    unittest.main()
