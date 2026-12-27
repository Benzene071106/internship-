import pytest

from b200 import f1_clean_sweep as job
from scripts import f2_v2_score as v2, f2_v3_fit as fit, f2_v3_score as v3, one_run_score as v1
from twin.f1_validation import Point

EARLIER = {job.NEW, job.ANCHORS, job.FRESH, job.OOD_SHAPES, job.E_SHAPES}


def test_tier_f_has_25_cells_of_five_new_shapes_inside_the_fit_region():
    cells = job.schedule(443_536, "F")
    assert len(cells) == 25 and {c.shape for c in cells} == set(job.F_SHAPES)
    earlier = {shape for group in EARLIER for shape in group} | {s for s, _ in job.OOD_LOADS + job.CONTROLS}
    assert not earlier & set(job.F_SHAPES)
    assert all(384 <= p <= 2048 and 64 <= o <= 640 for p, o in job.F_SHAPES)
    assert max(c.concurrency for c in cells) == 867 <= 2048
    assert sorted({c.ratio for c in cells}) == [0.5, 0.75, 1.0, 1.5, 2.0]
    assert {c.seed for c in cells} == {job.F_SEED} == {59} and cells == job.schedule(443_536, "F")


def test_earlier_tiers_are_unchanged():
    assert job.E_SHAPES == ((384, 256), (640, 512), (1152, 128), (1536, 576), (2048, 256)) and job.E_SEED == 53
    assert len(job.schedule(443_536, "E")) == 25 and {c.seed for c in job.schedule(443_536, "C")} == {job.FRESH_SEED}


def test_frozen_constants_and_factors():
    assert v3.COEF == {0.5: (-0.2211,), 0.75: (-0.0299,), 1.0: (0.2881, 0.2452), 1.5: (0.4216, 0.3859), 2.0: (0.3096, 0.3723)}
    assert (v3.MARGIN_LOW, v3.MARGIN_HIGH, v3.TARGETS) == (1.10, 1.40, (10.0, 20.0))
    table = {(384, 640): (1.000, 1.068, 1.154, 3.039, 2.684), (2048, 576): (1.000, 1.068, 1.739, 2.918, 2.580),
             (1792, 192): (1.000, 1.068, 1.683, 1.910, 1.714)}
    for shape, expected in table.items():
        assert [u for _, u in v3.knots_for_shape(*shape)] == pytest.approx(expected, abs=1e-3)
    assert all(v3.factor_at(load, p, o) >= 1.0 for load in v3.LOADS for p in (384, 2048) for o in (64, 640))


def test_refit_from_committed_rows_reproduces_the_frozen_coefficients_and_checks():
    cells = fit.load_cells()
    assert len(cells) == 65 and len({c["shape"] for c in cells}) == 13
    coef = fit.fit(cells)
    for load in v3.LOADS:
        assert coef[load] == pytest.approx(v3.COEF[load], abs=5e-4)
    assert all(fit.covered(coef, cells))
    assert sum(fit.covered(fit.fit([c for c in cells if c["tier"] != "E"]), [c for c in cells if c["tier"] == "E"])) == 24


def test_dev_rows_match_the_v2_preregistered_ratios_and_reproduce_the_j5_failure():
    cells = fit.load_cells()
    old = [c for c in cells if c["tier"] in "AC"]
    for load, largest in v2.RATIO_MAX:
        assert max(c["actual"] / c["pred"] for c in old if c["load"] == load) == pytest.approx(largest, abs=0.005)
    knots = dict(v2.KNOTS)
    missed = [(c["shape"], c["load"]) for c in cells if c["tier"] == "E" and c["actual"] > c["pred"] * knots[c["load"]]]
    assert sorted(missed) == [("p1536_o576", 1.0), ("p1536_o576", 1.5), ("p640_o512", 2.0)]


def cells_for(shape, scale):
    prompt, output = shape
    knots = dict(v3.knots_for_shape(prompt, output))
    return [(Point(f"p{prompt}_o{output}", c, prompt, output, 100, 10.0 * scale * knots[c / 100] if scale else 1.0, 100.0), 10.0)
            for c in (50, 75, 100, 150, 200)]


def test_v3_verdict_uses_per_shape_knots_and_the_unchanged_bars():
    shapes = job.F_SHAPES
    covered = [pair for s in shapes for pair in cells_for(s, 0.5)]  # measured at half the bound
    r = v1.f2_verdict(covered, None, None, v3.TARGETS, v3.knots_for)
    assert r["covered"] == 25 and r["verdict"] in ("PASS", "FAIL") and r["conditions"]["coverage"]
    over = [pair for s in shapes for pair in cells_for(s, 1.2)]  # measured above the bound
    r = v1.f2_verdict(over, None, None, v3.TARGETS, v3.knots_for)
    assert r["covered"] == 0 and r["verdict"] == "FAIL" and not r["conditions"]["coverage"]
    one, two = cells_for((768, 256), 0.5)[2][0], cells_for((2048, 576), 0.5)[2][0]
    assert v3.knots_for(one) != v3.knots_for(two)


def test_v1_and_v2_scorers_are_unchanged_by_the_optional_hook():
    assert v1.KNOTS == ((0.5, 1.000), (0.75, 1.048), (1.0, 1.261), (1.5, 1.302), (2.0, 1.020))
    assert v2.KNOTS == ((0.5, 1.0), (0.75, 1.049), (1.0, 1.357), (1.5, 1.563), (2.0, 1.418))
    pairs = [(Point("s", c, 256, 64, 100, 6.0, 100.0), 6.0) for c in (50,) * 25]
    assert v1.f2_verdict(pairs, None, v2.KNOTS, v2.TARGETS) == v1.f2_verdict(pairs, None, v2.KNOTS, v2.TARGETS, None)
