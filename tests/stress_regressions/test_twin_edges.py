import json

import pytest

from twin.f4_trend import build_trend_payload


@pytest.mark.parametrize("data", [{}, {"ChatGPT-API log": [
    {"t_s": 10, "req_per_s": 1, "ttft_p95_s": 1.2, "itl_p95_s": 0.01}]}])
def test_f4_empty_or_one_window_serializes(data):
    assert build_trend_payload(data)["trend"]["confidence"] == "INSUFFICIENT_DATA"
    json.dumps(build_trend_payload(data), allow_nan=False)


@pytest.mark.xfail(strict=True, reason="F4-ST-01")
def test_f4_nan_input_has_no_nonfinite_payload():
    row = {"t_s": 10, "req_per_s": 1, "ttft_p95_s": float("nan"), "itl_p95_s": 0.01}
    json.dumps(build_trend_payload({"ChatGPT-API log": [dict(row, t_s=i * 10) for i in range(8)]}), allow_nan=False)
