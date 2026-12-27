import json
import subprocess
import sys

import pytest

from scripts import summarize_gateway_log


def test_flood_100_splits_before_filtering_and_keeps_nulls(tmp_path):
    path = tmp_path / "gateway.jsonl"
    rows = [
        {"group": "AIML", "http_code": 200, "ttft_s": 1, "itl_mean_s": None, "e2e_s": 3},
        {"group": "CSE", "http_code": 429},
        {"group": "AIML", "http_code": 200, "ttft_s": 3, "itl_mean_s": 2, "e2e_s": 5},
        {"group": "AIML", "http_code": 200, "ttft_s": 0.5, "itl_mean_s": 1, "e2e_s": 2},
        {"group": "CSE", "http_code": 200, "ttft_s": 1, "e2e_s": 4},
    ]
    rows = [{"group": "CSE", "http_code": 429}] * 957 + rows
    path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, summarize_gateway_log.__file__, str(path), "--flood", "100"],
        capture_output=True, text=True, check=True,
    )
    result = json.loads(completed.stdout)

    assert result["baseline"]["AIML"] == {
        "n_ok": 2, "ttft_s": {"p50": 3, "p95": 3},
        "itl_mean_s": {"p50": 2}, "e2e_s": {"p50": 5, "p95": 5},
    }
    assert result["baseline"]["CSE"]["n_ok"] == 0
    assert result["baseline"]["CSE"]["ttft_s"] == {"p50": None, "p95": None}
    assert result["burst-cap"]["AIML"]["n_ok"] == 1
    assert result["burst-cap"]["AIML"]["ttft_s"] == {"p50": 0.5, "p95": 0.5}
    assert result["burst-cap"]["CSE"]["itl_mean_s"] == {"p50": None}


def test_incomplete_log_is_rejected(tmp_path):
    path = tmp_path / "gateway.jsonl"
    path.write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="no burst-cap block"):
        summarize_gateway_log.summarize(path)


def _write(path, rows, tail=""):
    path.write_text("\n".join(map(json.dumps, rows)) + tail, encoding="utf-8")


def test_truncated_last_line_is_ignored_but_damage_before_the_end_fails(tmp_path):
    rows = [{"group": "CSE", "http_code": 429}] * 961 + [{"group": "AIML", "http_code": 200, "e2e_s": 1}]
    path = tmp_path / "gateway.jsonl"
    _write(path, rows, '\n{"group": "AI')
    assert summarize_gateway_log.summarize(path, 100)["burst-cap"]["AIML"]["n_ok"] == 1
    _write(path, rows[:500] + [{"group": 1}] + rows[500:])
    with pytest.raises(ValueError, match="before the end"):
        summarize_gateway_log.summarize(path, 100)
