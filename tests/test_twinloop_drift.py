import pytest

from twinloop.drift import DriftConfig, DriftTracker, Observation


def test_window_metrics_keep_ood_separate_and_count_intervals():
    tracker = DriftTracker(DriftConfig(3, 2))
    assert tracker.add(Observation(200, 100, "other", "ood")) is None
    assert tracker.add(Observation(20, 10, "knee", "in_dist", (0, 10))) is None
    assert tracker.add(Observation(8, 10, "other", "in_dist", (2, 4))) is None
    report = tracker.add(Observation(1, 0, "knee", "in_dist"))
    assert report.split == "in_dist" and report.rows == 3
    assert report.ape_samples == 2 and report.knee_samples == 1
    assert report.median_ape == pytest.approx(0.6) and report.p90_ape == 1
    assert report.knee_ape == 1 and report.coverage == 0.5 and report.sharpness == 6
    assert report.breaches == ("median_ape",) and not report.needs_recalibration


def test_hysteresis_requires_consecutive_bad_and_good_windows():
    tracker = DriftTracker(DriftConfig(1, 2))
    good = Observation(10, 10, "other", "in_dist")
    bad = Observation(14, 10, "other", "in_dist")
    unknown = Observation(1, 0, "other", "in_dist")
    for sample, expected in [(bad, False), (unknown, False), (bad, False), (good, False), (bad, False),
                             (bad, True), (good, True), (unknown, True), (good, True), (good, False)]:
        assert tracker.add(sample).needs_recalibration is expected
        assert tracker.needs_recalibration is expected


def test_optional_thresholds_and_config_defaults():
    config = DriftConfig.from_file()
    assert config.median_ape_limit == 0.30 and config.coverage_min is None
    tracker = DriftTracker(DriftConfig(1, 1, p90_ape_limit=0.1, knee_ape_limit=0.15, coverage_min=0.8))
    report = tracker.add(Observation(12, 10, "knee", "ood", (11, 13)))
    assert report.breaches == ("p90_ape", "knee_ape", "coverage") and tracker.needs_recalibration


@pytest.mark.parametrize("kwargs", [
    {"window_size": 0}, {"consecutive_windows": True}, {"p90_ape_limit": float("nan")}, {"coverage_min": 2},
])
def test_config_rejects_invalid_thresholds_and_window_lengths(kwargs):
    with pytest.raises(ValueError):
        DriftConfig(**(dict(window_size=2, consecutive_windows=2) | kwargs))
