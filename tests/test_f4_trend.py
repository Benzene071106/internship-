import unittest
from twin.f4_trend import DEFAULT_GROUPS, MIN_WINDOWS, WINDOW_SECONDS, WindowSample, backtest_rolling_origin, build_trend_payload, generate_synthetic_burstgpt_series

class F4TrendTests(unittest.TestCase):
    def test_linear_ramp_eta_within_10_percent(self):
        s = generate_synthetic_burstgpt_series(10, 42, 0.02, None, 0.0, 0.0, WINDOW_SECONDS)
        s["ChatGPT-API log"] = [WindowSample(i * 10.0, 6.5, round(1.0 + 0.2 * i, 6), 0.022) for i in range(10)]
        t = build_trend_payload(s, {"ChatGPT-API log": 3.0}, 10.0, MIN_WINDOWS)["trend"]
        self.assertIsNotNone(t["slo_breach_eta_s"])
        self.assertLessEqual(abs(t["slo_breach_eta_s"] - 10.0) / 10.0, 0.10)
        self.assertEqual(set(t["per_group"].keys()), set(DEFAULT_GROUPS))

    def test_flat_series_no_breach(self):
        s = {g: [WindowSample(i * 10.0, 3.0, 1.2, 0.03) for i in range(8)] for g in DEFAULT_GROUPS}
        t = build_trend_payload(s, None, 10.0, MIN_WINDOWS)["trend"]
        self.assertIsNone(t["slo_breach_eta_s"])

    def test_pure_noise_false_alarm_bound(self):
        bt = backtest_rolling_origin(generate_synthetic_burstgpt_series(16, 101, 0.0, None, 0.0, 0.02), None, MIN_WINDOWS, 4)
        self.assertLessEqual(bt["false_alarm_rate"], 0.0)

    def test_step_change_within_3_windows(self):
        s = generate_synthetic_burstgpt_series(10, 7, 0.0, 5, 1.2, 0.005)
        cps = build_trend_payload(s, None, 10.0, MIN_WINDOWS)["trend"]["per_group"]["GPT-4-API log"]["change_points"]
        self.assertTrue(any(c["metric"] == "ttft_p95_s" and float(c["t"].rstrip("s")) <= 80.0 for c in cps))

    def test_fewer_than_n_windows_insufficient_data(self):
        t = build_trend_payload(generate_synthetic_burstgpt_series(MIN_WINDOWS - 1, 42), None, 10.0, MIN_WINDOWS)["trend"]
        self.assertEqual(t["confidence"], "INSUFFICIENT_DATA")

if __name__ == "__main__":
    unittest.main()
