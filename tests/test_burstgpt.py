import csv
from hashlib import sha256
import logging
from pathlib import Path

import pytest
import yaml

from twinpipe.burstgpt import Counts, hourly_rates, load
from twinpipe.cli import main


SPLIT = 4060800


@pytest.fixture
def trace(tmp_path):
    config_path = Path(__file__).resolve().parents[1] / "configs/burstgpt_split.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    rows = [
        (0, "ChatGPT", 100, 50, 150, "API log"),
        (3601, "ChatGPT", 4095, 1, 4096, "Conversation log"),
        (3602, "ChatGPT", 100, 0, 100, "API log"),
        (SPLIT - 1, "GPT-4", 4096, 1, 4097, "API log"),
        (SPLIT - 1, "GPT-4", 42, 20, 62, "API log"),
        (SPLIT, "GPT-4", 40, 40, 80, "Conversation log"),
        (SPLIT + 1, "GPT-4", 4097, 0, 4097, "API log"),
        (5269973, "ChatGPT", 40, 20, 60, "API log"),
    ]
    path = tmp_path / "synthetic.csv"
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(config["columns"])
        writer.writerows(rows)
    return path, dict(config, sha256=sha256(path.read_bytes()).hexdigest(), rows=len(rows))


def test_default_fit_split_exclusions_and_group_labels(trace, caplog):
    rows, counts = load(*trace)
    assert [row.timestamp for row in rows] == [0, 3601, SPLIT - 1]
    assert [row.group for row in rows] == ["ChatGPT-API log", "ChatGPT-Conversation log", "GPT-4-API log"]
    assert rows[1].total_tokens == 4096
    assert counts == {"fit": Counts(5, 1, 1, 2), "heldout": Counts(3, 1, 1, 1),
                      "total": Counts(8, 2, 2, 3)}
    assert not caplog.records


def test_heldout_requires_selection_and_logs_warning(trace, caplog):
    selected = load(*trace, part="heldout")
    assert [row.timestamp for row in selected.rows] == [SPLIT, 5269973]
    assert selected.rows[0].group == "GPT-4-Conversation log"
    assert "Reading held-out BurstGPT traffic" in caplog.text
    assert caplog.records[0].levelno == logging.WARNING
    with pytest.raises(ValueError, match="part must be"):
        load(*trace, part="all")


@pytest.mark.parametrize(("change", "message"), [
    ({"sha256": "0" * 64}, "SHA-256 mismatch"),
    ({"rows": 999}, "row count mismatch"),
    ({"columns": ["Timestamp"]}, "column mismatch"),
])
def test_verification_rejects_bad_trace_metadata(trace, change, message):
    path, config = trace
    with pytest.raises(ValueError, match=message):
        load(path, dict(config, **change))


def test_summary_prints_counts_for_both_windows_and_fit_rates_only(trace, tmp_path, capsys, caplog):
    path, config = trace
    cfg = tmp_path / "split.yaml"
    cfg.write_text(yaml.safe_dump(config), encoding="utf-8")
    main(["burstgpt-summary", "--data", str(path), "--config", str(cfg)])
    out = capsys.readouterr().out
    assert "fit: 5 rows, 3 eligible, 1 failures, 1 over context, 2 unique exclusions" in out
    assert "heldout: 3 rows, 2 eligible, 1 failures, 1 over context, 1 unique exclusions" in out
    assert "total: 8 rows, 5 eligible, 2 failures, 2 over context, 3 unique exclusions" in out
    assert "ChatGPT-API log: 1 (33.33%)" in out
    assert "GPT-4-Conversation log" not in out
    assert "Fit requests/hour: mean=0.00, p95=0, max=1" in out
    assert hourly_rates(load(*trace).rows[:1], [0, 3600 * 20]) == (0.05, 0, 1)
    assert "held-out" not in caplog.text
