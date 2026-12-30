import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="runs on the DGX")
# Stands in for every scorer: notes the call, then writes where the real one does. A folder with "broken" in it is refused.
STUB = """#!PYTHON -I
import os, pathlib, sys
args = sys.argv[1:]
if "-I" in args:
    os.execv("PYTHON", ["PYTHON", *args])
home = pathlib.Path(os.environ["HOME"])
with (home / "calls").open("a") as file:
    print(*(a.replace(str(home) + "/", "") for a in args), file=file)
if any("broken" in a for a in args):
    sys.exit("Traceback")
text = '{"verdict": "FAIL"}'
if "--out" in args:
    pathlib.Path(args[args.index("--out") + 1]).mkdir()
    sys.exit(0)
elif "--json-out" in args:
    pathlib.Path(args[args.index("--json-out") + 1]).write_text(text)
elif "policy_limits_check" in args[0]:
    (pathlib.Path(args[-1]) / "policy_check.json").write_text(text)
elif "shadow_worst_case" in args[0]:
    (pathlib.Path(args[-1]) / "shadow.json").write_text(text)
elif "gpu_alone" in args[0]:
    sys.exit(0)
elif "--score" in args and not {"forecast.trouble", "scripts.late_probe"} & set(args):
    folder = pathlib.Path(args[args.index("--score") + 1])
    (folder / ("score.json" if "stress.worst_case" in args else "verdict.json")).write_text(text)
else:
    print(text)
    sys.exit(0)
sys.exit(1)
"""


@pytest.fixture
def home(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/python3").write_text(STUB.replace("PYTHON", sys.executable))
    (tmp_path / "bin/python3").chmod(0o755)
    (tmp_path / "sweeps").mkdir()
    return tmp_path


def put(home, name, content):
    path = home / "sweeps" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content))


def score(home):
    (home / "calls").write_text("")
    result = subprocess.run(["bash", str(ROOT / "scripts/score_finished.sh")], capture_output=True, text=True, timeout=30,
                            env={**os.environ, "HOME": str(home), "PATH": f"{home}/bin:{os.environ['PATH']}"})
    assert result.returncode == 0, result.stderr
    return result.stdout, (home / "calls").read_text().splitlines()


def test_nothing_finished_means_nothing_scored(home):
    put(home, "dgx-f3-coalitions-a/manifest.json", {"status": "running"})
    put(home, "dgx-f3-coalitions-a/coalitions/f3_cases.jsonl", {})
    put(home, "holiday-worst-case/run-1/kv.jsonl", {})  # stopped before its end
    assert score(home)[1] == []


def test_every_finished_test_is_scored_once_and_a_fail_stands(home):
    put(home, "j9-a/f1_grid_manifest.json", {"kv_cache_tokens": 1})
    put(home, "j9-c/f1_grid_manifest.json", {"status": "INCOMPLETE"})  # ended before its first cell
    put(home, "j11-a/f1_grid_manifest.json", {"kv_cache_tokens": 1})
    put(home, "j12-a/f1_grid_manifest.json", {"kv_cache_tokens": 1})
    put(home, "fill-j9-b/f1_grid_manifest.json", {"kv_cache_tokens": 1})
    put(home, "dgx-f3-coalitions-a/manifest.json", {"status": "completed"})
    put(home, "dgx-f3-coalitions-a/coalitions/f3_cases.jsonl", {})
    put(home, "j3-a/f1_grid_manifest.json", {"status": "COMPLETE"})
    put(home, "holiday-f3-second-b/result.json", {"status": "COMPLETE"})
    put(home, "holiday-f4-trouble/result.json", {"complete": True})
    put(home, "holiday-f4-late-probe-b/result.json", {"complete": True})
    put(home, "holiday-worst-case/plan.json", [1])  # A list, as on the DGX.
    put(home, "holiday-worst-case/result.json", {"folder": "run-1"})
    put(home, "holiday-fair-queue/result.json", {"verdict": "PASS"})
    put(home, "holiday-limits/result.json", {"verdict": "MEASURED"})
    text, calls = score(home)
    order = [next(i for i, call in enumerate(calls) if part in call) for part in
             ("clean_cells --out sweeps/cells-j9 sweeps/j9-a sweeps/fill-j9-b", "f2_rate_score.py sweeps/cells-j9", "f1_new_shapes_score.py sweeps/cells-j9",
              "clean_cells --out sweeps/cells-j11 sweeps/j11-a", "j11_f2_score.py sweeps/cells-j11", "f2_v5_score.py J sweeps/cells-j11",
              "f1_new_shapes_score.py sweeps/cells-j11", "clean_cells --out sweeps/cells-j12 sweeps/j12-a", "f2_v5_score.py K sweeps/cells-j12",
              "f3_cases.py score", "f3_shared_cases.py score", "forecast.burst j6", "policy_mix_check.py score j6", "gpu_alone.py", "forecast.j3 score",
              "f3_second.py --score", "policy_mix_check.py score f3-second", "forecast.trouble --score", "scripts.late_probe --score",
              "policy_limits_check.py score fair-queue sweeps/holiday-fair-queue", "policy_limits_check.py score limits sweeps/holiday-limits",
              "stress.worst_case --score", "forecast.worst_case sweeps/holiday-worst-case/run-1",
              "shadow_worst_case.py --score sweeps/holiday-worst-case")]
    assert order == list(range(24))
    assert "f3_v4_verdict.json: verdict FAIL" in text and "holiday-fair-queue/result.json: verdict PASS" in text
    text, calls = score(home)
    assert [call for call in calls if "gpu_alone" not in call] == []
    assert text.count("scored before") == 20


def test_a_scorer_that_refuses_leaves_its_test_open(home):
    put(home, "dgx-f3-coalitions-broken/manifest.json", {"status": "completed"})
    put(home, "dgx-f3-coalitions-broken/coalitions/f3_cases.jsonl", {})
    put(home, "j9-broken/f1_grid_manifest.json", {"kv_cache_tokens": 1})
    for _ in range(2):
        text, calls = score(home)
        assert len(calls) == 5 and text.count("NOT SCORED") == 4 and "j9: not complete yet" in text
    assert not list(home.glob("f*_*.json"))
