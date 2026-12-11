from dataclasses import replace
import pytest

from twin import f1_validation as audit
from twin.f1_curves import evaluate_shapes, fit_shape_rows


def rows():
    raw = {}
    for p, o, cap in ((256, 64, 1492), (256, 512, 622), (2048, 64, 226), (2048, 512, 187)):
        shape = f"p{p}_o{o}"
        raw[shape] = [
            {"concurrency": str(c), "prompt_len": str(p), "max_tokens": str(o),
             "kv_capacity_seqs": str(cap), "ttft_p95_s_client": str(1 + c / cap),
             "out_tok_per_s_server": str(o * 4), "valid": "True",
             "beyond_kv_capacity": str(c > cap)}
            for c in (16, 128, 192, 256, 384, 512)
        ]
    return raw


def test_suspects_leave_fit_calibration_and_score_but_enter_plot_input():
    raw = rows()
    points, excluded, suspect = audit.screen(raw)
    assert {(s, int(c)) for s, c, _ in excluded} == {("p2048_o64", 256), ("p2048_o64", 384)}
    assert {(s, int(row["concurrency"])) for s, row in suspect} == audit.SUSPECT_POINTS
    scored, _ = audit.evaluate(points, (audit.BASELINE,))
    assert len(scored) == len(points) == 22
    assert all((r.point.shape, r.point.c) not in audit.SUSPECT_POINTS for r in scored)
    assert any(r.point.shape == "p2048_o64" and r.point.c == 512 for r in scored)

    perturbed = rows()
    for row in perturbed["p2048_o64"]:
        if int(row["concurrency"]) in (256, 384):
            row["ttft_p95_s_client"] = "1000000"
    other, _, _ = audit.screen(perturbed)
    assert points == other
    original = fit_shape_rows(raw["p2048_o64"], "p2048_o64")
    assert original["n_total"] == 4 and original["n_beyond"] == 1
    assert original == fit_shape_rows(perturbed["p2048_o64"], "p2048_o64")
    assert evaluate_shapes(raw) == evaluate_shapes(perturbed)


def test_gate_fixed_at_30_percent_with_no_config_override(tmp_path):
    config = tmp_path / "overrides.yaml"
    config.write_text("ttft_gate: 1.0\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="2"):
        audit.main(["--report-out", str(tmp_path / "out"), "--config", str(config)])
    with pytest.raises(SystemExit, match="2"):
        audit.main(["--report-out", str(tmp_path / "out"), "--ttft-gate", "1.0"])
    assert audit.ttft_verdict([0.29, 0.30, 1.0]) == "PASS"
    assert audit.ttft_verdict([0.29, 0.30001, 1.0]) == "FAIL"
    assert audit.ttft_verdict([0.1, float("nan")]) == "INCONCLUSIVE"


def test_outer_shape_measurements_cannot_change_its_fit_selection_or_band():
    points, _, _ = audit.screen(rows())
    hold = "p2048_o512"
    versions = (points, tuple(replace(p, ttft=2 * p.ttft, tput=999 * p.tput)
                             if p.shape == hold else p for p in points))
    outs = []
    for version in versions:
        result, choices = audit.evaluate(version, ("kv-pchip-queue", "shape-log-queue"))
        predictions = [(r.estimate, r.low, r.high) for r in result if r.point.shape == hold]
        outs.append((choices[hold], predictions))
    assert outs[0] == outs[1]


def test_id_holdout_omits_all_repeats_for_the_target_level():
    points, _, _ = audit.screen(rows())
    target = points[0]
    other = replace(target, ttft=target.ttft * 12)
    result, _ = audit.evaluate(points + (other,), (audit.BASELINE,), by_level=True)
    pair = [r for r in result if (r.point.shape, r.point.c) == (target.shape, target.c)]
    assert len(pair) == 2
    assert pair[0].estimate == pair[1].estimate
    assert pair[0].error != pair[1].error


def test_monotone_pchip_clips_and_pools_conflicting_duplicate_loads():
    curve = audit.monotone_curve([1, 1, 2, 3], [2, 4, 1, 7])
    scores = [curve(i / 10) for i in range(41)]
    assert scores == sorted(scores)
    assert curve(0) == pytest.approx(7 / 3)
    assert curve(4) == pytest.approx(7)


def test_headline_always_keeps_overall_and_knee_metrics_together():
    p = audit.Point("example", 100, 256, 64, 100, 10, 200)
    rows = [
        audit.Result(p, 14, 11, 20),
        audit.Result(replace(p, c=200), 12, 8, 16),
        audit.Result(replace(p, c=25), 11, 8, 13),
    ]
    (fixed, headline, _), official = audit.report_header(rows)
    assert official == "PASS" and fixed.startswith("**Fixed gate:")
    assert "overall median APE **20.00%**" in headline
    assert "knee median APE **30.00%**" in headline
    assert "knee interval coverage **50.0%**" in headline
    assert len(headline.splitlines()) == 1


def test_aggregate_pass_cannot_produce_positive_readout_above_knee_limit():
    p = audit.Point("example", 100, 256, 64, 100, 10, 200)
    rows = [
        audit.Result(p, 14, 8, 16),
        audit.Result(replace(p, c=25), 11, 8, 16),
        audit.Result(replace(p, c=16), 11, 8, 16),
    ]
    (fixed, _, review), official = audit.report_header(rows)
    assert official == "PASS" and "10.00%" in fixed
    assert "**Knee-aware readout: NOT DECISIVE.**" in review
    assert audit.review_verdict("PASS", 0.30) == "PASS"
    assert audit.review_verdict("PASS", 0.300001) == "NOT DECISIVE"
    assert audit.review_verdict("PASS", float("nan")) == "NOT DECISIVE"
    assert audit.review_verdict("FAIL", 0.20) == "FAIL"
