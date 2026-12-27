import pytest

from scripts import one_run_score as score
from twin.f1_validation import Point


def pt(c, cap, ttft):
    return Point("s", c, 256, 64, cap, ttft, 100.0)


def test_factor_interpolates_clamps_near_the_ends_and_refuses_outside():
    assert score.factor(0.75) == pytest.approx(1.048)
    assert score.factor(0.875) == pytest.approx((1.048 + 1.261) / 2)
    assert score.factor(0.498) == pytest.approx(1.0) and score.factor(2.002) == pytest.approx(1.020)
    assert score.factor(0.4) is None and score.factor(2.1) is None


def cells(actual, pred, load_c):
    return [(pt(c, 100, actual), pred) for c in load_c]


def test_pass_when_bound_covers_and_clears_slos():
    pairs = cells(1.0, 1.0, [50] * 5 + [75] * 5 + [100] * 5 + [150] * 5 + [200] * 5)
    r = score.f2_verdict(pairs)
    assert r["verdict"] == "PASS" and r["covered"] == 25 and r["missed_breaches"] == 0 and r["passes"] > 0


def test_missed_breach_fails():
    pairs = cells(3.05, 2.8, [75] * 25)  # bound 2.93 clears the 3 s target, actual 3.05 breaches it
    r = score.f2_verdict(pairs)
    assert r["missed_breaches"] > 0 and r["verdict"] == "FAIL"


def test_low_coverage_fails_and_cell_count_is_enforced():
    pairs = cells(3.0, 1.0, [75] * 25)
    assert score.f2_verdict(pairs)["verdict"] == "FAIL" and score.f2_verdict(pairs)["covered"] == 0
    with pytest.raises(ValueError, match="25 cells"):
        score.f2_verdict(pairs[:24])


def test_too_few_non_breach_judgements_is_inconclusive():
    pairs = cells(10.0, 10.0, [50] * 25)  # every judgement breaches, so no non-breach cases
    r = score.f2_verdict(pairs)
    assert r["conditions"]["useful"] is None and r["verdict"] == "INCONCLUSIVE"
