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


    def test_burstgpt_sample_fixture_rolling_backtest(self):
        import csv
        from hashlib import sha256
        from pathlib import Path
        import tempfile
        import yaml
        from twin.f4_trend import backtest_burstgpt_rows
        from twinpipe.burstgpt import load
        root = Path(__file__).resolve().parents[1]
        cfg = yaml.safe_load((root / "configs/burstgpt_split.yaml").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmpdir:
            fp = Path(tmpdir) / "sample_trace.csv"
            lines = ["Timestamp,Model,Request tokens,Response tokens,Total tokens,Log Type"] + [f"{w*10},ChatGPT,{240+w*15},80,{320+w*15},API log" for w in range(12)]
            fp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            with fp.open(encoding="utf-8", newline="") as f:
                rc = sum(1 for _ in csv.DictReader(f))
            tcfg = dict(cfg, sha256=sha256(fp.read_bytes()).hexdigest(), rows=rc, fit=[0, 120], heldout=[120, None])
            part = load(fp, tcfg, part="fit")
            self.assertGreater(len(part.rows), 0)
            bt = backtest_burstgpt_rows(part.rows, slo_targets={"ChatGPT-API log": 0.55}, min_windows=6, horizon_windows=4, window_s=10.0)
            self.assertEqual(bt["data_source"], "burstgpt_rows")
            self.assertEqual(bt["origins_evaluated"], 3)

    def test_clear_ramp_raises_alarm(self):
        d={g:[WindowSample(i*10.0,2.0,0.5,0.02) for i in range(8)] for g in DEFAULT_GROUPS}
        d["ChatGPT-API log"]=[WindowSample(i*10.0,5.0,round(0.5+0.1*i,6),0.022) for i in range(8)]
        self.assertIsNotNone(build_trend_payload(d,{"ChatGPT-API log":1.0},10.0,MIN_WINDOWS)["trend"]["slo_breach_eta_s"])

    def test_evaluate_fit_split_per_group_ramp_fixture(self):
        from twin.f4_trend import evaluate_fit_split_per_group
        rows = [{"timestamp": i * 10.0, "group": "ChatGPT-API log", "request_tokens": 200 + i * 250, "response_tokens": 100} for i in range(12)]
        res = evaluate_fit_split_per_group(rows, slo_targets={"ChatGPT-API log": 0.45}, min_windows=6, horizon_windows=2, window_s=10.0, max_fit_end_s=200.0, step=1, rolling_window=6, groups=("ChatGPT-API log",), methods=("online", "persistence"))
        self.assertGreaterEqual(res["online"]["ChatGPT-API log"]["origins_evaluated"], 0)

    def test_measured_ttft_adapter_and_persistence_baseline(self):
        from twin.f4_trend import evaluate_measured_ttft_persistence, gateway_telemetry_to_series

        records = [
            {"t_s": i * 10.0, "group": "ChatGPT-API log", "req_per_s": 4.0, "ttft_p95_ms": 1200.0 + (2200.0 if i >= 6 else 0.0), "itl_p95_ms": 20.0}
            for i in range(9)
        ]
        series = gateway_telemetry_to_series(records, window_s=10.0, groups=("ChatGPT-API log",))
        samples = series["ChatGPT-API log"]
        self.assertEqual(len(samples), 9)
        self.assertAlmostEqual(samples[0].ttft_p95_s, 1.2, places=6)
        self.assertAlmostEqual(samples[6].ttft_p95_s, 3.4, places=6)

        rep = evaluate_measured_ttft_persistence(
            series,
            slo_targets={"ChatGPT-API log": 3.0},
            min_windows=6,
            horizon_windows=2,
            window_s=10.0,
            step=1,
            groups=("ChatGPT-API log",),
        )["ChatGPT-API log"]
        self.assertEqual(rep["metric_source"], "measured_ttft")
        self.assertEqual(rep["baseline"], "persistence")
        self.assertEqual(rep["origins_evaluated"], 1)
        self.assertEqual(rep["breach_onsets"], 1)
        self.assertEqual(rep["alarms_fired"], 0)
        self.assertEqual(rep["true_alarms"], 0)
        self.assertEqual(rep["missed_breaches"], 1)
        self.assertEqual(rep["recall_pct"], 0.0)

    def test_dgx_requests_csv_fixture_bucketing_rate_and_p95(self):
        import csv
        import io
        import math
        from twin.f4_trend import dgx_requests_to_series

        sample_csv = (
            "trace_id,started_s,finished_s,ok,in_measurement_window,ttft_s,itl_s\n"
            "tr-001,0.2,0.5,true,true,0.10,0.010\n"
            "tr-002,1.1,1.4,true,true,0.20,0.012\n"
            "tr-003,2.5,2.9,true,true,0.30,0.015\n"
            "tr-004,3.2,3.6,false,true,9.99,0.500\n"
            "tr-005,4.1,4.4,true,false,8.88,0.400\n"
            "tr-006,20.3,20.8,true,true,0.50,0.020\n"
        )
        rows = list(csv.DictReader(io.StringIO(sample_csv)))
        series = dgx_requests_to_series(rows, time_field="started_s", window_s=10.0, group_name="dgx", preserve_empty_windows=True)["dgx"]
        self.assertEqual(len(series), 3)
        self.assertAlmostEqual(series[0].req_per_s, 0.3, places=4)
        self.assertAlmostEqual(series[0].ttft_p95_s, 0.30, places=6)
        self.assertAlmostEqual(series[0].itl_p95_s, 0.015, places=6)
        self.assertEqual(series[1].req_per_s, 0.0)
        self.assertTrue(math.isnan(series[1].ttft_p95_s))
        self.assertTrue(math.isnan(series[1].itl_p95_s))
        self.assertAlmostEqual(series[2].req_per_s, 0.1, places=4)
        self.assertAlmostEqual(series[2].ttft_p95_s, 0.50, places=6)

        by_finished = dgx_requests_to_series(rows, time_field="finished_s", window_s=10.0, group_name="dgx", preserve_empty_windows=True)["dgx"]
        self.assertEqual(len(by_finished), 3)
        self.assertAlmostEqual(by_finished[0].req_per_s, 0.3, places=4)

    def test_origin_already_in_breach_is_not_scored(self):
        from twin.f4_trend import WindowSample, evaluate_measured_series_per_group

        # Windows 0..5 (6 windows): t_s = 10..60
        # Window 6 (t_s=70) breaches (>= 5.0), and stays >= 5.0 at windows 7, 8, 9.
        # At orig=7, hist[-1] is window 6 (already in breach >= 5.0), so orig=7 must NOT be scored.
        samples = [
            WindowSample(t_s=float((i + 1) * 10), req_per_s=1.0, ttft_p95_s=1.0, itl_p95_s=0.01)
            for i in range(6)
        ] + [
            WindowSample(t_s=float((i + 1) * 10), req_per_s=2.0, ttft_p95_s=6.0, itl_p95_s=0.02)
            for i in range(6, 11)
        ]
        res = evaluate_measured_series_per_group(
            {"GPT-4-API log": samples},
            slo_targets={"GPT-4-API log": 5.0},
            min_windows=6,
            horizon_windows=2,
            window_s=10.0,
            step=1,
            groups=("GPT-4-API log",),
            methods=("persistence", "online"),
        )
        pers = res["persistence"]["GPT-4-API log"]
        # orig=6 has hist[-1]=1.0 (<5.0) and onset at orig=7 (t_s=80, 6.0 >= 5.0) -> 1 eligible origin, 1 onset.
        # orig=7,8,9 have hist[-1]=6.0 (>=5.0) -> skipped.
        self.assertEqual(pers["origins_evaluated"], 1)
        self.assertEqual(pers["breach_onsets"], 1)
        self.assertEqual(pers["alarms_fired"], 0)
        self.assertEqual(pers["true_alarms"], 0)
        self.assertEqual(pers["missed_breaches"], 1)
        self.assertEqual(pers["recall_pct"], 0.0)

if __name__ == "__main__":
    unittest.main()
