from csv import DictReader
from io import StringIO
import json

import pytest

from analysis.spatial import build_grid, draw, replay_window


def test_sweep_grid_schema_excludes_suspect_points_and_marks_slo_hotspots(tmp_path):
    rows = list(DictReader(StringIO(
        "concurrency,valid,invalid_reason,kv_capacity_seqs,ttft_p95_s_client,out_tok_per_s_server\n"
        "64,True,,226,1,100\n192,True,,226,6,300\n256,True,,226,7,220\n384,True,,226,8,222\n"
        "512,True,,226,7,318\n"
    )))
    report = build_grid({(2048, 64): rows}, {"GPT-4-API log": 5}, {"kind": "synthetic"})
    serialized = json.loads(json.dumps(report, allow_nan=False))
    assert serialized["schema_version"] == "1" and serialized["replay_window"] is None
    assert serialized["sweep_source"]["kind"] == "synthetic"
    row, = serialized["shapes"]
    assert row["knee_between"] == [64, 192]
    assert row["kv_capacity_seqs"] == 226
    cells = {cell["concurrency"]: cell for cell in row["cells"]}
    for level in (256, 384):
        assert cells[level]["status"] == "excluded"
        assert cells[level]["ttft_p95_s"] is None and cells[level]["throughput_tok_s"] is None
    assert cells[512]["beyond_kv_capacity"] is True
    assert [row["concurrency"] for row in serialized["hotspots"]] == [192, 512]
    png = tmp_path / "heatmap.png"
    draw(serialized, png)
    assert png.read_bytes().startswith(b"\x89PNG")


def test_window_counts_failures_as_load_excludes_probes_and_end_boundary():
    def req(ts, group, ttft=None, status="ok", probe="0"):
        return {"ts_start": ts, "group": group, "ttft_s": ttft, "status": status, "probe": probe}

    data = replay_window([req(10, "A", 1), req(12, "A", 2),
                          req(18, "B", status="error"), req(15, "B", 8, probe="1"),
                          req(20, "B", 8)], 10, 10, "synthetic")
    assert data["requests"] == 3 and data["source"] == "synthetic"
    assert data["groups"]["A"]["share"] == pytest.approx(2 / 3)
    assert data["groups"]["A"]["ttft_p95_s"] == pytest.approx(1.95)
    assert data["groups"]["B"]["req_s"] == pytest.approx(0.1)
    assert data["groups"]["B"]["ttft_p95_s"] is None
