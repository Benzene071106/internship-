"""Does the simulation match a real GPU for in-flight limits and for the fair queue? Plan: docs/evidence/policy_limits_prereg.md.

    python scripts/policy_limits_check.py predict fair-queue     # from the planned loads only; already done and frozen
    python scripts/policy_limits_check.py rehearse limits        # the scoring on 20 simulated servers. MODELED
    python scripts/policy_limits_check.py score fair-queue DIR   # once; DIR is the --out folder of the GPU test
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
from random import Random
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from enginesim import quantile  # noqa: E402
from scripts.f3_cases import SERVER, TARGET_S  # noqa: E402
from scripts.policy_mix_check import FLOOR_S, JITTER_S, frozen  # noqa: E402
from stress import fair_queue_gpu, limits_gpu  # noqa: E402
from twinloop.drift import load_drift_config  # noqa: E402
from twinloop.f2_v4 import load_config  # noqa: E402
from twinloop.f3_incident import CONSTANTS  # noqa: E402
from twinloop.policy_sim import Policy, dispatch  # noqa: E402

REPLAYS = 21
TOO_CLOSE = {("long answers", "on")}  # helped on 3 of 20 simulated servers that differed by up to 15%, so it is only reported
MEDIAN_SHARE, WORST_SHARE = 0.05, 0.10  # error in the served share, in shares


def cells(name):
    """(burst, setting, policy, quiet load, other load); a load is (requests, per second, prompt, output)."""
    if name == "fair-queue":
        return [(burst, setting, Policy(setting, {}, limit and (limit, {})), fair_queue_gpu.QUIET, load)
                for burst, load in fair_queue_gpu.BURSTS.items() for setting, limit in fair_queue_gpu.SETTINGS.items()]
    many = lambda load: (int(limits_gpu.SECONDS * load[0]), *load)  # noqa: E731
    return [(burst, setting, Policy.from_settings(setting, changes), many(limits_gpu.QUIET), many(load))
            for burst, load in limits_gpu.HEAVY.items() for setting, changes in limits_gpu.SETTINGS.items()]


def measure(job):
    """One cell on a simulated server: the median of several replays, whose arrivals differ by a few milliseconds."""
    (burst, setting, policy, quiet, other), engine, seed, replays = job
    random, runs = Random(f"{seed} {burst} {setting}"), []
    team = "heavy" if "heavy" in policy.group_limits else "burst"
    for _ in range(replays):
        rows = [(i / rate + random.uniform(0, JITTER_S), prompt, output, name) for name, (count, rate, prompt, output)
                in (("quiet", quiet), (team, other)) for i in range(count)]
        done = dispatch(rows, policy, engine)
        waits = {name: [r.first_token - row[0] for row, r in done if r and row[3] == name] for name in ("quiet", team)}
        runs.append({"quiet_ttft_p95_s": quantile(waits["quiet"], 0.95),
                     "burst_ttft_p95_s": quantile(waits[team], 0.95) if waits[team] else None,
                     "served": len(waits[team]) / other[0] if other[0] else None, "all_done_s": max(r.finish for _, r in done if r)})
    return {"burst": burst, "setting": setting,
            **{key: None if runs[0][key] is None else round(median(run[key] for run in runs), 4) for key in runs[0]}}


def predict(name, engine=SERVER, seed=0, replays=REPLAYS):
    return [measure((cell, engine, seed, replays)) for cell in cells(name)]


def judge(name, predictions, measured):
    """measured: like the predictions, the median of the repeats."""
    low, high = load_config()["margins"]["light"]["ttft"]
    marks, real = load_drift_config(), {(m["burst"], m["setting"]): m for m in measured}
    pairs = [(p, real[p["burst"], p["setting"]]) for p in predictions]
    waits = [(p[key], m[key]) for p, m in pairs for key in ("quiet_ttft_p95_s", "burst_ttft_p95_s")
             if p[key] is not None and m[key] is not None and max(p[key], m[key]) >= FLOOR_S]
    error = median(abs(p / m - 1) for p, m in waits)
    inside = sum(low * p <= m <= high * p for p, m in waits)
    found = {"waits": len(waits), "median_error": round(error, 4), "inside_range": [inside, len(waits)]}
    conditions = {"size": error <= marks.max_median_ape and inside >= marks.min_coverage * len(waits)}
    choices = []
    for burst in dict.fromkeys(p["burst"] for p in predictions):
        rows = {p["setting"]: (p["quiet_ttft_p95_s"], m["quiet_ttft_p95_s"]) for p, m in pairs if p["burst"] == burst}
        if name == "fair-queue":  # Does this queue at least halve the quiet team's wait? The mark of the GPU test itself.
            if burst == "none":
                continue
            for setting in ("on", "24576"):
                said, was = (rows[setting][i] <= fair_queue_gpu.PROTECTED * rows["off"][i] for i in (0, 1))
                choices.append({"burst": burst, "pick": f"{setting}: {'helps' if said else 'does not help'}", "good": said == was,
                                "counts": (burst, setting) not in TOO_CLOSE})
            continue
        # The loosest limit that keeps the target, by the middle of the prediction.
        allowed = lambda which: [s for s in ("none", "128", "64", "16") if rows[s][which] <= TARGET_S]  # noqa: E731
        pick = next(iter(allowed(0)), None)
        good = pick in allowed(1) if pick else not allowed(1)
        choices.append({"burst": burst, "pick": pick, "good": good, "quiet_p95_s": {s: round(m, 2) for s, (_, m) in rows.items()}})
    conditions["choice"] = all(c["good"] for c in choices if c.get("counts", True))
    if name == "fair-queue":
        times = [abs(p["all_done_s"] / m["all_done_s"] - 1) for p, m in pairs]
        found["all_done_median_error"] = round(median(times), 4)
        conditions["time until all is done"] = median(times) <= marks.max_median_ape
    else:
        shares = [abs(p["served"] - m["served"]) for p, m in pairs if p["setting"] != "none"]
        found |= {"served_median_error": round(median(shares), 4), "served_worst_error": round(max(shares), 4)}
        conditions["served share"] = median(shares) <= MEDIAN_SHARE and max(shares) <= WORST_SHARE
    return {"verdict": "PASS" if all(conditions.values()) else "FAIL", "conditions": conditions, **found, "choices": choices}


def load(name, folder):
    """The medians of the repeats, from the result file that a complete run leaves."""
    result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    trials = result["trials"]
    if result["rehearsal"]:
        raise SystemExit("this was a rehearsal")
    if any(t["requests"] != t["ok"] if name == "fair-queue" else t["failed"] for t in trials):
        raise SystemExit("INVALID run: requests failed, nothing is scored")
    repeats, out = fair_queue_gpu.REPEATS if name == "fair-queue" else limits_gpu.REPEATS, []
    for burst, setting, *_ in cells(name):
        rows = [t for t in trials if (t["burst"], t["setting"]) == (burst, setting)]
        if len(rows) != repeats:
            raise SystemExit(f"INVALID run: {burst}, {setting} is incomplete, nothing is scored")
        out.append({"burst": burst, "setting": setting, **{key: None if rows[0].get(key) is None else median(r[key] for r in rows)
                                                         for key in ("quiet_ttft_p95_s", "burst_ttft_p95_s", "served", "all_done_s")}})
    return out


def rehearsal(job):
    name, seed, spread = job
    random = Random(5000 + seed)
    engine = replace(SERVER, **{n: getattr(SERVER, n) * random.uniform(1 - spread, 1 + spread) for n in CONSTANTS})
    return judge(name, json.loads(frozen(name).read_text(encoding="utf-8"))["cells"], predict(name, engine, 6000 + seed, 3))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("predict", "rehearse", "score"))
    parser.add_argument("run", choices=("fair-queue", "limits"))
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("--spread", type=float, default=0.15)
    args = parser.parse_args(argv)
    path = frozen(args.run)
    if args.action == "predict":
        with path.open("x", encoding="utf-8", newline="\n") as file:  # A frozen prediction is never overwritten.
            rows = ",\n".join(json.dumps(row) for row in predict(args.run))
            file.write(f'{{"kind": "MODELED", "run": "{args.run}", "cells": [\n{rows}\n]}}\n')
        return 0
    if args.action == "rehearse":
        with ProcessPoolExecutor() as pool:
            results = list(pool.map(rehearsal, [(args.run, seed, args.spread) for seed in range(20)]))
        for r in results:
            print(json.dumps({k: v for k, v in r.items() if k != "choices"}), *(c["burst"] + ", " + str(c["pick"]) for c in r["choices"] if not c["good"]))
        print({v: sum(r["verdict"] == v for r in results) for v in ("PASS", "FAIL")})
        return 0
    if not args.folder:
        parser.error("give the --out folder of the GPU test")
    result = judge(args.run, json.loads(path.read_text(encoding="utf-8"))["cells"], load(args.run, args.folder))
    with (args.folder / "policy_check.json").open("x", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
