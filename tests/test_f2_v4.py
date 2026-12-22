import json
from pathlib import Path

import pytest

from b200 import f1_clean_sweep as job
from scripts import f2_gate, f2_light_score as light, f2_rate_score as arrivals, f2_v4_fit as fit, f2_v4_score as score
from twinloop import f2_v4 as v4
from twinloop.audit import SQLiteAuditStore
from twinloop.mechanism import Mechanism

ROOT = Path(__file__).resolve().parents[1]
SERVING = json.loads((ROOT / "configs/serving_b200.json").read_text(encoding="utf-8"))
CONFIG = v4.load_config()


def evaluate(tmp_path, shape=(256, 512), concurrency=16, group="ChatGPT-API log", config=None, load=None, **serving):
    path = v4.CONFIG
    if config:
        path = tmp_path / "f2_v4.json"
        path.write_text(json.dumps({**CONFIG, **config}), encoding="utf-8")
    return v4.evaluate({"shape": list(shape), "group": group, "serving": {**SERVING, **serving}, **(load or {"concurrency": concurrency})},
                       mechanism=Mechanism.from_config(SERVING), slo_path=ROOT / "configs/slos.yaml",
                       gate_path=ROOT / "configs/f1_gate_state.json", audit=SQLiteAuditStore(tmp_path / "audit.sqlite"),
                       config_path=path)


def test_committed_margins_are_reproduced_and_cover_every_cell_they_came_from():
    clean = fit.clean_cells()
    assert len(clean) == 65 and fit.margins(clean, "ttft") == CONFIG["margins"]["measured"]["ttft"]
    low, high = CONFIG["margins"]["measured"]["ttft"]
    assert all(r["ttft"].lower * low <= m["ttft"] <= r["ttft"].upper * high for _, _, m, r in clean)
    checked = fit.left_out(clean, "ttft", fit.GRID)
    assert (checked["covered"], checked["wrong_pass"], checked["wrong_risky"]) == (64, 0, 0)
    assert checked["borderline_share"] < 0.2


def test_judge_answers_borderline_when_the_target_is_inside_the_range():
    estimate = v4.Range(8.0, 9.0, 12.0)
    assert [v4.judge(estimate, t) for t in (12.0, 11.9, 8.0, 7.9)] == ["PASS", "BORDERLINE", "BORDERLINE", "RISKY"]
    assert v4.overall(["PASS", "BORDERLINE"]) == "BORDERLINE" and v4.overall(["BORDERLINE", "RISKY"]) == "RISKY"


def test_safe_change_passes_only_after_the_gpu_test(tmp_path):
    waiting = evaluate(tmp_path, config={"status": "CANDIDATE"})
    assert waiting["verdict"] == "UNKNOWN" and "GPU test" in waiting["reason"]
    assert evaluate(tmp_path, config={"status": "PASS"})["verdict"] == "PASS"
    assert evaluate(tmp_path, config={"status": "FAIL"})["verdict"] == "BLOCK"


def test_shape_never_measured_gets_an_answer_and_a_safe_alternative(tmp_path):
    result = evaluate(tmp_path, (1024, 256), 400)
    assert result["verdict"] == "RISKY" and "TTFT" in result["reason"]
    safe = result["highest_safe_load"]
    assert 0 < safe < 400
    assert evaluate(tmp_path, (1024, 256), safe, config={"status": "PASS"})["verdict"] == "PASS"


def test_token_latency_alone_can_fail_a_change(tmp_path):
    result = evaluate(tmp_path, (2048, 64), 32)
    assert result["checks"]["itl"]["verdict"] == "RISKY" and result["checks"]["ttft"]["verdict"] != "RISKY"
    assert result["verdict"] == "RISKY" and "ITL" in result["reason"]


def test_a_nearby_cliff_widens_the_range():
    """Five percent more load on (384, 640) at 650 clients multiplies the simulated TTFT; the range must show it."""
    r = v4.raw(384, 640, 650, v4.Engine())["ttft"]
    assert r.upper > 2 * r.point


@pytest.mark.parametrize("shape,concurrency", [((4096, 64), 8), ((255, 64), 8), ((256, 641), 8), ((256, 64), 2049), ((2048, 640), 400)])
def test_outside_the_measured_region_is_unknown(tmp_path, shape, concurrency):
    result = evaluate(tmp_path, shape, concurrency)
    assert result["verdict"] == "UNKNOWN" and "measured" in result["reason"] and not result["checks"]


@pytest.mark.parametrize("change", [{"concurrency": 0}, {"concurrency": True}, {"shape": (256,)}, {"group": "nobody"}])
def test_bad_input_is_unknown_never_pass(tmp_path, change):
    result = evaluate(tmp_path, config={"status": "PASS"}, **change)
    assert result["verdict"] == "UNKNOWN" and "unavailable" in result["reason"]


def test_another_server_configuration_is_blocked(tmp_path):
    assert evaluate(tmp_path, max_num_batched_tokens=4096)["verdict"] == "BLOCK"


def test_a_changed_simulator_stops_the_rule(tmp_path):
    result = evaluate(tmp_path, config={"status": "PASS", "engine": {**CONFIG["engine"], "step_s": 0.001}})
    assert result["verdict"] == "UNKNOWN" and "simulator changed" in result["reason"]


def test_gate_uses_v4_only_when_asked(tmp_path, capsys):
    path = tmp_path / "change.json"
    path.write_text(json.dumps({"shape": [1024, 256], "concurrency": 400, "group": "ChatGPT-API log", "serving": SERVING}), encoding="utf-8")
    audit = ["--audit", str(tmp_path / "audit.sqlite")]
    f2_gate.main([str(path), *audit])
    assert "locked F1 model" in capsys.readouterr().out
    assert f2_gate.main([str(path), *audit, "--rule", "v4"]) == 1
    assert "highest safe concurrency found" in capsys.readouterr().out
    assert [r.payload.get("rule") for r in SQLiteAuditStore(tmp_path / "audit.sqlite").query()] == [None, "f2-v4"]
    assert f2_gate.main([*audit, "--rule", "v4"]) == 0


def test_preregistered_predictions_match_the_code():
    text = (ROOT / "docs/evidence/f2_v4_prereg.md").read_text(encoding="utf-8")
    rows = [f"| {p} | {o} | {load} | {c} | {e.lower:.2f} | {e.point:.2f} | {e.upper:.2f} |" for (p, o), load, c, e in score.plan(CONFIG)]
    assert len(rows) == 25 and all(row in text for row in rows)


def rows_with(actual):
    return [(shape, c, load, actual(e), e) for shape, load, c, e in score.plan(CONFIG)]


def test_scorer_passes_good_cells_and_fails_bad_ones():
    good = score.verdict(rows_with(lambda e: e.point))
    assert good["verdict"] == "PASS" and good["covered"] == 25 and good["wrong_pass"] == 0
    slow = score.verdict(rows_with(lambda e: e.upper * 1.3))
    assert slow["verdict"] == "FAIL" and not slow["conditions"]["covered"] and not slow["conditions"]["no_wrong_pass"]
    fast = score.verdict(rows_with(lambda e: e.lower * 0.3))
    assert fast["verdict"] == "FAIL" and not fast["conditions"]["accurate_when_decided"]
    with pytest.raises(ValueError):
        score.verdict(rows_with(lambda e: e.point)[:24])


def light_cells(scale=1.0):
    return [(c.shape, c.concurrency, {m: r.point * scale for m, r in raw.items()}, raw)
            for c in light.schedule(light.STARTUP_KV, "H")
            for raw in [v4.raw(*c.shape, c.concurrency, v4.Engine())]]


def test_light_load_plan_uses_new_shapes_below_half_capacity():
    cells = job.schedule(443_536, "H")
    planned = {s for t in "ABCDEF" for s in [c.shape for c in job.schedule(443_536, t)]}
    assert len(cells) == 30 and {c.shape for c in cells} == set(job.H_SHAPES) and not planned & set(job.H_SHAPES)
    assert max(c.ratio for c in cells) == 0.4 and set(light.CALIBRATE).isdisjoint(light.TEST)
    text = (ROOT / "docs/evidence/f2_light_prereg.md").read_text(encoding="utf-8")
    for shape, clients, measured, _ in light_cells():
        assert f"| {clients} | {'sets margins' if shape in light.CALIBRATE else 'test'} | {measured['ttft']:.2f} | {measured['itl'] * 1000:.0f} |" in text


def test_light_load_scorer():
    good = light.verdict(light_cells())
    assert good["verdict"] == "PASS" and good["covered"] == 30 and good["wrong_pass"] == 0
    bad = [(s, c, {m: v * (3 if s in light.TEST else 1) for m, v in measured.items()}, raw) for s, c, measured, raw in light_cells()]
    assert light.verdict(bad)["verdict"] == "FAIL"


def test_light_load_reads_only_a_complete_sweep(tmp_path):
    cells = {}
    for shape, level, measured, _ in light_cells():
        name = f"p{shape[0]}_o{shape[1]}-c{level}"
        cells[name] = {"shape": list(shape), "concurrency": level, "status": "complete", "point": f"{name}.csv"}
        (tmp_path / f"{name}.csv").write_text("valid,prompt_len,max_tokens,concurrency,ttft_p95_s_client,itl_p95_s_client\n"
                                              f"True,{shape[0]},{shape[1]},{level},{measured['ttft']},{measured['itl']}\n", encoding="utf-8")
    manifest = {"status": "COMPLETE", "settings": {"tier": "H"}, "kv_cache_tokens": 443_536, "cells": cells}
    path = tmp_path / "f1_grid_manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert light.main([str(tmp_path), "--json-out", str(tmp_path / "out.json")]) == 0
    path.write_text(json.dumps({**manifest, "status": "INCOMPLETE"}), encoding="utf-8")
    with pytest.raises(ValueError, match="COMPLETE"):
        light.load(tmp_path)


def test_random_arrivals_are_judged_by_rate(tmp_path):
    safe = evaluate(tmp_path, (256, 64), load={"rate_per_s": 5.0}, config={"status": "PASS"})
    assert safe["verdict"] == "PASS"
    risky = evaluate(tmp_path, (256, 512), load={"rate_per_s": 11}, config={"status": "PASS"})
    assert risky["verdict"] == "RISKY" and "highest safe rate" in risky["reason"] and 0 < risky["highest_safe_load"] < 11
    edge = v4.raw_random(256, 512, 7.46, v4.Engine())["ttft"]
    assert edge.upper > 50 * edge.lower  # at the edge of capacity one arrival seed queues and another does not


@pytest.mark.parametrize("load", [{"rate_per_s": 0}, {"rate_per_s": True}, {"rate_per_s": 31},
                                  {"rate_per_s": 5, "concurrency": 5}, {"group": "ChatGPT-API log"}])
def test_bad_rates_are_unknown(tmp_path, load):
    assert evaluate(tmp_path, load=load, config={"status": "PASS"})["verdict"] == "UNKNOWN"


def test_gate_reports_nan_as_unreadable(tmp_path, capsys):
    path = tmp_path / "nan.json"
    path.write_text('{"shape": [256, 64], "rate_per_s": NaN}', encoding="utf-8")
    assert f2_gate.main([str(path), "--audit", str(tmp_path / "audit.sqlite"), "--rule", "v4"]) == 1
    assert "NaN is not a number" in capsys.readouterr().out


def random_cells(scale=1.0):
    return [(shape, rate, {m: r.point * scale for m, r in raw.items()}, raw) for shape, rate, raw in arrivals.plan()]


def test_random_arrival_plan_and_scorer():
    text = (ROOT / "docs/evidence/f2_rate_prereg.md").read_text(encoding="utf-8")
    assert all(line in text for line in arrivals.table().splitlines())
    assert arrivals.verdict(random_cells(), CONFIG)["verdict"] == "PASS"
    assert arrivals.verdict(random_cells(4), CONFIG)["verdict"] == "FAIL"
