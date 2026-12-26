"""Judge F3 v6 on the logs of two DGX tests that were planned without it: the second F3 test and the worst case.
It needs no GPU and starts nothing. The marks are in docs/evidence/f3_v6_prereg.md, written before either test ran.

    python scripts/f3_clients_dgx.py second DIR   # once, after scripts/f3_second.py --score DIR
    python scripts/f3_clients_dgx.py worst DIR    # once, after python -m stress.worst_case --score DIR
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import f3_second  # noqa: E402

from enginesim import Engine  # noqa: E402
from stress import worst_case  # noqa: E402
from twinloop import f3_clients, f3_loop  # noqa: E402


def second(measured, cases):
    """`cases`: the rows of the test's own verdict. They hold the truth and what v4 and v5 said."""
    loads = {case.name: case.loads for case in f3_second.clear_cases() + f3_second.open_cases()}
    rows = []
    for case in cases:
        _, log, engine = measured[case["case"]]
        found = f3_clients.explain(log, dict.fromkeys(loads[case["case"]], f3_second.TARGET_S), engine)
        rows.append({"case": case["case"], "truth": case["truth"], "v4": case["f3"], "v5": case["f3_v5"],
                     "v6": found["victims"][f3_second.VICTIM]["answer"], "clients": found["clients"], "factor": found["server_time_factor"]})
    scored = [r for r in rows if r["truth"] not in ("UNSURE", "INVALID") and not r["case"].startswith(("shared", "random"))]
    right = {v: sum(r[v] == r["truth"] for r in scored) for v in ("v4", "v5", "v6")}
    verdict = "INCONCLUSIVE" if len(scored) < f3_second.MIN_CLEAR else "PASS" if right["v6"] >= f3_second.MIN_RIGHT * len(scored) else "FAIL"
    return {"verdict": verdict, "scored": len(scored), "right": right, "cases": rows}


def worst(result, rows, explain=None):
    marks, targets = result["marks"], dict.fromkeys((*worst_case.TENANTS, *worst_case.CULPRITS.values()), worst_case.TARGET_S)
    answers = {}
    for name, stop in (("creeping-overload", marks["hang-in-overload"]["start"]), ("sudden-flood", marks["sudden-flood"]["end"])):
        found = (explain or f3_clients.explain)([r for r in rows if r.arrival < stop], targets, Engine(kv_tokens=result["kv_tokens"]), marks[name]["start"])
        answers[name] = {t: found["victims"].get(t, {}).get("answer") for t in worst_case.TENANTS}
    good = all(answer == worst_case.CULPRITS[name] for name, said in answers.items() for answer in said.values())
    return {"verdict": "PASS" if good else "FAIL", "answers": answers}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("test", choices=("second", "worst"))
    parser.add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    read = lambda name: json.loads((args.folder / name).read_text(encoding="utf-8"))
    if args.test == "second":
        found = second(f3_second.load(args.folder / "trials.jsonl"), read("verdict.json")["cases"])
    else:
        if read("score.json")["verdict"] == "NOT SCORED":
            raise SystemExit("The worst-case run does not count; nothing is scored")
        result = read("result.json")
        found = worst(result, f3_loop.read_log(args.folder / result["folder"] / "gateway.jsonl"))
    with (args.folder / "f3_v6.json").open("x", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(found, indent=2, allow_nan=False) + "\n")
    print(json.dumps({name: value for name, value in found.items() if name != "cases"}, indent=2))


if __name__ == "__main__":
    main()
