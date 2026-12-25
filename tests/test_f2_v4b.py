import json
from pathlib import Path

import pytest

from b200 import f1_clean_sweep as job
from enginesim import Engine, closed_loop, measured_window, quantile
from scripts import f2_light_score as light, f2_light_study as study, f2_v4_fit as fit
from twinloop import f2_v4 as v4, f2_v4b as v4b

@pytest.fixture(autouse=True)
def nobody_else_on_the_gpu(monkeypatch):
    """The made-up sweep here has no GPU samples; tests/test_dgx_faults.py tests the check itself."""
    monkeypatch.setattr(light, "require_alone", lambda _: None)


ROOT = Path(__file__).resolve().parents[1]
CONFIG = v4.load_config()


@pytest.fixture(scope="module")
def simulated():
    """Every tier I cell as the simulator sees it."""
    cells = {}
    for cell in job.schedule(light.STARTUP_KV, "I"):
        done = measured_window(closed_loop([(cell.concurrency, *cell.shape)], Engine(), duration=240), 0, 240)
        assert len(done) >= 260  # a cell needs 200
        cells[cell.shape] = {m: quantile([getattr(r, m) for r in done], 0.95) for m in light.TARGETS}
    return cells


def test_only_the_upper_estimate_can_grow():
    for (prompt, output), clients in job.PAIRS.items():
        old, new = (rule.predict(prompt, output, clients, CONFIG) for rule in (v4, v4b))
        for m in light.TARGETS:
            assert (new[m].lower, new[m].point) == (old[m].lower, old[m].point) and new[m].upper >= old[m].upper


def test_one_more_token_breaks_a_v4_pass_that_v4b_does_not_give():
    engine = Engine()
    done = measured_window(closed_loop([(87, 1532, 325)], engine, duration=240), 0, 240)
    real = quantile([r.itl for r in done], 0.95)
    old, new = (rule.predict(1531, 325, 87, CONFIG)["itl"] for rule in (v4, v4b))
    assert real > 0.1 and v4.judge(old, 0.1) == "PASS" and v4.judge(new, 0.1) == "BORDERLINE"


def test_plan_pairs_differ_by_one_token_and_use_new_shapes():
    cells = job.schedule(443_536, "I")
    earlier = {c.shape for t in "ABCDEFGH" for c in job.schedule(443_536, t)}
    assert len(cells) == 16 and not earlier & {c.shape for c in cells} and max(c.ratio for c in cells) < 0.49
    assert {c.shape for c in cells} == {(p + extra, o) for p, o in job.PAIRS for extra in (0, 1)}
    assert set(light.SLOWER) < set(job.PAIRS)
    assert light.table(CONFIG) in (ROOT / "docs/evidence/f2_light_prereg.md").read_text(encoding="utf-8")


def test_scorer_passes_the_simulated_run_and_fails_the_ways_it_can_be_wrong(simulated):
    good = light.verdict(simulated, CONFIG)
    assert good["verdict"] == "PASS" and good["rules"]["v4b"]["covered"] == 32 and good["rules"]["v4"]["covered"] < 32
    slow = {s: {m: x * 3 for m, x in v.items()} for s, v in simulated.items()}
    assert not light.verdict(slow, CONFIG)["conditions"]["covered"]
    no_effect = {s: simulated[s if s in job.PAIRS else (s[0] - 1, s[1])] for s in simulated}
    assert light.verdict(no_effect, CONFIG)["conditions"] == {"effect_is_real": False, "covered": True, "no_wrong_pass": True}


def test_scorer_reads_only_a_complete_sweep(tmp_path, simulated):
    cells = {}
    for c in job.schedule(light.STARTUP_KV, "I"):
        cells[c.key] = {"shape": list(c.shape), "concurrency": c.concurrency, "status": "complete", "point": f"{c.key}.csv"}
        (tmp_path / f"{c.key}.csv").write_text("valid,ttft_p95_s_client,itl_p95_s_client\n"
                                               f"True,{simulated[c.shape]['ttft']},{simulated[c.shape]['itl']}\n", encoding="utf-8")
    manifest = {"status": "COMPLETE", "settings": {"tier": "I"}, "kv_cache_tokens": light.STARTUP_KV, "cells": cells}
    path = tmp_path / "f1_grid_manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert light.main([str(tmp_path), "--json-out", str(tmp_path / "out.json")]) == 0
    for change in ({"status": "INCOMPLETE"}, {"settings": {"tier": "H"}}, {"cells": dict(list(cells.items())[1:])}):
        path.write_text(json.dumps({**manifest, **change}), encoding="utf-8")
        with pytest.raises(ValueError, match="COMPLETE"):
            light.load(tmp_path)


def test_scorer_refuses_a_run_that_someone_else_may_have_disturbed(tmp_path, monkeypatch, simulated):
    def refuse(_):
        raise ValueError("NOT CONFIRMED")
    test_scorer_reads_only_a_complete_sweep(tmp_path, simulated)
    path = tmp_path / "f1_grid_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["cells"] = {c.key: {"shape": list(c.shape), "concurrency": c.concurrency, "status": "complete", "point": f"{c.key}.csv"}
                         for c in job.schedule(light.STARTUP_KV, "I")}
    path.write_text(json.dumps(manifest), encoding="utf-8")
    light.load(tmp_path)
    monkeypatch.setattr(light, "require_alone", refuse)
    with pytest.raises(ValueError, match="NOT CONFIRMED"):
        light.load(tmp_path)


def test_the_upper_margin_of_v4_comes_from_disturbed_cells_only():
    cells = study.undisturbed_cells()
    assert len(cells) == 47 and fit.margins(cells, "ttft") == [0.929, 1.0]
    checked = fit.left_out(cells, "ttft", fit.GRID)
    assert (checked["covered"], checked["wrong_pass"], checked["wrong_risky"], checked["borderline_share"]) == (47, 0, 0, 0.1245)
