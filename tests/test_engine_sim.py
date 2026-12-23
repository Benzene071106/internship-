import csv
import json
import math
from pathlib import Path
import random
from statistics import median

import pytest

from enginesim import Engine, Request, closed_loop, measured_window, quantile, simulate
from enginesim.core import Trace
from scripts import engine_sim_score as scorer

ROOT = Path(__file__).resolve().parents[1]
FLAT = Engine(ingest_s=0, ingest_token_s=0)

@pytest.fixture(autouse=True)
def alone_on_the_gpu(monkeypatch):
    """That check has its own tests in test_dgx_faults.py."""
    monkeypatch.setattr(scorer, "require_alone", lambda _: None)



def test_one_request_takes_one_prompt_step_and_one_step_per_further_token():
    result, = simulate([Request(1.0, 100, 3)], FLAT)
    prompt = FLAT.step_time(100, 0, 0)
    assert result.ttft == pytest.approx(prompt)
    assert result.e2e == pytest.approx(prompt + FLAT.step_time(0, 1, 100) + FLAT.step_time(0, 1, 101))


def test_a_long_prompt_is_read_in_chunks():
    trace = Trace()
    simulate([Request(0, 20_000, 1)], FLAT, trace=trace)
    assert [step[2] for step in trace.steps] == [8192, 8192, 3616]


def test_unaligned_steps_are_slow_only_above_the_compiled_sizes():
    assert FLAT.step_time(5437, 0, 0) > 2.5 * FLAT.step_time(5436, 0, 0)
    assert FLAT.step_time(287, 0, 0) == pytest.approx(FLAT.step_time(288, 0, 0), rel=0.01)


def test_cached_prompt_tokens_cost_no_time():
    cold, = simulate([Request(0, 4096, 1)], FLAT)
    warm, = simulate([Request(0, 4096, 1, cached=4000)], FLAT)
    assert warm.ttft < cold.ttft / 4


def test_sequence_limit_and_order():
    results = simulate([Request(0, 64, 8, str(i)) for i in range(6)], Engine(max_num_seqs=2))
    assert [r.request.tenant for r in sorted(results, key=lambda r: r.first_token)] == list("012345")
    assert results[2].first_token > results[0].finish


@pytest.mark.parametrize("seed", range(40))
def test_random_loads_finish_and_never_break_a_limit(seed):
    rnd = random.Random(seed)
    engine = Engine(kv_tokens=rnd.choice((4096, 16_384, 60_000)), max_num_seqs=rnd.choice((3, 40, 2048)),
                    batch_tokens=rnd.choice((512, 2048, 8192)))
    requests = [Request(rnd.uniform(0, 5), rnd.randint(1, 2000), rnd.randint(1, 600), str(i))
                for i in range(rnd.choice((1, 30, 200)))]
    trace = Trace()
    results = simulate(requests, engine, trace=trace)
    assert sorted(r.request.tenant for r in results) == sorted(r.tenant for r in requests)
    for r in results:
        assert r.request.arrival <= r.admitted < r.first_token <= r.finish < math.inf
    for _, seconds, read, generating, running, _, blocks in trace.steps:
        assert seconds > 0 and read + generating <= max(engine.batch_tokens, engine.max_num_seqs)
        assert running <= engine.max_num_seqs and 0 <= blocks <= engine.kv_tokens // engine.block
    if not any(r.preemptions for r in results):
        assert sum(step[2] for step in trace.steps) == sum(r.prompt for r in requests)


def test_too_large_or_empty_requests_are_refused():
    with pytest.raises(ValueError):
        simulate([Request(0, 5000, 10)], Engine(kv_tokens=4096))
    with pytest.raises(ValueError):
        simulate([Request(0, 0, 10)])


def test_closed_loop_keeps_the_clients_busy_and_repeats_exactly():
    first, second = (closed_loop([(20, 256, 64, "a"), (5, 1024, 32, "b")], duration=20) for _ in range(2))
    assert [r.finish for r in first] == [r.finish for r in second]
    assert {r.request.tenant for r in first} == {"a", "b"}
    assert all(r.request.arrival < 20 for r in measured_window(first, 0, 20))


def test_error_on_the_65_committed_cells():
    cells = {}
    with (ROOT / "docs/evidence/f2_v3_dev_cells.csv").open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            shape = tuple(int(part[1:]) for part in row["shape"].split("_"))
            cells.setdefault((shape, int(row["c"])), []).append(float(row["actual_p95_s"]))
    errors = [abs(scorer.closed(shape, c, scorer.STARTUP_KV) / (sum(v) / len(v)) - 1) for (shape, c), v in cells.items()]
    assert len(errors) == 65 and median(errors) < 0.045


def _sweep(tmp_path, tier, scale):
    recorded = {}
    rows = list(scorer.cells(tier, scorer.STARTUP_KV))
    if tier == "G":
        rows.append(((1024, 256), 0.2, 1.27, None))
    for i, (shape, _, level, predicted) in enumerate(rows):
        if predicted is not None:
            (tmp_path / f"{i}.csv").write_text(f"ttft_p95_s_client\n{predicted * scale}\n", encoding="utf-8")
        recorded[str(i)] = {"shape": shape, "concurrency": level, "rate": level, "status": "complete", "point": f"{i}.csv"}
    (tmp_path / "f1_grid_manifest.json").write_text(json.dumps(
        {"status": "COMPLETE", "settings": {"tier": tier}, "kv_cache_tokens": scorer.STARTUP_KV, "cells": recorded}), encoding="utf-8")


@pytest.mark.parametrize("tier, scale, verdict", [("F", 1.05, "PASS"), ("F", 1.3, "FAIL"), ("G", 1.1, "PASS"), ("G", 1.5, "FAIL")])
def test_scorer_verdict_and_sealed_cells_stay_closed(tmp_path, tier, scale, verdict):
    _sweep(tmp_path, tier, scale)  # the sealed cell has no file: opening it would raise
    result = scorer.score(tmp_path)
    assert result["verdict"] == verdict and len(result["cells"]) == {"F": 25, "G": 20}[tier]
    assert result["median_ape"] == pytest.approx(abs(1 / scale - 1))


def test_scorer_refuses_an_unfinished_sweep(tmp_path):
    _sweep(tmp_path, "F", 1)
    manifest = json.loads((tmp_path / "f1_grid_manifest.json").read_text(encoding="utf-8"))
    (tmp_path / "f1_grid_manifest.json").write_text(json.dumps({**manifest, "status": "INCOMPLETE"}), encoding="utf-8")
    with pytest.raises(ValueError):
        scorer.score(tmp_path)
