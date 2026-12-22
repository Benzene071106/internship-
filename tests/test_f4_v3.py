"""F4 v3: warn from the state of the server (KV cache, queue, traffic) before users wait too long."""
import json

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


def test_features_never_look_ahead():
    kv = np.linspace(0, 0.9, 60)
    changed = kv.copy()
    changed[40:] = 0
    before, after = core.features(series(kv)), core.features(series(changed))
    assert np.array_equal(before[:40], after[:40]) and not np.array_equal(before[40:], after[40:])


def test_features_are_finite_when_a_scrape_is_missing():
    kv = np.full(30, 0.5)
    kv[10:13] = np.nan
    ttft = np.full(30, np.nan)
    assert np.isfinite(core.features(series(kv, ttft=ttft))).all()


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
                      "lead_s": [30.0], "median_lead_s": 30.0, "days": pytest.approx(1000 * core.TICK_S / 86400)}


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


def test_model_learns_and_survives_a_round_trip(tmp_path):
    rng = np.random.default_rng(1)
    x = rng.normal(size=(4000, len(core.FEATURES)))
    y = x[:, 0] + 0.5 * x[:, 3] > 1.5
    model = core.Model.fit(x, y)
    assert core.roc_auc(model.risk(x), y) > 0.98
    path = tmp_path / "model.json"
    model.save(path)
    assert np.allclose(core.Model.load(path).risk(x), model.risk(x))
    data = json.loads(path.read_text())
    data["features"] = data["features"][::-1]
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="features"):
        core.Model.load(path)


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
