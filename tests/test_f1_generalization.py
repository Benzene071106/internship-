import copy
import math

import pytest

from eval.f1_sweep_gate import audit
from twin.f1_curves import (
    exclusion_reason, fit_shape_rows, fit_response_rows, predict_response_rows, predict_rows,
)


def synthetic():
    shapes = {}
    for p in (256, 2048):
        for o in (64, 512):
            rows = []
            for c in (16, 32, 64, 128, 192):
                kv = 477504 / (p + o)
                demand = .001*p + .02*o + .0001*c*p + .0002*c*o
                ttft = math.exp(-4 + .2*math.log(c) + .4*math.log(p)
                                + .1*math.log(o) + .3*math.log1p(c/kv))
                rows.append(dict(concurrency=c, prompt_len=p, max_tokens=o,
                                 kv_capacity_seqs=kv, out_tok_per_s_server=c*o/demand,
                                 ttft_p95_s_client=ttft, valid=True))
            shapes[f"p{p}_o{o}"] = rows
    return shapes


@pytest.mark.parametrize("c", [256, 384])
def test_production_excludes_suspect_even_valid_and_without_shape_columns(c):
    rows = synthetic()["p2048_o64"]
    bad = dict(rows[0], concurrency=c, out_tok_per_s_server=1e20, ttft_p95_s_client=1e20)
    expected = fit_shape_rows(rows, "p2048_o64")
    for use_metadata in (True, False):
        extra = dict(bad)
        if not use_metadata:
            extra.pop("prompt_len")
            extra.pop("max_tokens")
        result = fit_shape_rows(rows + [extra], "p2048_o64")
        assert result["n_excluded"] == 1
        assert "suspect" in result["exclusions"][0]["reason"]
        for key in ("tput_pre", "ttft_pre", "tput_post", "ttft_post"):
            assert result[key] == expected[key]


@pytest.mark.parametrize("change", [{"valid": False}, {"invalid_reason": "not drained"}, {"part": "heldout"}])
def test_production_rejects_invalid_fit_rows(change):
    row = dict(synthetic()["p256_o64"][0], **change)
    assert exclusion_reason(row)


def test_clean_other_shapes_and_beyond_rows_not_confused_with_suspect():
    row = dict(synthetic()["p256_o64"][0], concurrency=256)
    assert exclusion_reason(row) is None
    row = dict(synthetic()["p2048_o64"][0], concurrency=512)
    assert exclusion_reason(row) is None
    fit = fit_shape_rows([row], "p2048_o64")
    assert fit["n_beyond"] == 1  # retains separate descriptive post-KV curve
    model = fit_response_rows(synthetic())
    assert math.isnan(predict_response_rows(model, [row])[0]["pred_out_tok_per_s"])


def test_loso_recovers_synthetic_service_law_without_held_shape():
    rows = synthetic()
    snapshot = copy.deepcopy(rows)
    report = audit(rows, fit_shape=fit_shape_rows, predict=predict_rows,
                   fit_cross=fit_response_rows, predict_cross=predict_response_rows)
    assert report["verdict"] == "PASS"
    for shape, fold in report["folds"].items():
        assert shape not in fold["training_shapes"]
        for metric in fold["metrics"].values():
            assert metric["median_ape"] < 1e-10
    assert rows == snapshot


def test_prediction_does_not_read_test_outcomes_or_gpu_telemetry():
    rows = synthetic()
    test = rows.pop("p2048_o512")
    model = fit_response_rows(rows)
    expected = predict_response_rows(model, test)
    mutated = [dict(r, out_tok_per_s_server=1e99, ttft_p95_s_client=1e99,
                    running_avg=1e99, gpu_util_avg=0) for r in test]
    assert predict_response_rows(model, mutated) == expected


def test_suspect_outcomes_cannot_change_cross_fit():
    rows = synthetic()
    expected = fit_response_rows(rows)
    rows["p2048_o64"].extend(dict(rows["p2048_o64"][0], concurrency=c,
                                     out_tok_per_s_server=1e99) for c in (256, 384))
    assert fit_response_rows(rows) == expected


def test_insufficient_shape_coverage_returns_unknown_and_invalid_inputs_refused():
    row = synthetic()["p256_o64"][0]
    fit = fit_response_rows({"one": [row]})
    assert fit["throughput"] is None and fit["ttft"] is None
    with pytest.raises(ValueError, match="positive finite"):
        predict_response_rows(fit, [dict(row, prompt_len=0)])


def test_production_evaluation_reports_pre_kv_gate_and_exclusions():
    from twin.f1_curves import evaluate_shapes
    rows = synthetic()
    rows["p2048_o64"].append(dict(rows["p2048_o64"][0], concurrency=256))
    result = evaluate_shapes(rows)
    assert result["fits"]["p2048_o64"]["n_excluded"] == 1
    for shape, fold in result["loso"].items():
        assert shape not in fold["training_shapes"]
        for metric in ("throughput", "client_ttft"):
            assert fold[metric]["status"] == "PASS"
            assert fold[metric]["limit"] == .30
            assert fold[metric]["scored"] == fold[metric]["eligible"]
