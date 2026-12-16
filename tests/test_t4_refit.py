import csv
from io import StringIO
import json
from zipfile import ZipFile

import pytest

from twin import t4_refit


def test_synthetic_kaggle_archive_refits_each_held_shape(tmp_path):
    bundle = tmp_path / "t4_sweep.zip"
    shapes = [(256, 64), (256, 512), (2048, 64), (2048, 512)]
    with ZipFile(bundle, "w") as archive:
        archive.writestr("t4/manifest.json", json.dumps(dict(hardware="T4 (Kaggle)", gpu="Tesla T4",
                                                           model=t4_refit.MODEL, shapes=shapes)))
        for prompt, output in shapes:
            rows = [dict(model=t4_refit.MODEL, valid="True", load_mode="closed-loop",
                         concurrency=level, prompt_len=prompt, max_tokens=output, kv_capacity_seqs=32,
                         ttft_p95_s_client=.04 + prompt / 10000 + level / 150,
                         out_tok_per_s_server=100 + level, waiting_avg=max(0, level - 32))
                    for level in (16, 32, 64)]
            stream = StringIO()
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
            archive.writestr(f"t4/points_p{prompt}_o{output}.csv", stream.getvalue())
    report = t4_refit.evaluate(bundle, synthetic=True)
    assert report["hardware"] == "T4"
    assert report["input_label"] == "SYNTHETIC"
    assert report["label"] == "MODELED"
    assert len(report["predictions"]) == 12
    t4_refit.write_reports(tmp_path, report)
    assert json.loads((tmp_path / "t4_validation.json").read_text()) == report
    assert "**" + report["verdict"] + "**" in (tmp_path / "t4_validation.md").read_text()


def test_wrong_hardware_manifest_is_refused(tmp_path):
    bundle = tmp_path / "wrong.zip"
    with ZipFile(bundle, "w") as archive:
        archive.writestr("t4/manifest.json", json.dumps(dict(hardware="B200", gpu="B200", model=t4_refit.MODEL)))
    with pytest.raises(ValueError, match="valid T4"):
        t4_refit.evaluate(bundle)
