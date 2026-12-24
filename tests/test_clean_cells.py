import json

import pytest

from b200 import clean_cells as cc
from scripts import gpu_alone

KEYS = ("a", "b", "c")


def make(root, name, started, start=15324, moved=(), status=None, looks=(), keys=KEYS):
    run = root / name
    run.mkdir()
    settings = {"tier": "F", "gpu_uuid": "GPU-x", "model": "m", "max_num_seqs": 2048, "batch_tokens": "8192", "warmup_s": 30,
                "measurement_s": 240, "commit": name}
    cells = {key: {"status": (status or {}).get(key, "complete"), "point": f"cells/{key}/point.csv"} for key in keys}
    (run / "f1_grid_manifest.json").write_text(json.dumps({
        "status": "COMPLETE", "settings": settings, "started_at": started, "kv_cache_tokens": 443536, "cells": cells,
        **({"others_computed": [{"ts": "t", "cell": key, "util_pct": 60} for key in looks]} if looks else {})}))
    server = 1000 + len(name)
    (run / "server").mkdir()
    (run / "server/vllm.log").write_text(f"(EngineCore_DP0 pid={server}) INFO ready\n")
    rows = [{"cell": None, "memory_mib": start, "compute_apps": []}]
    for key in keys:
        (run / "cells" / key).mkdir(parents=True)
        (run / "cells" / key / "point.csv").write_text(name)
        rows += [{"cell": key, "memory_mib": start + cc.OWN_MIB + (800 if key in moved and n == 7 else 0), "compute_apps": [f"GPU-x, {server}, 158000"]} for n in range(50)]
    (run / "gpu_samples.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    return run


def test_first_undisturbed_measurement_counts_and_the_scorers_accept_the_folder(tmp_path):
    second = make(tmp_path, "second", "2026-12-23T12:00", start=936)
    first = make(tmp_path, "first", "2026-12-23T10:00", moved=("b",))
    out = tmp_path / "cells"
    cc.combine([second, first], out)
    assert [(out / "cells" / key / "point.csv").read_text() for key in KEYS] == ["first", "second", "first"]
    manifest = json.loads((out / "f1_grid_manifest.json").read_text())
    assert manifest["status"] == "COMPLETE" and manifest["not_counted"][0]["cell"] == "b"
    gpu_alone.require_alone(out)
    with pytest.raises(ValueError):
        gpu_alone.require_alone(first)


def test_what_does_not_count(tmp_path):
    assert cc.choose([make(tmp_path, "looks", "1", looks=("b",))])[1] == ["a", "b"]
    steady = make(tmp_path, "steady", "1")
    path = steady / "gpu_samples.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    path.write_text("".join(json.dumps({**r, "memory_mib": r["memory_mib"] + 8772 * (r["cell"] == "b")}) + "\n" for r in rows if r["cell"] != "c" or r is rows[-1]))
    assert cc.choose([steady])[1] == ["b", "c"]  # A visitor who stays for a whole cell, and a cell with one sample.
    with pytest.raises(ValueError, match="missing"):
        cc.combine([steady], tmp_path / "no")


def test_an_undisturbed_failure_is_not_replaced(tmp_path):
    bad = make(tmp_path, "bad", "1", status={"a": "incomplete"})
    with pytest.raises(ValueError, match="undisturbed"):
        cc.choose([bad, make(tmp_path, "good", "2")])
    assert cc.choose([make(tmp_path, "stopped", "1", status={"c": "pending"})])[1] == ["c"]


def test_a_process_that_is_not_our_server_voids_the_cell(tmp_path):
    run = make(tmp_path, "run", "1")
    path = run / "gpu_samples.jsonl"
    lines = path.read_text().splitlines()
    row = json.loads(lines[60])
    assert row["cell"] == "b"
    lines[60] = json.dumps({**row, "compute_apps": [*row["compute_apps"], "GPU-x, 77, 100"]})
    path.write_text("\n".join(lines) + "\n")
    chosen, missing, rejected = cc.choose([run])
    assert missing == ["b"] and "77" in rejected[run, "b"]
    (run / "server/vllm.log").write_text("no process here")
    assert cc.choose([run])[1] == list(KEYS)
