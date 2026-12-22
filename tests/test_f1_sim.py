import math
from statistics import median

import numpy as np
import pytest

from enginesim import Engine
from scripts import f1_sim_band_score as scorer
from twin import f1_sim


@pytest.fixture(scope="module")
def rows():
    return f1_sim.simulate_cells(f1_sim.load_cells(), Engine())


def test_band_and_error_match_the_measured_cells(rows):
    ratios = [cell.actual / simulated for cell, simulated in rows]
    assert len(rows) == 65
    assert np.quantile(ratios, (0.05, 0.95)) == pytest.approx(f1_sim.BAND, abs=0.01)
    assert median(abs(s / cell.actual - 1) for cell, s in rows) < median(abs(cell.v1 / cell.actual - 1) for cell, _ in rows) / 3


def test_more_load_never_looks_faster():
    closed = [f1_sim.predict(1024, 256, concurrency=c).p95_s for c in (175, 350, 700)]
    arrivals = [f1_sim.predict(1024, 256, rate=rate).p95_s for rate in (1, 4, 9)]
    assert closed == sorted(closed) and arrivals == sorted(arrivals)


def test_says_when_it_is_guessing():
    inside = f1_sim.predict(1024, 256, concurrency=300)
    assert inside.warnings == () and inside.low_s < inside.p95_s < inside.high_s
    assert any("prompt" in w for w in f1_sim.predict(128, 256, concurrency=1000).warnings)
    assert any("load" in w for w in f1_sim.predict(1024, 256, concurrency=20).warnings)
    assert any("overload:" in w for w in f1_sim.predict(1024, 256, rate=12).warnings)
    assert any("edge" in w or "overload:" in w for w in f1_sim.predict(256, 512, rate=7.46).warnings)
    assert not any("overload" in w for w in f1_sim.predict(1024, 256, rate=2).warnings)


@pytest.mark.parametrize("load", [{}, {"concurrency": 1, "rate": 1}, {"rate": 0}, {"rate": -1}, {"rate": math.nan},
                                  {"concurrency": 0}, {"concurrency": -5}])
def test_refuses_a_load_that_makes_no_sense(load):
    with pytest.raises(ValueError):
        f1_sim.predict(1024, 256, **load)


@pytest.mark.parametrize(("measured", "verdict"), [(1.0, "PASS"), (3.0, "FAIL")])
def test_band_verdict(measured, verdict):
    cells = [{"shape": (1024, 448), "level": 151, "actual_p95_s": measured * f1_sim.predict(1024, 448, concurrency=151).p95_s}] * 25
    assert scorer.score({"tier": "F", "cells": cells}, 443_536)["verdict"] == verdict


def test_capacity_is_the_last_rate_that_meets_the_target():
    rate = f1_sim.capacity(1024, 256, 3)
    assert f1_sim.predict(1024, 256, rate=rate).high_s <= 3
    assert f1_sim.predict(1024, 256, rate=rate * 1.1).high_s > 3
    assert f1_sim.capacity(1024, 256, 0.001) == 0
    with pytest.raises(ValueError):
        f1_sim.capacity(1024, 256, 0)
