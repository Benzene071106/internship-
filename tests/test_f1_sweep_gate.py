import pytest

from eval.f1_sweep_gate import audit, scored_metric, screen_historical_sweep


def point(concurrency, *, valid=True, cap=300):
    return {"concurrency": str(concurrency), "kv_capacity_seqs": str(cap), "valid": str(valid),
            "out_tok_per_s_server": "100", "ttft_p95_s_client": "1"}


def test_historical_screening_excludes_two_suspect_levels_even_if_marked_valid():
    steady = point(192)
    raw = {"p2048_o64": [steady, point(256), point(384), point(512), point(16, valid=False)],
           "p256_o64": [point(256)]}
    eligible, exclusions = screen_historical_sweep(raw)
    assert eligible == {"p2048_o64": [steady], "p256_o64": raw["p256_o64"]}
    assert [(row["concurrency"], row["reason"]) for row in exclusions] == [
        (256, "suspect shared GPU point; require clean repeat"),
        (384, "suspect shared GPU point; require clean repeat"),
        (512, "beyond KV capacity"), (16, "invalid measurement")]
    assert len(raw["p2048_o64"]) == 5


def test_loso_fit_and_prediction_exclude_suspect_points_and_own_shape():
    def fit(rows, shape):
        assert all(row["concurrency"] != "384" for row in rows)
        if shape == "p2048_o64":
            assert [row["concurrency"] for row in rows] == ["192"]
        return shape

    def predict(shape, rows):
        assert all(row["concurrency"] != "384" for row in rows)
        return [{"pred_out_tok_per_s": 150, "pred_ttft_p95_s": 1.1} for row in rows]

    data = {"p2048_o64": [point(192), point(256), point(384)], "p256_o64": [point(64)]}
    result = audit(data, fit_shape=fit, predict=predict)
    assert result["folds"]["p2048_o64"]["training_shapes"] == ["p256_o64"]
    assert result["folds"]["p256_o64"]["training_shapes"] == ["p2048_o64"]
    assert result["overall"]["throughput"]["samples"] == 2
    assert result["overall"]["throughput"]["median_ape"] == pytest.approx(0.5)
    assert result["overall"]["client_ttft"]["status"] == "PASS"
    assert result["verdict"] == "FAIL"


@pytest.mark.parametrize(("pair", "status"), [
    ((100, 130), "PASS"), ((100, 131), "FAIL"), ((100, None), "INCONCLUSIVE"),
    ((0, 50), "INCONCLUSIVE"), ((100, -1), "FAIL"),
])
def test_gate_boundary_unscorable_and_nonphysical(pair, status):
    assert scored_metric([pair])["status"] == status
