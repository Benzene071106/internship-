import json

import pytest

from eval.openloop_validate import Observation, load_observations, validate
from twinloop import openloop


class Curve:
    def __init__(self, cap=1, tokens_per_second=1):
        self.cap = cap
        self.tokens_per_second = tokens_per_second

    def kv_capacity(self, shape):
        return self.cap

    def predict(self, shape, concurrency):
        assert 1 <= concurrency <= self.cap
        return {"out_tok_per_s": self.tokens_per_second, "ttft_p95_s": 0.3, "queue_time_s": 0.1}


def test_matches_md1_mean_queue_wait_within_three_percent():
    rate, service = 0.5, 1
    rho = rate * service
    expected = rho * service / (2 * (1 - rho))
    observed = openloop.simulate(Curve(), (8, 1), rate, 300_000, 7, warmup=2000)
    assert observed.max_inflight == 1
    assert observed.mean_queue_wait_s == pytest.approx(expected, rel=0.03)


def test_processor_sharing_and_fifo_cap(monkeypatch):
    monkeypatch.setattr(openloop, "poisson_arrivals", lambda *args: iter((0.0, 0.5, 0.75)))
    # Total output rate is one token/s. With two sharing, request 1 completes
    # at 1.5s, admits request 3, then requests 2 and 3 finish at 2.5s and 3s.
    result = openloop.simulate(Curve(cap=2), (8, 1), 1, 2, 7, prefill=lambda shape, n: 0.2)
    assert result.max_inflight == 2 and result.arrivals == 3 and result.completions == 1
    assert result.mean_queue_wait_s == pytest.approx(0.25)
    assert result.ttft_p95_s == pytest.approx(0.95)
    assert result.out_tok_per_s == 0.5


def test_twenty_seeds_produce_repeatable_bands_and_split_knee_ape():
    point = dict(req_per_s=2, out_tok_per_s=4, ttft_p95_s=0.2)
    observations = [Observation("synthetic", (32, 2), 2, 200, point, "knee", "in_dist"),
                    Observation("synthetic", (32, 2), 3, 200, point, "other", "ood"),
                    Observation("bad", None, None, None, {}, "other", "in_dist", "not drained")]
    report = validate(Curve(cap=4, tokens_per_second=50), observations)
    assert report == validate(Curve(cap=4, tokens_per_second=50), observations)
    assert report["seeds"] == tuple(range(7, 27))
    assert report["rows"][0]["rate"] == 2 and report["rows"][1]["rate"] == 3
    interval = report["rows"][0]["metrics"]["req_per_s"]
    assert interval["p10"] < interval["predicted"] < interval["p90"]
    assert report["aggregate"]["in_dist"]["req_per_s"]["knee_ape"] == interval["ape"]
    assert report["aggregate"]["ood"]["req_per_s"]["knee_ape"] is None
    assert report["aggregate"]["in_dist"]["req_per_s"]["sharpness"] == interval["width"]
    assert report["skipped"][0]["reason"] == "not drained"


def test_reads_loadtest_fields_and_tolerates_missing_columns(tmp_path):
    csv_path = tmp_path / "points.csv"
    csv_path.write_text(
        "load_mode,arrival_rate_req_per_s,prompt_len,max_tokens,window_s,req_per_s,"
        "out_tok_per_s_client,ttft_p95_s_client,ttft_samples_client,invalid_reason\n"
        "open-loop,10,256,64,120,9,576,0.2,200,\n"
        "closed-loop,,256,64,120,10,640,0.1,199,\n"
        "open-loop,20,256,64,120,19,1216,,200,not drained\n", encoding="utf-8")
    good, closed, invalid = load_observations(csv_path, regime="knee")
    assert (good.shape, good.rate, good.duration, good.regime) == ((256, 64), 10, 120, "knee")
    assert good.metrics == {"req_per_s": 9, "out_tok_per_s": 576, "ttft_p95_s": 0.2}
    assert closed.reason == "closed-loop input" and closed.metrics["ttft_p95_s"] is None
    assert invalid.reason == "not drained" and invalid.metrics["ttft_p95_s"] is None
    csv_path.write_text("req_per_s,window_s\n5,20\n", encoding="utf-8")
    [legacy] = load_observations(csv_path, shape=(256, 64), rate=5)
    assert legacy.rate == 5 and legacy.metrics["out_tok_per_s"] is None


def test_reads_vllm_json_and_companion_workload(tmp_path):
    path = tmp_path / "vllm.json"
    path.write_text(json.dumps({"request_throughput": 10, "output_throughput": 640, "p95_ttft_ms": 200,
                                "duration": 121, "completed": 1210, "failed": 0}), encoding="utf-8")
    workload = tmp_path / "workload.json"
    workload.write_text(json.dumps(dict(rate=10, command=["vllm", "bench", "serve",
                            "--random-input-len", "256", "--random-output-len", "64",
                            "--request-rate", "10"])), encoding="utf-8")
    [point] = load_observations(path)
    assert (point.shape, point.rate, point.duration) == ((256, 64), 10, 121)
    assert point.metrics == {"req_per_s": 10, "out_tok_per_s": 640, "ttft_p95_s": 0.2}
    workload.write_text(workload.read_text(encoding="utf-8").replace('"--request-rate", "10"', '"--request-rate", "inf"'),
                        encoding="utf-8")
    assert load_observations(path)[0].reason == "closed-loop input"


def test_simulation_rejects_nonphysical_inputs():
    with pytest.raises(ValueError, match="KV capacity"):
        openloop.simulate(Curve(cap=0), (8, 1), 1, 2, 7)
    with pytest.raises(ValueError, match="throughput"):
        openloop.simulate(Curve(tokens_per_second=0), (8, 1), 20, 2, 7)
