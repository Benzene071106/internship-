import csv
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

from twin import t4_refit


def sweep(tmp_path, *, with_log):
    path = tmp_path / "fixture.zip"
    shapes = [(256, 64), (2048, 512)]
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "t4/manifest.json",
            json.dumps({"hardware": "T4", "gpu": "Tesla T4", "model": t4_refit.MODEL, "shapes": shapes}),
        )
        if with_log:
            archive.writestr("t4/vllm.log", "INFO Maximum concurrency for 3072 tokens per request: 284.56x\n")
        for (prompt, output), capacity in zip(shapes, ("", "77")):
            record = {
                "model": t4_refit.MODEL,
                "load_mode": "closed-loop",
                "valid": "True",
                "concurrency": 16,
                "prompt_len": prompt,
                "max_tokens": output,
                "kv_capacity_seqs": capacity,
                "ttft_p95_s_client": "0.5",
                "out_tok_per_s_server": "100",
            }
            stream = StringIO()
            writer = csv.DictWriter(stream, fieldnames=list(record))
            writer.writeheader()
            writer.writerow(record)
            archive.writestr(f"t4/points_p{prompt}_o{output}.csv", stream.getvalue())
    return path


def test_archive_derives_missing_capacity_but_prefers_csv_when_present(tmp_path):
    points, exclusions, _ = t4_refit.read_archive(sweep(tmp_path, with_log=True))
    capacities = {point.shape: point.cap for point in points}
    assert not exclusions
    assert capacities == pytest.approx({"p256_o64": 3072 * 284.56 / (256 + 64), "p2048_o512": 77})


def test_archive_with_empty_capacity_and_no_log_is_refused(tmp_path):
    with pytest.raises(ValueError, match="every declared shape needs at least one qualifying point"):
        t4_refit.read_archive(sweep(tmp_path, with_log=False))


def test_breach_backtest_counts_slo_equality_as_clear(tmp_path):
    evidence = tmp_path / "docs" / "evidence"
    evidence.mkdir(parents=True)
    (evidence / "t4_validation.json").write_text(
        json.dumps({"predictions": [
            {"observed": 4, "predicted": 5},
            {"observed": 4, "predicted": 3},
            {"observed": 3, "predicted": 4},
            {"observed": 3, "predicted": 3},
        ]}),
        encoding="utf-8",
    )
    script = Path(__file__).resolve().parents[1] / "scripts" / "t4_breach_backtest.py"
    run = subprocess.run(
        [sys.executable, str(script), "3"], cwd=tmp_path, check=True, text=True, capture_output=True,
    )
    assert run.stdout.strip() == "SLO 3 s, 4 held-out points: caught 1, missed 1, false alarms 1, correct clear 1"
