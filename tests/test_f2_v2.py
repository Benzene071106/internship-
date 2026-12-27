import math

import pytest

from b200 import f1_clean_sweep as job
from scripts import f2_v2_score as v2, one_run_score as v1
from twin.f1_validation import Point

EARLIER = {job.NEW, job.ANCHORS, job.FRESH, job.OOD_SHAPES}


def pt(c, cap, ttft):
    return Point("s", c, 256, 64, cap, ttft, 100.0)


def test_tier_e_has_25_cells_of_five_new_shapes_inside_the_region():
    cells = job.schedule(443_536, "E")
    assert len(cells) == 25 and {c.shape for c in cells} == set(job.E_SHAPES)
    earlier = {shape for group in EARLIER for shape in group} | {s for s, _ in job.OOD_LOADS + job.CONTROLS}
    assert not earlier & set(job.E_SHAPES)
    assert all(256 <= p <= 2048 and 64 <= o <= 640 for p, o in job.E_SHAPES)
    assert max(c.concurrency for c in cells) <= 2048
    assert sorted({c.ratio for c in cells}) == [0.5, 0.75, 1.0, 1.5, 2.0]
    assert {c.seed for c in cells} == {job.E_SEED} and cells == job.schedule(443_536, "E")


def test_tier_c_schedule_is_unchanged():
    cells = job.schedule(443_536, "C")
    assert len(cells) == 25 and {c.shape for c in cells} == set(job.FRESH) and {c.seed for c in cells} == {job.FRESH_SEED}


def test_knots_follow_the_stated_rule_and_values():
    assert v2.KNOTS == ((0.5, 1.0), (0.75, 1.049), (1.0, 1.357), (1.5, 1.563), (2.0, 1.418))
    for (load, ratio), (knot_load, knot) in zip(v2.RATIO_MAX, v2.KNOTS):
        assert load == knot_load and knot == max(1.0, math.ceil(ratio * 1.10 * 1000) / 1000)
    assert v2.TARGETS == (10.0, 20.0)


def test_v1_scorer_defaults_are_unchanged():
    assert v1.KNOTS == ((0.5, 1.000), (0.75, 1.048), (1.0, 1.261), (1.5, 1.302), (2.0, 1.020))
    assert v1.TARGETS == (3.0, 5.0) and v1.factor(1.0) == pytest.approx(1.261)
    assert v1.factor(1.0, v2.KNOTS) == pytest.approx(1.357)


def cells(actual, pred, concurrencies):
    return [(pt(c, 100, actual), pred) for c in concurrencies]


LOADS = [50] * 5 + [75] * 5 + [100] * 5 + [150] * 5 + [200] * 5


def test_v2_passes_when_bound_covers_and_targets_are_reachable():
    r = v1.f2_verdict(cells(6.0, 6.0, LOADS), None, v2.KNOTS, v2.TARGETS)
    assert r["verdict"] == "PASS" and r["covered"] == 25 and r["passes"] > 0 and r["missed_breaches"] == 0


def test_v2_fails_on_low_coverage_and_on_a_missed_breach():
    low = v1.f2_verdict(cells(30.0, 8.0, LOADS), None, v2.KNOTS, v2.TARGETS)
    assert low["verdict"] == "FAIL" and low["covered"] < 23
    missed = v1.f2_verdict(cells(10.5, 7.5, [50] * 25), None, v2.KNOTS, v2.TARGETS)  # bound 7.5 clears 10 s, actual 10.5 breaches
    assert missed["missed_breaches"] > 0 and missed["verdict"] == "FAIL"


def test_old_targets_would_have_made_the_grid_unjudgeable():
    r = v1.f2_verdict(cells(5.5, 9.0, LOADS), None)  # one-run knots and targets
    assert r["conditions"]["useful"] is None or r["conditions"]["useful"] is False
