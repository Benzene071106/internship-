"""Does the simulation of several teams (2.14) match a real GPU, and does it pick the right team to limit (2.15)?

It reads the runs of the two F3 tests a second time. Plan and pass marks: docs/evidence/policy_mix_prereg.md.

    python scripts/policy_mix_check.py predict j6       # from the planned loads only; already done and frozen
    python scripts/policy_mix_check.py rehearse j6      # the scoring on 20 simulated servers. MODELED, never a DGX result
    python scripts/policy_mix_check.py score j6 F3_CASES.JSONL --f3-verdict FILE      # once, after F3 was scored
    python scripts/policy_mix_check.py score f3-second DIR/trials.jsonl --f3-verdict DIR/verdict.json
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from importlib import import_module
import json
from pathlib import Path
from random import Random
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from enginesim import quantile  # noqa: E402
from scripts.f3_cases import PREFIX_TOKENS, REPEATS, SERVER, TARGET_S, VICTIM  # noqa: E402
from twinloop.drift import load_drift_config  # noqa: E402
from twinloop.f2_v4 import Range, judge as answer, load_config  # noqa: E402
from twinloop.f3_incident import CONSTANTS  # noqa: E402
from twinloop.policy_sim import Policy, dispatch  # noqa: E402

RUNS = {"j6": ("scripts.f3_cases", lambda m: m.cases()),
        "f3-second": ("scripts.f3_second", lambda m: m.clear_cases() + m.open_cases())}
REPLAYS, JITTER_S = 21, 0.004
MIN_REQUESTS = 20    # a p95 of fewer is one or two requests
FLOOR_S = 0.5        # below this nobody waits, and the time that is not the server's counts too much
MIN_ANSWERS, MIN_CLEAR = 0.95, 0.5
MIN_CHOICES, MIN_CHOSEN, SAME = 12, 0.90, 1.10  # two options within 10% are equally good


def frozen(name):
    return ROOT / f"docs/evidence/policy_mix_{name.replace('-', '_')}.json"


def predict(name, engine=SERVER, seed=0, replays=REPLAYS):
    """The TTFT p95 of every team in every mix of teams that the run measures. A team that is left out has a limit of 0.

    The median of several replays: a few milliseconds decide which prompts share a step, and that alone can move a p95."""
    module, cases = RUNS[name]
    module, random, out = import_module(module), Random(seed), []
    for case in cases(module):
        for subset in () if case.pause else module.subsets(case):
            policy, waits = Policy("mix", {t: 0 for t in case.loads if t not in subset}), {t: [] for t in subset}
            for _ in range(replays):
                rows = [(at + random.uniform(0, JITTER_S), case.loads[t].words + PREFIX_TOKENS, case.loads[t].output, t)
                        for t, at in module.arrivals(case, tuple(case.loads))]
                done = [(row, r) for row, r in dispatch(rows, policy, engine) if r]
                for t in subset:
                    waits[t].append([r.first_token - row[0] for row, r in done if row[3] == t])
            out.append({"case": case.name, "teams": {t: {
                "requests": len(w[0]), "tokens": len(w[0]) * (case.loads[t].words + PREFIX_TOKENS + case.loads[t].output),
                "ttft_p95_s": round(median(quantile(x, 0.95) for x in w), 4)} for t, w in waits.items()}})
    return out


def judge(predictions, measured):
    """measured: {(case, frozenset of teams): {team: TTFT p95}}."""
    low, high = load_config()["margins"]["light"]["ttft"]
    marks = load_drift_config()
    values, cases = [], {}
    for mix in predictions:
        real = measured[mix["case"], frozenset(mix["teams"])]
        cases.setdefault(mix["case"], []).append((mix["teams"], real))
        for team, p in mix["teams"].items():
            if p["requests"] >= MIN_REQUESTS:
                said = answer(Range(p["ttft_p95_s"] * low, p["ttft_p95_s"], p["ttft_p95_s"] * high), TARGET_S)
                values.append({"case": mix["case"], "mix": "+".join(mix["teams"]), "team": team, "predicted": p["ttft_p95_s"],
                               "measured": real[team], "said": said})
    slow = [v for v in values if max(v["predicted"], v["measured"]) >= FLOOR_S]
    error = median(abs(v["predicted"] / v["measured"] - 1) for v in slow)
    inside = sum(low * v["predicted"] <= v["measured"] <= high * v["predicted"] for v in slow)
    clear = [v for v in values if v["said"] != "BORDERLINE"]
    right = sum((v["said"] == "PASS") == (v["measured"] <= TARGET_S) for v in clear)
    met = sum(v["measured"] <= TARGET_S for v in clear)
    simulation = {"size": error <= marks.max_median_ape and inside >= marks.min_coverage * len(slow),
                  "answers": bool(clear) and right >= MIN_ANSWERS * len(clear) and right > max(met, len(clear) - met),
                  "says enough": len(clear) >= MIN_CLEAR * len(values)}
    choices = []
    for name, mixes in cases.items():
        whole, real = max(mixes, key=lambda m: len(m[0]))
        if real[VICTIM] <= TARGET_S:
            continue
        options = {(set(whole) - set(teams)).pop(): (teams[VICTIM]["ttft_p95_s"], got[VICTIM])
                   for teams, got in mixes if len(teams) == len(whole) - 1 and VICTIM in teams}
        best, worst = min(o[1] for o in options.values()), max(o[1] for o in options.values())
        if worst <= SAME * best:
            continue  # it does not matter which team is limited
        picks = {"simulation": min(options, key=lambda t: options[t][0]),
                 "most_requests": max(options, key=lambda t: whole[t]["requests"]),
                 "most_tokens": max(options, key=lambda t: whole[t]["tokens"])}
        choices.append({"case": name, "p95_without": {t: round(o[1], 2) for t, o in options.items()}, "picks": picks,
                        "right": {who: options[t][1] <= SAME * best for who, t in picks.items()}})
    hits = {who: sum(c["right"][who] for c in choices) for who in ("simulation", "most_requests", "most_tokens")}
    good = hits["simulation"] >= MIN_CHOSEN * len(choices) and hits["simulation"] > max(hits["most_requests"], hits["most_tokens"])
    return {"simulation_2_14": {"verdict": "PASS" if all(simulation.values()) else "FAIL", "conditions": simulation,
                                "values": len(slow), "median_error": round(error, 4), "inside_range": [inside, len(slow)],
                                "clear_answers_right": [right, len(clear)], "all_answers": len(values)},
            "choice_2_15": {"verdict": "INCONCLUSIVE" if len(choices) < MIN_CHOICES else "PASS" if good else "FAIL",
                            "cases": len(choices), "right": hits},
            "choices": choices, "all_values": values}


def load(name, path, predictions):
    """Every predicted mix, measured. Refuses a run that is not finished or is not the planned one."""
    if name == "j6":
        if json.loads((path.parents[1] / "manifest.json").read_text(encoding="utf-8"))["status"] != "completed":
            raise SystemExit("INVALID run: its manifest is not completed, nothing is scored")
    elif json.loads((path.parent / "result.json").read_text(encoding="utf-8"))["status"] != "COMPLETE":
        raise SystemExit("INVALID run: it is not complete, nothing is scored")
    runs = {}
    for r in map(json.loads, path.read_text(encoding="utf-8").splitlines()):
        case, teams, repeat = (r["case"], r["subset"], r["repeat"]) if name == "j6" else (
            lambda c, s, n: (c, s.split("+"), int(n)))(*r["key"].split("|"))
        runs.setdefault((case, frozenset(teams)), {})[repeat] = r["rows" if name == "j6" else "log"]
    out = {}
    for mix in predictions:
        key, p95 = (mix["case"], frozenset(mix["teams"])), {t: [] for t in mix["teams"]}
        if len(runs.get(key, {})) != REPEATS:
            raise SystemExit(f"INVALID run: {mix['case']} {'+'.join(mix['teams'])} is incomplete, nothing is scored")
        for rows in runs[key].values():
            for team, planned in mix["teams"].items():
                waits = [r["ttft"] for r in rows if r["tenant"] == team]
                if None in waits or len(waits) != planned["requests"]:
                    raise SystemExit(f"INVALID run: {mix['case']} has failed requests or is not the planned case, nothing is scored")
                p95[team].append(quantile(waits, 0.95))
        out[key] = {t: median(v) for t, v in p95.items()}
    return out


def rehearsal(job):
    name, seed, spread = job
    random = Random(1000 + seed)
    engine = replace(SERVER, **{n: getattr(SERVER, n) * random.uniform(1 - spread, 1 + spread) for n in CONSTANTS})
    measured = {(m["case"], frozenset(m["teams"])): {t: p["ttft_p95_s"] for t, p in m["teams"].items()} for m in predict(name, engine, 2000 + seed, REPEATS)}
    result = judge(json.loads(frozen(name).read_text(encoding="utf-8"))["mixes"], measured)
    return {k: result[k] for k in ("simulation_2_14", "choice_2_15")}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("predict", "rehearse", "score"))
    parser.add_argument("run", choices=RUNS)
    parser.add_argument("data", type=Path, nargs="?")
    parser.add_argument("--f3-verdict", type=Path)
    parser.add_argument("--spread", type=float, default=0.15)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    path = frozen(args.run)
    if args.action == "predict":
        with path.open("x", encoding="utf-8", newline="\n") as file:  # A frozen prediction is never overwritten.
            mixes = ",\n".join(json.dumps(m) for m in predict(args.run))
            file.write(f'{{"kind": "MODELED", "run": "{args.run}", "mixes": [\n{mixes}\n]}}\n')
        return 0
    if args.action == "rehearse":
        with ProcessPoolExecutor() as pool:
            results = list(pool.map(rehearsal, [(args.run, seed, args.spread) for seed in range(20)]))
        for r in results:
            print(json.dumps(r))
        for part in ("simulation_2_14", "choice_2_15"):
            print(part, {v: sum(r[part]["verdict"] == v for r in results) for v in ("PASS", "FAIL", "INCONCLUSIVE")})
        return 0
    if not args.data or not args.f3_verdict or not args.f3_verdict.is_file():
        parser.error("F3 is scored first: give the data and --f3-verdict with the file of its verdict")
    predictions = json.loads(path.read_text(encoding="utf-8"))["mixes"]
    result = judge(predictions, load(args.run, args.data, predictions))
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({k: v for k, v in result.items() if k != "all_values"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
