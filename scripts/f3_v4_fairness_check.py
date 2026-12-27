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
from enginesim import Engine, quantile
from scripts.f3_cases import SERVER
from twinloop.f3_incident import Logged, explain, read_log

TARGETS = {"AIML": 3.0, "CSE": 5.0}
# (max_num_seqs, KV tokens, flood): AIML p95 rise from CSE in seconds, as published for F3 v1, v2 and v3
FLOODS = {(512, 477_504, 100): 2.00, (512, 477_504, 300): 15.09, (512, 477_504, 200): 5.93, (512, 477_504, 400): 18.87,
          (2048, 443_536, 150): 3.2, (2048, 443_536, 350): 11.3, (2048, 443_536, 600): 22.5}


def trials(rows):
    rows = sorted(rows, key=lambda r: r.arrival)
    out = [[rows[0]]]
    for before, row in zip(rows, rows[1:]):
        if row.arrival - before.arrival > 2.5:
            out.append([])
        out[-1].append(row)
    return out


def floods():
    """v4 on the arrivals of the three earlier F3 tests, whose outcomes were already known."""
    out = {}
    for (cap, kv, flood), measured in FLOODS.items():
        rows = [Logged(t, i / rate, 286, 128) for t, rate in (("AIML", 60), ("CSE", flood), ("OPS", 10)) for i in range(2 * rate)]
        found = explain(rows, {**TARGETS, "OPS": 3.0}, Engine(max_num_seqs=cap, kv_tokens=kv))["victims"]["AIML"]
        out[f"flood {flood}, cap {cap}"] = {"answer": found["answer"], "modeled_over_measured": round(found["rise_s"]["CSE"] / measured, 2)}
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
    print(json.dumps({"independent": False, "earlier_floods": floods(), "trials": len(table),
                      "right": sum(r["f3"] == r["expected"] for r in table),
                      "rise_modeled_over_measured": {"min": ratios[0], "median": median(ratios), "max": ratios[-1]},
                      "wrong": [r for r in table if r["f3"] != r["expected"]]}, indent=2))


if __name__ == "__main__":
    main()
