from dataclasses import replace

import pytest

from twin import f1_nested as model
from twin import f1_validation as audit


def measured_points():
    points = []
    for prompt, output, cap in ((256, 64, 140), (256, 512, 120),
                                 (2048, 64, 100), (2048, 512, 90)):
        shape = f"p{prompt}_o{output}"
        for c in (16, 64, 128, 256):
            ttft = (1 + c * prompt / 8192) * (1 + output / 512)
            points.append(audit.Point(shape, c, prompt, output, cap, ttft, 3 * output,
                                      ttft / 1.3, 0.8 + c / 32, min(c, cap) * 0.8,
                                      max(0, c - cap) * 0.7))
    return tuple(sorted(points, key=lambda p: (p.shape, p.c)))


def test_each_candidate_monotone_and_prediction_ignores_outcomes():
    config = model.load_config()
    training = tuple(p for p in measured_points() if p.shape != "p2048_o512")
    query = replace(training[0], shape="p2048_o512", prompt=2048, output=512, cap=90)
    for trial in config["variants"]:
        predict = model.fit_candidate(training, trial, config)
        values = [predict(replace(query, c=c)) for c in (16, 64, 90, 128, 256)]
        assert all(value > 0 for value in values)
        assert values == sorted(values)
        noisy = replace(query, ttft=10000, p50=0.001, tput=1e6,
                        prefill=999, running=999, waiting=999)
        assert predict(query) == predict(noisy)


def test_outer_measurements_cannot_change_fold_selection_or_predictions():
    config = model.load_config()
    points = measured_points()
    held = "p2048_o512"
    changed = tuple(replace(p, ttft=p.ttft * 7, p50=p.p50 * 5, tput=p.tput * 3,
                            prefill=1000, running=2, waiting=10)
                    if p.shape == held else p for p in points)
    first, a, _, _ = model.outer_evaluation(points, config)
    second, b, _, _ = model.outer_evaluation(changed, config)
    assert a[held] == b[held]

    def predictions(rows):
        return [(r.estimate, r.low, r.high) for r in rows if r.point.shape == held]

    assert predictions(first) == predictions(second)


def test_tie_and_inner_knee_preference_do_not_use_outer_scores():
    a = model.TrialScore("simple", 0.33, 0.45, 1, (1, 1))
    b = model.TrialScore("complex", 0.33, 0.20, 2, (1, 1))
    assert model.choose([b, a]) == a
    assert model.choose([a, replace(b, loss=0.335)]) == replace(b, loss=0.335)
    assert model.choose([a, replace(b, loss=0.35)]) == a


def test_missing_component_is_recorded_without_dropping_rows():
    config = model.load_config()
    rows = tuple(replace(p, p50=None, prefill=None) for p in measured_points())
    selected, failures = model.try_inner(rows, config)
    assert {s.name for s in selected} == {"chunk-log", "chunk-log-queue"}
    assert len(failures) == 4
    assert "training prefill" in failures["prefill-queue-additive"]


def test_published_row_count_is_an_invariant():
    points = measured_points()
    with pytest.raises(ValueError, match="30 eligible rows"):
        model.verify_published_cohort(points, [])
