import asyncio
import csv
import math
from contextlib import asynccontextmanager

import pytest

from b200.loadtest import (
    counter_reset,
    fetch_metrics,
    hist,
    hist_delta,
    hist_quantile,
    invalid_reason,
    knee_hint,
    parse_args,
    parse_metrics,
    pick,
)
from b200.sweep_manifest import shape_result
from twinpipe.b200_import import import_points
from twinpipe.client import auth_headers
from twinpipe.curves import fit_mechanism, load_points


def test_pick_and_knee_use_client_throughput_when_server_value_is_nan():
    assert pick(math.nan, 0, 10) == 0
    assert pick(math.nan, 10) == 10
    assert math.isnan(pick(math.nan, math.nan))
    points = [
        dict(concurrency=level, valid=True, ttft_p95_s=1,
             out_tok_per_s_server=math.nan, out_tok_per_s_client=rate)
        for level, rate in ((8, 100), (16, 105))
    ]
    assert knee_hint(points) == (8, 16)


@pytest.mark.parametrize(("inputs", "reason"), [
    ((1, 99, 3, False, 85, 80), ""),
    ((1, 98, 3, False, 0, 0), "error rate > 1%"),
    ((0, 100, 0, False, 0, 0), "zero TTFT histogram count delta"),
    ((0, 100, math.nan, False, 0, 0), "TTFT histogram count missing"),
    ((0, 100, 3, True, 0, 0), "negative counter or histogram delta"),
    ((0, 100, -1, False, 0, 0), "negative counter or histogram delta"),
    ((0, 100, 3, False, 85, 79), "CPU-limited client"),
    ((0, 100, 3, False, 85, math.nan), ""),
    ((2, 98, 0, True, 85, 79),
     "error rate > 1%; zero TTFT histogram count delta; negative counter or histogram delta; CPU-limited client"),
])
def test_level_validity(inputs, reason):
    assert invalid_reason(*inputs) == reason


@pytest.mark.parametrize("options", [
    ["--levels", ""], ["--levels", "1,,2"], ["--levels", "0,2"],
    ["--levels", "1,1"], ["--levels", "2,1"], ["--levels", "1,x"],
    ["--duration", "0"], ["--warmup", "-1"], ["--duration", "nan"],
    ["--token-lo", "100", "--token-hi", "100"],
])
def test_invalid_args_exit_one(options):
    with pytest.raises(SystemExit) as exc:
        parse_args(["--model", "model", *options])
    assert exc.value.code == 1


def test_parse_args_normalizes_levels():
    assert parse_args(["--model", "model", "--levels", "1, 2,4"]).levels == [1, 2, 4]


METRICS = """# TYPE vllm:time_to_first_token_seconds histogram
vllm:time_to_first_token_seconds_bucket{le="0.1"} 2
vllm:time_to_first_token_seconds_bucket{le="0.2"} 6
vllm:time_to_first_token_seconds_bucket{le="+Inf"} 8
vllm:time_to_first_token_seconds_count 8
vllm:time_to_first_token_seconds_sum 1.2
vllm:generation_tokens_total{worker="a"} 12
vllm:generation_tokens_total{worker="b"} 10
"""


def test_parse_metrics_histogram_quantile_and_reset():
    metrics = parse_metrics(METRICS)
    ttft = hist(metrics, ["vllm:time_to_first_token_seconds"])
    assert hist_quantile(ttft, 0.5) == pytest.approx(0.15)
    assert hist_quantile(ttft, 0.95) == pytest.approx(0.2)
    assert hist_delta(ttft, ttft)["count"] == 0
    after = parse_metrics(METRICS.replace('worker="a"} 12', 'worker="a"} 1')
                          .replace('worker="b"} 10', 'worker="b"} 30'))
    assert counter_reset(metrics, after)


def test_failed_metrics_response_is_missing():
    class Response:
        status = 503

        async def text(self):
            pytest.fail("the failed response body should not be parsed")

    class Session:
        @asynccontextmanager
        async def get(self, url, timeout):
            yield Response()

    assert asyncio.run(fetch_metrics(Session(), "http://localhost")) is None


def test_shape_completion_requires_every_level(tmp_path):
    path = tmp_path / "points.csv"
    path.write_text("concurrency,status,model,valid\n1,complete,m,False\n", encoding="utf-8")
    status, completed, reason = shape_result(path, "m", [1, 2], 2)
    assert (status, completed) == ("early_stop", [1])
    assert "[2]" in reason
    assert shape_result(path, "m", [1], 2) == ("complete", [1], "")
    assert shape_result(path, "other", [1], 2)[0] == "failed"


@pytest.mark.parametrize("legacy", [False, True])
def test_import_b200_points_round_trips_through_sweep_contract(tmp_path, legacy):
    path = tmp_path / "points_p256_o64.csv"
    row = dict(
        valid=True, model="m", prompt_len=256, max_tokens=64, concurrency=4,
        completed=99, errors=1, req_per_s=3, ttft_p50_s=0.1, ttft_p95_s=0.2,
        itl_mean_s=0.015, itl_p95_s=0.02, e2e_p50_s_client=2,
        out_tok_per_s_server="nan", out_tok_per_s_client=192,
    )
    if legacy:
        row["note"] = ""
    else:
        row.update(itl_p50_s=0.01, invalid_reason="", status="complete")
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(row)
        writer.writerow(dict(row, concurrency=8, valid=False))
    out = tmp_path / "run"
    assert import_points([path], out) == 1
    point, = load_points(out / "sweep_points.csv")
    assert (point.shape, point.n_requests, point.error_rate) == ("p256_o64", 100, 0.01)
    expected_itl = 0.015 if legacy else 0.01
    assert (point.itl_p50_s, point.throughput_tok_s) == (expected_itl, 192)
    assert point.itl_p50_source == ("mean_fallback" if legacy else "histogram")
    assert fit_mechanism([point]).shapes[0].curves["itl_p50_s"].values == [expected_itl]


def test_auth_comes_from_environment(monkeypatch):
    monkeypatch.delenv("OPS_API_KEY", raising=False)
    assert auth_headers() == {}
    monkeypatch.setenv("OPS_API_KEY", "test-value")
    assert auth_headers() == {"Authorization": "Bearer test-value"}
