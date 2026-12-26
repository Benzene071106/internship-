"""What F3 v7 says about the cases of the third F3 test, next to v4, v5 and v6. An extra without a mark: v6 has the verdict.

    python scripts/f3_crowds_dgx.py DIR   # once, after scripts/f3_third.py --score DIR. No GPU
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import f3_third  # noqa: E402
from twinloop import f3_crowds  # noqa: E402

SINCE = {"whole": 0.0, "last 45 s": f3_third.LENGTH_S - f3_third.WINDOW_S}


def answers(measured, cases):
    """`cases`: the rows of the test's verdict. They hold the truth and what the other versions said."""
    targets, rows = {case.name: dict.fromkeys(case.loads, f3_third.TARGET_S) for case in f3_third.cases()}, []
    for row in cases:
        _, log, engine = measured[row["case"]]
        start = min(r.arrival for r in log) + SINCE[row["view"]]
        found = f3_crowds.explain(log, targets[row["case"]], engine, start)
        rows.append({**{name: row[name] for name in ("case", "view", "truth", "v4", "v5", "v6")}, "v7": found["victims"][f3_third.VICTIM]["answer"],
                     "clients": found["clients"], "factor": found["server_time_factor"]})
    scored = [r for r in rows if r["truth"] not in ("UNSURE", "INVALID")]
    return {"status": "no mark, v6 has the verdict", "scored": len(scored),
            "right": {v: sum(r[v] == r["truth"] for r in scored) for v in ("v4", "v5", "v6", "v7")},
            "wrong_name_by_v7": [f"{r['case']}, {r['view']}: {r['v7']} instead of {r['truth']}" for r in scored
                                 if r["v7"] in ("SELF", "CSE", "OPS") and r["v7"] != r["truth"]],
            "v7_differs_from_v6": [f"{r['case']}, {r['view']}" for r in rows if r["v7"] != r["v6"]], "cases": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args(argv).folder
    if not (folder / "verdict.json").exists():
        raise SystemExit("v6 has no verdict yet: run scripts/f3_third.py --score first")
    if (folder / "f3_v7.json").exists():
        raise SystemExit("v7 has answered already: f3_v7.json")
    found = answers(f3_third.load(folder / "trials.jsonl"), json.loads((folder / "verdict.json").read_text(encoding="utf-8"))["cases"])
    with (folder / "f3_v7.json").open("x", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(found, indent=2, allow_nan=False) + "\n")
    print(json.dumps({name: value for name, value in found.items() if name != "cases"}, indent=2))


if __name__ == "__main__":
    main()
