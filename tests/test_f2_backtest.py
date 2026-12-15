from twin.f2_backtest import summarize


def test_summary_counts_missed_breaches_and_false_alarms():
    rows = [
        {"shape": "a", "concurrency": 1, "verdict": "PASS", "breached": True, "within_upper": False},
        {"shape": "a", "concurrency": 2, "verdict": "RISKY", "breached": False, "within_upper": True},
        {"shape": "a", "concurrency": 3, "verdict": "RISKY", "breached": True, "within_upper": True},
    ]
    s = summarize(rows)
    assert (s["missed_breaches"], s["false_alarms"], s["caught_breaches"], s["correct"]) == (1, 1, 1, 1)
    assert s["upper_covers_measured"] == 2
