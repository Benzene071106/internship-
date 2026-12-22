"""F3 v4 on the committed B200 fairness logs (18 Dec 2026): 54 trials with per-request TTFT, 27 with CSE capped.

Each uncapped trial is an incident whose cause is known, because the same load with CSE capped was measured too.
Not an independent test: the server model's step constants were read from these same logs.
"""
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from enginesim import quantile
from scripts.f3_cases import SERVER
from twinloop.f3_incident import explain, read_log

TARGETS = {"AIML": 3.0, "CSE": 5.0}


def trials(rows):
    rows = sorted(rows, key=lambda r: r.arrival)
    out = [[rows[0]]]
    for before, row in zip(rows, rows[1:]):
        if row.arrival - before.arrival > 2.5:
            out.append([])
        out[-1].append(row)
    return out


def main():
    table = []
    for path in sorted((ROOT / "docs/evidence/dgx_fairness_distinct/raw").glob("*.zip")):
        with ZipFile(path) as archive, tempfile.TemporaryDirectory() as folder:
            for name in sorted(n for n in archive.namelist() if n.endswith("/gateway.jsonl")):
                log = Path(folder) / "gateway.jsonl"
                log.write_bytes(archive.read(name))
                flood = int(name.split("/")[-2].removeprefix("flood"))
                runs = trials(read_log(log))
                if len(runs) != 6:
                    raise ValueError(f"expected 6 trials in {name}")
                capped = median(quantile([r.ttft for r in rows if r.tenant == "AIML"], 0.95) for rows in runs[3:])
                for i, rows in enumerate(runs):
                    found = explain(rows, TARGETS, SERVER)["victims"]["AIML"]
                    expected = "CSE" if i < 3 else "OK"
                    table.append({"launch": path.stem[-6:], "flood": flood, "capped": i >= 3, "expected": expected,
                                  "f3": found["answer"], "observed_s": found["observed_ttft_p95_s"],
                                  "modeled_s": found["modeled_ttft_p95_s"], "modeled_rise_s": found["rise_s"]["CSE"],
                                  "measured_rise_s": found["observed_ttft_p95_s"] - capped if i < 3 else None})
    ratios = sorted(r["modeled_rise_s"] / r["measured_rise_s"] for r in table if not r["capped"])
    print(json.dumps({"independent": False, "trials": len(table),
                      "right": sum(r["f3"] == r["expected"] for r in table),
                      "rise_modeled_over_measured": {"min": ratios[0], "median": median(ratios), "max": ratios[-1]},
                      "wrong": [r for r in table if r["f3"] != r["expected"]]}, indent=2))


if __name__ == "__main__":
    main()
