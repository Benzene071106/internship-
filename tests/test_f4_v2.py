from hashlib import sha256

import pytest
import yaml

from twin.f4_v2 import CALIBRATION_S, TRAIN_S, VALIDATION_S, WINDOW_S, chronological_split, read_fit_trace


def test_chronological_split_retains_later_test_and_never_overlaps():
    split = chronological_split(10, train=3, calibration=2, validation=2)
    assert [list(range(part.start, part.stop)) for part in vars(split).values()] == [
        [0, 1, 2], [3, 4], [5, 6], [7, 8, 9],
    ]
    with pytest.raises(ValueError, match="later test"):
        chronological_split(7, train=3, calibration=2, validation=2)


def test_fit_loader_checks_nonempty_later_data_inside_fit_only(tmp_path):
    train_end = TRAIN_S
    cal_end = train_end + CALIBRATION_S
    val_end = cal_end + VALIDATION_S
    end = val_end + WINDOW_S
    data = tmp_path / "trace.csv"
    data.write_text("Timestamp,Model,Request tokens,Response tokens,Total tokens,Log Type\n"
                    + "".join(f"{ts},ChatGPT,256,64,320,API log\n"
                              for ts in (0, train_end, cal_end, val_end, end)), encoding="utf-8")
    config = {
        "fit": [0, end], "heldout": [end, None], "rows": 5,
        "sha256": sha256(data.read_bytes()).hexdigest(),
        "columns": data.read_text(encoding="utf-8").splitlines()[0].split(","),
        "group": "{Model}-{Log Type}",
        "exclude_from_load": {"response_tokens_equals": 0, "total_tokens_gt": 4096},
    }
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump(config), encoding="utf-8")
    rows, start, split, counts = read_fit_trace(data, cfg)
    assert start == 0 and max(row.timestamp for row in rows) == val_end
    assert split.test.stop - split.test.start == 1
    assert list(counts.values()) == [1, 1, 1, 1]
