import os
from pathlib import Path
import subprocess
import sys
import tarfile
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="runs on the DGX")


def export(home, **env):
    return subprocess.run(["bash", str(ROOT / "scripts/export_results.sh")], capture_output=True, text=True, timeout=30,
                          env={**os.environ, "HOME": str(home), "FRESH_MIN": "0", **env})


def names(home, kind):
    found = set()
    for path in (home / "export").glob(f"{kind}-*.tar.gz"):
        with tarfile.open(path) as archive:
            found |= set(archive.getnames())
    return found


@pytest.fixture
def home(tmp_path):
    for name in ("j7-a/cells/p768_o256-c1/point.csv", "j8-b/cells/p2048_o64-rate1/point.csv", "j8-b/cells/p1024_o256-rate1/point.csv",
                 "fill-j8-c/cells/p512_o128-rate2/point.csv", "j8-b/server/vllm.log", "cells-j8/cells/p1024_o256-rate1/point.csv",
                 "scorecard-gpu-d/prometheus/chunk", "old run.zip"):
        path = tmp_path / "sweeps" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    (tmp_path / "f2_v4_score.json").write_text("{}")
    (tmp_path / ".netrc").write_text("never")
    return tmp_path


def test_the_sealed_cells_are_packed_apart_and_nothing_private_at_all(home):
    result = export(home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert names(home, "results") == {"sweeps/j7-a/cells/p768_o256-c1/point.csv", "sweeps/j8-b/cells/p2048_o64-rate1/point.csv",
                                      "sweeps/old run.zip", "f2_v4_score.json"}
    assert names(home, "sealed") == {f"sweeps/{name}" for name in (
        "j8-b/cells/p1024_o256-rate1/point.csv", "fill-j8-c/cells/p512_o128-rate2/point.csv", "j8-b/server/vllm.log",
        "cells-j8/cells/p1024_o256-rate1/point.csv")}
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=home / "export", check=True)


def test_a_key_stops_the_export(home):
    (home / "sweeps/j7-a/env.log").write_text("token ghp_" + "a" * 36)
    result = export(home)
    assert result.returncode == 1 and "j7-a/env.log" in result.stdout and "aaaa" not in result.stdout
    assert not list((home / "export").glob("*.tar.gz"))


def test_a_run_that_still_changes_waits_for_the_next_export(home):
    assert "left for later" in export(home, FRESH_MIN="20").stdout
    assert not any(name.startswith("sweeps/") for name in names(home, "results"))
    export(home)
    assert "sweeps/j7-a/cells/p768_o256-c1/point.csv" in names(home, "results")


def test_a_paused_test_is_packed_again_when_it_has_gone_on_and_scores_do_not_hold_it_back(home):
    run = home / "sweeps/holiday-f3-second"
    run.mkdir()
    (run / "trials.jsonl").write_text("half")
    export(home)
    time.sleep(1.1)  # the archives carry the second in their name
    assert "nothing new" in export(home).stdout
    (run / "trials.jsonl").write_text("all of it")
    old = time.time() - 3600
    os.utime(run / "trials.jsonl", (old, old))
    (run / "verdict.json").write_text("{}")
    time.sleep(1.1)
    export(home, FRESH_MIN="20")
    newest = max((home / "export").glob("results-*.tar.gz"))
    with tarfile.open(newest) as archive:
        assert archive.extractfile("sweeps/holiday-f3-second/trials.jsonl").read() == b"all of it"
        assert "sweeps/holiday-f3-second/verdict.json" in archive.getnames()
        assert "sweeps/j7-a/cells/p768_o256-c1/point.csv" not in archive.getnames()
