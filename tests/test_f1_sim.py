import csv
from dataclasses import asdict
import json
from statistics import median

import pytest

from enginesim import Engine
from scripts import f1_sim_open_score as scorer
from twin import f1_sim


@pytest.fixture(scope="module")
def rows():
    return f1_sim.simulate_cells(f1_sim.load_cells(), Engine())


def test_the_lock_reproduces_from_the_measured_cells(rows):
    assert len(rows) == 65
    assert json.loads(f1_sim.LOCK.read_text(encoding="utf-8")) == f1_sim.build_lock(rows, Engine())


def test_held_out_shapes_do_not_influence_their_own_correction(rows):
    shape = rows[0][0].shape
    changed = [(f1_sim.replace(cell, actual=cell.actual * 5) if cell.shape == shape else cell, raw) for cell, raw in rows]
    def corrected(data):
        return [p for cell, _, p in f1_sim.held_out(data, Engine()) if cell.shape == shape]
    assert corrected(changed) == corrected(rows)


def test_beats_v1_on_shapes_it_never_saw(rows):
    checked = f1_sim.held_out(rows, Engine())
    v2 = median(abs(p / cell.actual - 1) for cell, _, p in checked)
    v1 = median(abs(cell.v1 / cell.actual - 1) for cell, _, _ in checked)
    assert v2 < v1 / 1.5


def test_more_load_never_looks_faster():
    closed = [f1_sim.predict(1024, 256, concurrency=c).p95_s for c in (175, 350, 700)]
    arrivals = [f1_sim.predict(1024, 256, rate=rate).p95_s for rate in (1, 4, 9)]
    assert closed == sorted(closed) and arrivals == sorted(arrivals)


def test_random_arrivals_wait_less_than_a_fixed_crowd_at_the_same_throughput():
    # The closed loop makes requests finish and restart together, so they queue behind each other.
    assert f1_sim.predict(256, 64, rate=10).p95_s < f1_sim.predict(256, 64, concurrency=512).p95_s


def test_says_when_it_is_guessing():
    inside = f1_sim.predict(1024, 256, concurrency=300)
    assert inside.warnings == () and inside.low_s < inside.p95_s < inside.high_s
    assert any("prompt" in w for w in f1_sim.predict(128, 256, concurrency=1000).warnings)
    assert any("load" in w for w in f1_sim.predict(1024, 256, concurrency=20).warnings)
    assert any("overload" in w for w in f1_sim.predict(1024, 256, rate=12).warnings)
    assert not any("overload" in w for w in f1_sim.predict(1024, 256, rate=2).warnings)


@pytest.mark.parametrize("load", [{}, {"concurrency": 1, "rate": 1}, {"rate": 0}, {"rate": -1}, {"rate": float("nan")},
                                  {"concurrency": 0}, {"concurrency": -5}])
def test_refuses_a_load_that_makes_no_sense(load):
    with pytest.raises(ValueError):
        f1_sim.predict(1024, 256, **load)


def sweep(tmp_path, status="COMPLETE"):
    cells = {}
    shapes = {**scorer.SHAPES, (1024, 256): 6.35, (512, 128): 12.70}
    for (prompt, output), most in shapes.items():
        for fraction in scorer.FRACTIONS:
            key = f"p{prompt}_o{output}-rate{round(fraction * most, 2):g}-seed61"
            cells[key] = {"status": "complete", "point": f"{key}.csv"}
            if (prompt, output) not in scorer.SEALED:  # A sealed cell has no file, so opening it would fail.
                with (tmp_path / f"{key}.csv").open("w", encoding="utf-8", newline="") as file:
                    csv.writer(file).writerows([["ttft_p95_s_client"], ["2.0"]])
    manifest = {"status": status, "settings": {"tier": "G"}, "kv_cache_tokens": 443_536, "cells": cells}
    (tmp_path / "f1_grid_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return tmp_path


def test_scorer_reads_twenty_cells_and_leaves_the_sealed_ones(tmp_path):
    measured, kv_tokens = scorer.load(sweep(tmp_path))
    assert len(measured) == 20 and kv_tokens == 443_536
    def constant(seconds):
        return dict.fromkeys(measured, f1_sim.Prediction(seconds, seconds, seconds, seconds, 0, ()))
    assert scorer.score(measured, constant(2.5))["verdict"] == "PASS"
    assert scorer.score(measured, constant(2.7))["verdict"] == "FAIL"


def test_scorer_refuses_an_unfinished_run(tmp_path):
    with pytest.raises(ValueError, match="nothing is scored"):
        scorer.load(sweep(tmp_path, "INCOMPLETE"))


def test_lock_holds_every_engine_setting():
    assert set(json.loads(f1_sim.LOCK.read_text(encoding="utf-8"))["engine"]) == set(asdict(Engine()))
