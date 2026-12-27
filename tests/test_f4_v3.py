"""F4 v3: warn from the state of the server (KV cache, queue, traffic) before users wait too long."""

import numpy as np
import pytest

from forecast import core
from forecast.core import Series


def series(kv, *, waiting=None, arrived=None, running=None, ttft=None):
    n = len(kv)
    zeros = np.zeros(n)
    return Series(np.arange(n) * core.TICK_S, np.asarray(kv, float), zeros + 10 if running is None else np.asarray(running, float),
                  zeros if waiting is None else np.asarray(waiting, float),
                  np.arange(n) * 5.0 if arrived is None else np.asarray(arrived, float),
                  zeros + 0.3 if ttft is None else np.asarray(ttft, float))


def test_projection_never_looks_ahead_and_survives_a_missing_scrape():
    kv = np.linspace(0, 0.9, 60)
    changed = kv.copy()
    changed[40:] = np.nan
    before, after = core.projected_kv(series(kv)), core.projected_kv(series(changed))
    assert np.array_equal(before[:40], after[:40]) and np.isfinite(after).all()
    assert before[-1] == pytest.approx(0.9 + 0.9 / 59 * 12)  # 12 more ticks at the same speed


def test_eta_is_the_time_until_the_cache_is_full():
    rising = core.eta_s(series(np.linspace(0.2, 0.7, 26)))  # 0.02 per 5 s tick, 0.3 left
    assert rising[-1] == pytest.approx(75, abs=1)
    assert np.isinf(core.eta_s(series(np.full(20, 0.5)))[-1])
    assert core.eta_s(series(np.full(20, 1.0)))[-1] == 0


def test_breach_needs_enough_requests_and_more_than_five_percent_slow():
    arrival = np.arange(0, 120, 1.0)
    ttft = np.where(arrival >= 60, 5.0, 0.2)
    slow = core.breach(np.array([60.0, 120.0]), arrival, ttft, target=3.0)
    assert slow.tolist() == [False, True]
    assert not core.breach(np.array([120.0]), arrival[::10], ttft[::10], target=3.0).any()  # 6 requests a minute
    lost = core.breach(np.array([120.0]), arrival, np.full(120, np.nan), target=3.0)
    assert lost.all()  # a request that never got a token counts as slow


def test_onset_needs_a_quiet_time_before_it():
    slow = np.zeros(300, bool)
    slow[[100, 101, 110, 250]] = True
    assert core.onsets(slow).tolist() == [100, 250]


def test_labels_skip_the_time_inside_a_breach():
    slow = np.zeros(200, bool)
    slow[100:120] = True
    eligible, event = core.labels(slow, horizon_s=60)
    ticks = int(60 / core.TICK_S)
    assert np.flatnonzero(event).tolist() == list(range(100 - ticks, 100))
    assert not eligible[100:120].any() and eligible[:100].all()
    assert not eligible[120:120 + core.QUIET_TICKS].any()  # still recovering


def test_scores_count_events_and_not_ticks():
    slow = np.zeros(1000, bool)
    slow[300:320] = slow[700:720] = True
    alarm = np.zeros(1000, bool)
    alarm[294:300] = True   # warns 30 s before the first breach
    alarm[500:503] = True   # false
    result = core.score_events(alarm, slow, horizon_s=60)
    assert result == {"onsets": 2, "warned": 1, "recall": 0.5, "false_alarms": 1, "precision": 0.5,
                      "lead_s": [30.0, None], "median_lead_s": 30.0, "days": pytest.approx(1000 * core.TICK_S / 86400)}


def test_a_long_alarm_before_the_horizon_is_false_and_does_not_count_as_a_warning():
    slow = np.zeros(400, bool)
    slow[300:320] = True
    alarm = np.zeros(400, bool)
    alarm[100:300] = True  # on for 1000 s: a stuck alarm is not a forecast
    result = core.score_events(alarm, slow, horizon_s=60)
    assert result["warned"] == 0 and result["false_alarms"] == 1


def test_auc_matches_known_values():
    event = np.array([0, 0, 1, 1], bool)
    assert core.roc_auc(np.array([1, 2, 3, 4.0]), event) == 1
    assert core.roc_auc(np.array([1, 1, 1, 1.0]), event) == 0.5
    assert core.roc_auc(np.array([4, 3, 2, 1.0]), event) == 0


def test_alarm_starts_after_two_ticks_and_stops_lower_than_it_starts():
    risk = np.array([0, .9, 0, .9, .9, .6, .6, .1, .1, .9])
    assert core.alarm(risk, on=0.8, off=0.5).tolist() == [False] * 4 + [True] * 3 + [False] * 3


def test_simulated_server_gives_only_what_a_scrape_would_see():
    pytest.importorskip("enginesim")
    from forecast import simulated
    requests = [(i * 0.5, 500, 50, "a") for i in range(100)]
    world = simulated.run(requests)
    s = world.series
    assert s.t[0] == core.TICK_S and np.all(np.diff(s.t) == core.TICK_S)
    assert s.arrived[1] == 21 and s.arrived[-1] == 100      # at 0.0, 0.5 ... 10.0 s
    assert 0 < s.kv[2] < 0.2 and s.waiting.max() < 5
    assert s.kv[-1] == s.running[-1] == 0                    # idle again at the end
    assert 0 < s.ttft_p95[3] < 2
    assert not world.breach(3.0).any()


def test_traffic_is_sped_up_and_never_leaves_its_days():
    from types import SimpleNamespace as Row

    from forecast import simulated
    rows = [Row(timestamp=t, request_tokens=0, response_tokens=5, group="g") for t in (0, 86399, 86400, 90000)]
    out = simulated.traffic(rows, (1, 2), speed=4, seed=0)
    assert len(out) == 2 and all(0 <= at <= 900.25 and prompt == 1 for at, prompt, _, _ in out)


def test_a_lull_during_an_overload_is_not_a_recovery():
    """With thousands waiting and few new arrivals, the server is still in the same breach."""
    arrival = np.r_[np.arange(0, 60, 1.0), np.arange(60, 180, 6.0), np.arange(180, 300, 1.0)]
    slow = np.full(len(arrival), 9.0)
    at = np.arange(5, 301, 5.0)
    assert core.breach(at, arrival, slow, target=3.0)[8:].all()
    calm = np.where(arrival < 60, 9.0, 0.2)
    assert not core.breach(at, arrival, calm, target=3.0)[at >= 125].any()  # the few that came were fast


def test_a_breach_lasts_while_late_requests_still_wait_even_if_nobody_new_comes():
    arrival = np.arange(0, 60, 1.0)
    at = np.arange(5, 401, 5.0)
    slow = core.breach(at, arrival, np.full(60, 250.0), target=3.0)  # the last answer comes at 309 s
    assert slow[(at >= 25) & (at <= 305)].all() and not slow[at >= 310].any()


def test_evaluation_reports_the_model_and_every_baseline_on_the_same_breaches():
    from forecast import evaluate, simulated
    n = 600
    kv = np.full(n, 0.2)
    kv[288:300], kv[300:330] = np.linspace(0.2, 1.0, 12), 1.0
    waiting = np.where(kv >= 1, 50.0, 0.0)
    s = series(kv, waiting=waiting)
    arrival = np.arange(0, n * core.TICK_S, 1.0)
    ttft = np.where((arrival >= 1500) & (arrival < 1650), 9.0, 0.2)
    world = simulated.World(s, arrival, ttft)
    table = evaluate.compare(0.75, [world], target=3.0)
    assert set(table) == {"F4 v3", "KV cache above 75%", "8 requests waiting", "TTFT trend"}
    assert table["F4 v3"]["onsets"] == table["TTFT trend"]["onsets"] == 1
    assert table["F4 v3"]["warned"] == 1 and table["F4 v3"]["false_alarms"] == 0
    assert table["F4 v3"]["cache_onsets"] == table["F4 v3"]["cache_warned"] == 1
    assert table["8 requests waiting"]["useful_f1"] <= table["F4 v3"]["useful_f1"] == 1


def test_breaches_with_a_full_cache_are_told_apart_from_the_others():
    from forecast import evaluate
    kv = np.full(400, 0.1)
    kv[90:110] = np.linspace(0.1, 1, 20)
    slow = np.zeros(400, bool)
    slow[104:112] = slow[300:304] = True
    assert evaluate.cache_full(series(kv), slow).tolist() == [True, False]


def test_live_watcher_gives_the_same_warnings_as_the_scored_rule():
    rng = np.random.default_rng(3)
    kv = np.clip(np.cumsum(rng.normal(0, 0.05, 2000)), 0, 1)
    s = series(kv)
    watcher = core.Watcher()
    seen = [watcher.observe(t, value) for t, value in zip(s.t, kv)]
    assert [one["warning"] for one in seen] == core.alarm(core.projected_kv(s)).tolist()
    assert any(one["warning"] for one in seen) and not all(one["warning"] for one in seen)
    assert np.allclose([one["kv_in_60s"] for one in seen], core.projected_kv(s))


def test_live_watcher_starts_over_after_a_gap_or_a_missing_value():
    watcher = core.Watcher()
    for tick in range(7):
        last = watcher.observe(tick * 5.0, 0.3 + 0.1 * tick)
    assert last["warning"] and last["eta_s"] == pytest.approx(5)
    assert watcher.observe(35.0, None) is None
    after = watcher.observe(40.0, 0.5)
    assert after == {"kv": 0.5, "kv_in_60s": 0.5, "eta_s": None, "warning": False}
    watcher.observe(45.0, 0.9)
    assert watcher.observe(300.0, 0.95)["kv_in_60s"] == 0.95  # four minutes without a scrape


def test_a_breach_starts_when_a_slow_request_arrives_and_not_when_fast_ones_leave_the_window():
    # 40 requests, then a lull. Two of them are slow, 5%: at the limit until the fast ones before them drop out.
    arrival = np.r_[np.linspace(0.5, 20, 20), np.linspace(20.5, 40, 20), np.linspace(61, 80, 10)]
    ttft = np.full(50, 0.2)
    ttft[[36, 39]] = 5.0
    assert not core.breach(np.arange(5, 121, 5.0), arrival, ttft, target=3.0).any()
    ttft[[22, 23]] = 5.0
    assert np.flatnonzero(core.breach(np.arange(5, 121, 5.0), arrival, ttft, target=3.0))[0] == 4  # 25 s


def test_the_prometheus_rule_uses_the_tested_levels_and_has_its_runbook():
    import re
    from pathlib import Path

    import yaml
    root = Path(__file__).resolve().parents[1]
    group, = yaml.safe_load((root / "monitoring/rules/forecast.yml").read_text(encoding="utf-8"))["groups"]
    projection, rule = group["rules"]
    assert "offset 30s" in projection["expr"] and group["interval"] == rule["for"] == f"{core.TICK_S:g}s"
    assert [float(level) for level in re.findall(r">= ([\d.]+)", rule["expr"])] == [core.ON, core.OFF]
    assert (root / rule["annotations"]["runbook_url"].split("/blob/main/")[1]).is_file()
