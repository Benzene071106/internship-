"""F3 known-answer check on the B200 fairness flood (see docs/evidence/f3_b200_known_answer_prereg.md)."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.fairness import workload
from twinloop.f3_blame import explain_replay
from twinpipe.b200_import import import_points
from twinpipe.contracts import TrafficMeta
from twinpipe.curves import fit_mechanism, load_points
from twinpipe.outcomes import SLOs

SOURCE = "13158109e3cef666a2817c5668676605a99ae36c"
SHAPES = ("p256_o64", "p256_o512", "p2048_o64", "p2048_o512")


def mechanism():
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for shape in SHAPES:
            path = Path(tmp) / f"points_{shape}.csv"
            path.write_bytes(subprocess.run(["git", "show", f"{SOURCE}:results/sweep/points_{shape}.csv"],
                                            cwd=ROOT, check=True, capture_output=True).stdout)
            paths.append(path)
        out = Path(tmp) / "imported"
        import_points(paths, out)
        points = load_points(out / "sweep_points.csv")
    return fit_mechanism(points, {"source": SOURCE})


def check(mech, flood, prompt, targets):
    reqs = [a.req.model_copy(update={"prompt_tokens": prompt, "max_tokens": 128}) for a in workload(flood)]
    meta = TrafficMeta(name=f"fairness-flood{flood}", duration_s=2.0, source="synthetic", n_requests=len(reqs))
    slos = SLOs(10, {group: target for group, target in targets.items()})
    result = explain_replay(mech, meta, reqs, slos)
    cse_requests = sum(r.tenant == "CSE" for r in reqs) / len(reqs)
    return {"flood": flood, "prompt_tokens": prompt, "targets_s": targets, "cse_request_fraction": cse_requests, **result}


def main():
    mech = mechanism()
    primary = [check(mech, f, 280, {"AIML": 3.0, "CSE": 5.0}) for f in (100, 150, 300)]
    diagnostics = ([check(mech, f, 280, {"AIML": 3.0, "CSE": 3.0}) for f in (100, 150, 300)]
                   + [check(mech, f, 512, {"AIML": 3.0, "CSE": 5.0}) for f in (100, 150, 300)])
    if all(r["excess_s"] == 0 for r in primary):
        verdict = "INCONCLUSIVE"
    elif all(r["status"] == "MODELED" and r["confidence"] == "OK" and r["shares_s"]["CSE"] > r["shares_s"]["AIML"]
             for r in primary):
        verdict = "PASS"
    else:
        verdict = "FAIL"
    print(json.dumps({"verdict": verdict, "mechanism_id": mech.mechanism_id, "primary": primary,
                      "diagnostics": diagnostics}, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
