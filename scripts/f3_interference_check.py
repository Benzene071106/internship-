"""Score the F3 interference matrix against B200 coalition measurements, once (docs/evidence/f3_interference_prereg.md)."""
import argparse
from itertools import combinations
import json
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.f3_b200_known_answer import mechanism
from twinloop.f3_blame import interference, interference_replay
from twinpipe.contracts import TrafficMeta, TrafficRequest
from twinpipe.outcomes import SLOs

TARGETS = {"AIML": 3.0, "CSE": 5.0, "OPS": 3.0}
RATES = {"AIML": 60, "OPS": 10}
FLOODS = (200, 400)  # v2; v1 used 100 and 300
SERVER_CAP = 512  # vLLM max_num_seqs: b200/full_sweep.sh default, used by the DGX launcher
MIN_SERVED = 0.95


def measured(data, flood):
    """Median over repeats of each coalition tenant's TTFT p95, then the same Shapley formula. None if INVALID."""
    cells = {}
    for row in data["results"]:
        if row["flood"] != flood:
            continue
        for tenant, g in row["groups"].items():
            if not g["offered"] or g["served"] / g["offered"] < MIN_SERVED or g["ttft_p95_s"] is None:
                return None
            cells.setdefault(frozenset(row["coalition"]), {}).setdefault(tenant, []).append(g["ttft_p95_s"])
    need = {frozenset(c) for n in (1, 2, 3) for c in combinations(sorted(TARGETS), n)}
    if set(cells) != need:
        return None
    med = {c: {t: median(v) for t, v in tenants.items()} for c, tenants in cells.items()}
    return interference(TARGETS, lambda c: med[frozenset(c)], TARGETS)


def modeled(mech, flood, server_cap=SERVER_CAP):
    rates = {**RATES, "CSE": flood}
    reqs = [TrafficRequest(req_id=f"{t}-{i}", ts=i / r, tenant=t, workload=t.lower(), prompt_tokens=280, max_tokens=128)
            for t, r in rates.items() for i in range(2 * r)]
    meta = TrafficMeta(name=f"coalitions-flood{flood}", duration_s=2.0, source="synthetic", n_requests=len(reqs))
    return interference_replay(mech, meta, reqs, SLOs(10, dict(TARGETS)), server_cap=server_cap)


def top(matrix, victim):
    return max(matrix["rise_s"][victim], key=matrix["rise_s"][victim].get)


def judge(meas, model):
    """Preregistered rule. meas: {flood: matrix or None}. PASS needs all three conditions at both floods."""
    if any(m is None for m in meas.values()):
        return "INVALID", {}
    detail = {}
    for f in sorted(meas):
        a_meas, a_model = top(meas[f], "AIML"), top(model[f], "AIML")
        m, p = meas[f]["rise_s"]["AIML"][a_meas], model[f]["rise_s"]["AIML"][a_model]
        ratio = model[f]["rise_s"]["AIML"][a_meas] / m if m > 0 else None
        detail[f] = {"aiml_top_aggressor": {"measured": a_meas, "modeled": a_model},
                     "aiml_rise_from_measured_top_s": {"measured": m, "modeled": model[f]["rise_s"]["AIML"][a_meas]},
                     "modeled_over_measured": ratio,
                     "ops_top_aggressor": {"measured": top(meas[f], "OPS"), "modeled": top(model[f], "OPS")},
                     "condition_1": a_meas == a_model,
                     "condition_2": ratio is not None and a_meas == a_model and 0.5 <= ratio <= 2.0,
                     "condition_3": top(meas[f], "OPS") == top(model[f], "OPS")}
    ok = all(d[k] for d in detail.values() for k in ("condition_1", "condition_2", "condition_3"))
    return "PASS" if ok else "FAIL", detail


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("coalitions", type=Path, nargs="?", help="coalitions.json from scripts/f3_coalitions.py")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--floods", type=int, nargs="+", default=list(FLOODS))
    parser.add_argument("--server-cap", type=int, default=SERVER_CAP, help="vLLM max_num_seqs of the measured run")
    parser.add_argument("--predict-only", action="store_true", help="print MODELED matrices; needs no measurements")
    args = parser.parse_args(argv)
    floods = tuple(args.floods)
    mech = mechanism()
    model = {f: modeled(mech, f, args.server_cap) for f in floods}
    if args.predict_only:
        print(json.dumps({"mechanism_id": mech.mechanism_id, "server_cap": args.server_cap, "status": "MODELED",
                          "modeled": model}, indent=2, allow_nan=False))
        return 0
    data = json.loads(args.coalitions.read_text(encoding="utf-8"))
    meas = {f: measured(data, f) for f in floods}
    verdict, detail = judge(meas, model)
    out = {"verdict": verdict, "mechanism_id": mech.mechanism_id, "detail": detail, "measured": meas, "modeled": model}
    if args.json_out:
        args.json_out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    print(f"F3 interference verdict: {verdict}")
    for f, d in detail.items():
        print(f"  flood {f}: AIML top aggressor measured {d['aiml_top_aggressor']['measured']} / modeled "
              f"{d['aiml_top_aggressor']['modeled']}; modeled/measured rise {d['modeled_over_measured']}; "
              f"OPS top {d['ops_top_aggressor']['measured']} / {d['ops_top_aggressor']['modeled']}")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
