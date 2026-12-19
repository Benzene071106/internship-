import json
import math

import pytest

from scripts import f1_clean_score as score
from twin.f1_validation import Point


def point(shape, c, cap, ttft):
    return Point(shape, c, 256, 64, cap, ttft, 100.0)


def test_verdict_needs_both_pooled_and_knee_medians_within_30_percent():
    good = [(point("a", 100, 100, 1.0), 1.1), (point("a", 50, 100, 1.0), 0.9), (point("a", 300, 100, 1.0), 1.2)]
    assert score.summarize(good)["verdict"] == "PASS"
    bad_knee = [(point("a", 100, 100, 1.0), 2.0), (point("a", 100, 100, 1.0), 2.0), (point("a", 10, 100, 1.0), 1.0),
                (point("a", 10, 100, 1.0), 1.0), (point("a", 10, 100, 1.0), 1.0)]
    r = score.summarize(bad_knee)
    assert r["pooled_median_ape"] == pytest.approx(0.0) and r["knee_median_ape"] == pytest.approx(1.0)
    assert r["verdict"] == "FAIL" and r["knee_n"] == 2


def test_knee_uses_realized_load_with_inclusive_bounds():
    pairs = [(point("a", 50, 100, 1.0), 1.0), (point("a", 200, 100, 1.0), 1.0), (point("a", 49, 100, 1.0), 1.0)]
    assert score.summarize(pairs)["knee_n"] == 2


def test_incomplete_manifest_scores_nothing(tmp_path):
    (tmp_path / "f1_grid_manifest.json").write_text(json.dumps(
        {"status": "INCOMPLETE", "settings": {"tier": "A"}, "cells": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="nothing is scored"):
        score.load_clean(tmp_path)
