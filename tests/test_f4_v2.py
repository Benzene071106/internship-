from hashlib import sha256

import pytest
import yaml

from twin.f4_v2 import CALIBRATION_S, TRAIN_S, VALIDATION_S, WINDOW_S, chronological_split, read_fit_trace


def test_chronological_split_retains_later_test_and_never_overlaps():
    split = chronological_split(10, train=3, calibration=2, validation=2)
    assert [list(range(part.start, part.stop)) for part in vars(split).values()] == [
        [0, 1, 2], [3, 4], [5, 6], [7, 8, 9],
    ]
    with pytest.raises(ValueError, match="later test"):
        chronological_split(7, train=3, calibration=2, validation=2)


def test_fit_loader_checks_nonempty_later_data_inside_fit_only(tmp_path):
    train_end = TRAIN_S
    cal_end = train_end + CALIBRATION_S
    val_end = cal_end + VALIDATION_S
    end = val_end + WINDOW_S
    data = tmp_path / "trace.csv"
    data.write_text("Timestamp,Model,Request tokens,Response tokens,Total tokens,Log Type\n"
                    + "".join(f"{ts},ChatGPT,256,64,320,API log\n"
                              for ts in (0, train_end, cal_end, val_end, end)), encoding="utf-8")
    config = {
        "fit": [0, end], "heldout": [end, None], "rows": 5,
        "sha256": sha256(data.read_bytes()).hexdigest(),
        "columns": data.read_text(encoding="utf-8").splitlines()[0].split(","),
        "group": "{Model}-{Log Type}",
        "exclude_from_load": {"response_tokens_equals": 0, "total_tokens_gt": 4096},
    }
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump(config), encoding="utf-8")
    rows, start, split, counts = read_fit_trace(data, cfg)
    assert start == 0 and max(row.timestamp for row in rows) == val_end
    assert split.test.stop - split.test.start == 1
    assert list(counts.values()) == [1, 1, 1, 1]

def test_load_aggregation_keeps_token_proxy_separate_from_formula_labels():
    from types import SimpleNamespace
    from twin.f4_v2 import build_windows

    rows = [SimpleNamespace(timestamp=0, group="g", request_tokens=100, response_tokens=20),
            SimpleNamespace(timestamp=8, group="g", request_tokens=200, response_tokens=40)]
    window = build_windows(rows, 0, 2)["g"]
    assert window.load[0].tolist() == pytest.approx([2 / 60, 12])
    assert window.formula_ttft_p99.tolist() == pytest.approx([0.231, 0])


def test_f1_tail_mapping_uses_both_load_inputs_and_does_not_claim_observed_p99():
    import numpy as np
    from twin.f4_v2 import TailCurve

    curve = TailCurve((200, 50), np.array([1, 2, 3]), np.array([0.2, 0.4, 0.8]), 1)
    load = np.array([[0, 0], [1, 0], [0, 750]])
    assert curve.concurrency(load).tolist() == [0, 2, 3]
    assert curve.predict(load).tolist() == [0, 0.4, 0.8]


def test_seasonal_features_and_weekly_naive_respect_trace_clock():
    import numpy as np
    from twin.f4_v2 import DAY_S, WINDOW_S, WEEK_WINDOWS, seasonal_features, seasonal_naive

    day = DAY_S // WINDOW_S
    features = seasonal_features(WEEK_WINDOWS + day)
    assert np.allclose(features[0], features[WEEK_WINDOWS])
    assert not np.allclose(features[0], features[day])
    values = np.arange(WEEK_WINDOWS + 10)
    assert seasonal_naive(values, np.array([WEEK_WINDOWS])).tolist() == [[1, 2, 3, 4]]


def test_forecast_parameters_and_paths_at_origin_ignore_future_test_values():
    import numpy as np
    from twin.f4_v2 import GroupWindows, TailCurve, WEEK_WINDOWS, forecast

    n = WEEK_WINDOWS + 30
    split = chronological_split(n, WEEK_WINDOWS, 5, 5)
    shape = np.ones((n, 2))
    values = np.arange(n) / n
    curve = TailCurve((1, 1), np.array([1, 2, 3]), np.array([0.1, 0.2, 0.3]), 1)
    inputs = []

    def frozen(history, steps):
        inputs.append(history.copy())
        return np.full(steps, history.mean())

    first = forecast(GroupWindows(shape, shape, values), split, curve, frozen)
    origin = split.test.start + 2
    altered_load, altered_values = shape.copy(), values.copy()
    altered_load[origin + 1:] *= 50
    altered_values[origin + 1:] *= 50
    second = forecast(GroupWindows(altered_load, shape, altered_values), split, curve, frozen)
    assert all(np.array_equal(a, b) for a, b in zip(inputs[:3], inputs[3:], strict=True))
    row = np.flatnonzero(first.origins == origin)[0]
    assert np.array_equal(first.load_paths[row], second.load_paths[row])
    assert all(np.array_equal(first.paths[k][row], second.paths[k][row]) for k in first.paths)


def test_onset_rule_excludes_ongoing_breaches_and_preserves_future_eta():
    import numpy as np
    from twin.f4_v2 import onset_events, segment_mask

    values = np.array([0, 2, 2, 0, 0, 2, 0, 0])
    origins = np.arange(5)
    _, eligible, eta = onset_events(values, origins, 1, horizon=3)
    assert eligible.tolist() == [True, False, False, True, True]
    assert eta.tolist() == [1, 1, 3, 2, 1]
    assert segment_mask(origins, slice(2, 7), horizon=3).tolist() == [False, False, True, True, False]


def test_probability_calibration_uses_only_supplied_validation_rows():
    import numpy as np
    from twin.f4_v2 import Calibration, choose_threshold

    predicted = np.ones((3, 2))
    actual = np.array([[1, 1], [1, 3], [900, 800]])
    fit = Calibration.fit(predicted, actual, np.array([True, True, False]))
    probability, eta, band = fit.forecast(predicted, 2)
    assert probability.tolist() == [0.5, 0.5, 0.5]
    assert eta.tolist() == [2, 2, 2]
    assert band.max() < 3
    scores, events = np.array([0.8, 0.9, 0.3, 0.1]), np.array([1, 0, 0, 0])
    assert choose_threshold(scores, events, 0) is None
    assert choose_threshold(scores, events, 1 / 3) == 0.3


def test_debounce_resets_after_ineligible_or_noncontiguous_origins():
    import numpy as np
    from twin.f4_v2 import debounce_scores

    origins = np.array([1, 2, 3, 5, 6, 7])
    eligible = np.array([True, True, False, True, True, True])
    probabilities = np.array([0.8, 0.9, 1, 0.8, 0.3, 0.7])
    assert debounce_scores(probabilities, eligible, origins).tolist() == [0, 0.8, 0, 0, 0.3, 0.3]


def test_day_bootstrap_reports_undefined_metrics_and_eta_minimum():
    import numpy as np
    from twin.f4_v2 import score_by_day

    origins = np.array([0, 1, 1440, 1441])
    events = np.array([1, 0, 3, 0])
    persistence = score_by_day(origins, events, np.zeros(4))
    assert persistence["metrics"][0] is persistence["metrics"][2] is None
    assert persistence["metrics"][1] == (0, 0, 0)
    matched = score_by_day(origins, events, np.array([1, 2, 2, 0]))
    assert matched["eta_events"] == 1 and matched["days"] == 2
    assert matched["metrics"][3][0] == pytest.approx(100 / 3)
    assert matched["metrics"][4][0] == 120


def test_sparse_group_proxy_target_uses_only_active_training_windows():
    import numpy as np
    from twin.f4_v2 import proxy_target

    values = np.array([0.0] * 200 + [0.2, 0.3, 999])
    assert proxy_target(values, slice(0, 202)) == 0.3
    with pytest.raises(ValueError, match="no positive"):
        proxy_target(values, slice(0, 200))


def test_threshold_prefers_lowest_equivalent_candidate(monkeypatch):
    import numpy as np
    from twin.f4_v2 import choose_threshold

    # 0.2 and 0.3 have identical hits and false alarms for these scores.
    monkeypatch.setattr(np, "unique", lambda _: np.array([0, 0.2, 0.3, 0.8, 1]))
    assert choose_threshold(np.array([0.2, 0.8]), np.array([0, 1]), 0) == 0.2


def test_threshold_without_feasible_hits_returns_none():
    import numpy as np
    from twin.f4_v2 import choose_threshold

    assert choose_threshold(np.array([0.8, 0.9]), np.array([1, 0]), 0) is None
    assert choose_threshold(np.array([0.8, 0.9]), np.array([0, 0])) is None


def test_ranking_diagnostics_handle_ties_and_missing_classes():
    import numpy as np
    from twin.f4_v2 import ranking_diagnostics

    scores = np.array([0.9, 0.5, 0.5, 0.1])
    labels = np.array([1, 2, 0, 0])
    assert ranking_diagnostics(scores, labels) == pytest.approx({
        "positives": 2, "negatives": 2, "roc_auc": 0.875, "pr_auc": 5 / 6,
        "max_positive_probability": 0.9,
    })
    tied = ranking_diagnostics(np.zeros(4), labels)
    assert tied["roc_auc"] == tied["pr_auc"] == 0.5
    assert tied["max_positive_probability"] == 0
    absent = ranking_diagnostics(scores, np.zeros(4))
    assert absent["roc_auc"] is absent["pr_auc"] is absent["max_positive_probability"] is None


def test_evaluator_passes_only_eligible_validation_arrays_to_selector(monkeypatch):
    import numpy as np
    from twin import f4_v2 as f4

    split = f4.chronological_split(28, train=4, calibration=7, validation=8)
    origins = np.arange(3, 24)
    paths = np.zeros((len(origins), 4))
    load_paths = np.zeros((len(origins), 4, 2))
    forecasted = f4.Forecasts(origins, load_paths, {name: paths for name in f4.METHODS})
    labels = np.zeros(28)
    labels[:4] = 1
    labels[[12, 20]] = 1.2
    rows = f4.GroupWindows(paths, paths, labels)
    curve = f4.TailCurve((1, 1), np.array([1]), np.array([1]), 1)
    calls = []

    def choose(probability, onset):
        calls.append((probability.copy(), onset.copy()))
        return None

    monkeypatch.setattr(f4, "forecast", lambda *_: forecasted)
    monkeypatch.setattr(f4.Calibration, "forecast", lambda *_: (
        origins / 30, np.ones(len(origins), dtype=int), np.zeros((len(origins), 2)),
    ))
    monkeypatch.setattr(f4, "choose_threshold", choose)
    result = f4.evaluate_group(rows, split, curve)

    assert len(calls) == 1
    assert calls[0][0].tolist() == pytest.approx([0, 0, 13 / 30])
    assert calls[0][1].tolist() == [1, 0, 0]
    assert result["status"] == "no_feasible_operating_point"
    assert result["methods"]["F4-v2"] is result["threshold"] is None
    assert result["diagnostics"]["validation"]["max_positive_probability"] == pytest.approx(11 / 30)
    assert result["diagnostics"]["test"]["max_positive_probability"] == pytest.approx(19 / 30)
