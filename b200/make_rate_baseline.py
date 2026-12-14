"""Generate the open-loop rate baseline from the published Stage 0 sweep."""
import csv
import io
import json
import math
from pathlib import Path
import subprocess


from twinpipe.measurements import excluded


ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "b200/queues/rate_baseline.json"
REF = "origin/results"


def generate():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, encoding="utf-8")

    commit = git("rev-parse", REF).strip()
    shapes = {}
    for path in git("ls-tree", "-r", "--name-only", commit, "--", "results/sweep").splitlines():
        file = Path(path)
        if file.parent.as_posix() != "results/sweep" or not file.name.startswith("points_") or file.suffix != ".csv":
            continue
        rows = csv.DictReader(io.StringIO(git("show", f"{commit}:{path}")))
        eligible = []
        for row in rows:
            if excluded(row) or row["valid"] != "True" or row["beyond_kv_capacity"] == "True":
                continue
            rate = float(row["req_per_s"])
            if math.isfinite(rate) and rate > 0:
                eligible.append((rate, int(row["concurrency"])))
        if not eligible:
            raise ValueError(f"No eligible rate in {path}")
        rate, concurrency = max(eligible, key=lambda pair: pair[0])
        shapes[file.stem.removeprefix("points_")] = {"req_per_s": rate, "concurrency": concurrency}
    if not shapes:
        raise ValueError("No sweep CSVs found in origin/results:results/sweep")
    return {"source_commit": commit, "shapes": shapes}


if __name__ == "__main__":
    BASELINE.write_text(json.dumps(generate(), indent=2) + "\n", encoding="utf-8")
